"""One authorized wave, with cached stages and contained paper failures."""
import getpass, warnings, ctypes, collections
import httpx
from openai import OpenAI
from common import *
import text_pipeline, vision_standard, metadata_bd
from assemble import assemble_one, aggregate, csv_write
from run_failures import collect_run_failures

PAPER_CAPS = ('Per-paper request cap', 'Per-paper cost cap')
WAVE_CAPS = ('OpenAI repair hard cap', 'Combined request-start CNY hard cap')
BUDGET_STOPS = PAPER_CAPS + WAVE_CAPS + (
    'Repair stopped', 'Paper outside exactly-three repair scope', 'Provider outside policy',
    'Reserved request cannot be dispatched twice', 'Request is not reserved for dispatch',
    'Stopped while waiting for offpeak', 'Unknown prior request retained; no duplicate paid dispatch',
    'Prior request outcome unknown; reservation retained, no repeat payment',
    'Higher-price long context forbidden', 'Completed or stopped wave; explicit review required')


class RunnerHardStop(RuntimeError):
    """A runner-owned credential, configuration or integrity refusal."""


def stop_requests(reason):
    marker = OUT/'STOP_NEW_REQUESTS'
    if not marker.exists():
        marker.write_text(str(reason), encoding='utf8')


def hard_stop_reason(exc):
    if isinstance(exc, BudgetStop):
        return str(exc) if str(exc) not in PAPER_CAPS else None
    if isinstance(exc, (RunnerHardStop, json.JSONDecodeError, UnicodeError,
                        sqlite3.DatabaseError, AssertionError, FileNotFoundError)):
        return type(exc).__name__ + ': ' + str(exc)
    code = getattr(exc, 'status_code', None) or getattr(exc, 'audit', {}).get('http_status')
    if code == 402:
        return 'Account-level budget HTTP failure: 402'
    if code in (400, 401, 403, 404, 422):
        return 'Credential/configuration HTTP failure: ' + str(code)
    message = type(exc).__name__ + ': ' + str(exc)
    if any(token in message.casefold() for token in (
            'credential', 'authenticationerror', 'permissiondeniederror', 'configuration',
            'configerror', 'integrity', 'corrupt', 'invalid reservation', 'invalid or excess settlement')):
        return message
    trace = exc.__traceback__
    while trace:
        frame = trace.tb_frame
        if frame.f_code.co_name in ('config_error', 'ds_client', 'read_key') or (
                Path(frame.f_code.co_filename).name == 'production_budget.py'):
            return message
        trace = trace.tb_next
    return None


def receipt_errors(result):
    """Inspect technical receipts only, never extracted values or source prose."""
    if isinstance(result, str):
        yield result, ''
    elif isinstance(result, dict):
        kind = result.get('exception_type') or result.get('error_type') or ''
        yield result.get('error') or result.get('message') or '', kind
        code = result.get('http_status') or result.get('audit', {}).get('http_status')
        if code == 402:
            yield 'Account-level budget HTTP failure: 402', 'RunnerHardStop'
        if code in (400, 401, 403, 404, 422):
            yield 'Credential/configuration HTTP failure: ' + str(code), 'RunnerHardStop'
        for name in ('errors', 'attempts'):
            for error in result.get(name, []):
                yield from receipt_errors(error)


def receipt_hard_stop(result):
    for message, kind in receipt_errors(result):
        if not isinstance(message, str):
            continue
        text = (kind + ': ' + message).casefold()
        if kind in ('RunnerHardStop', 'JSONDecodeError', 'UnicodeDecodeError', 'DatabaseError', 'IntegrityError',
                    'AssertionError', 'FileNotFoundError') or any(token in text for token in (
                    'credential', 'authenticationerror', 'permissiondeniederror', 'configuration',
                    'configerror', 'integrity', 'corrupt', 'jsondecodeerror:', 'databaseerror:',
                    'invalid reservation', 'invalid or excess settlement')):
            return RunnerHardStop(kind + ': ' + message)
    return None


@contextmanager
def runner_boundaries():
    """Retain hard-stop categories before legacy stage handlers serialize them.

    Wrap request returns, cache IO and ledger calls for this runner only;
    parsing, extraction, retry counts and returned values are unchanged.
    """
    import common
    original_read, original_budget, original_request = common.read, common.Budget, common.ds_call
    def guarded_call(call, *args, **kwargs):
        try:
            return call(*args, **kwargs)
        except Exception as exc:  # except-class: reraise
            reason = hard_stop_reason(exc)
            if reason:
                stop_requests(reason)
                raise RunnerHardStop(reason) from exc  # raise-class: input_integrity
            raise  # raise-class: programming
    def guarded_read(path):
        return guarded_call(original_read,path)
    def guarded_request(*args, **kwargs):
        result = guarded_call(original_request,*args,**kwargs)
        hard = receipt_hard_stop(result)
        if hard is not None:
            stop_requests(str(hard))
            raise hard  # raise-class: input_integrity
        return result
    class GuardedBudget:
        def __init__(self, *args, **kwargs):
            self.inner = guarded_call(original_budget,*args,**kwargs)
        def __getattr__(self, name):
            value = getattr(self.inner,name)
            if callable(value):
                return lambda *args, **kwargs: guarded_call(value,*args,**kwargs)
            return value
    replacements = []
    try:
        for module in (common,text_pipeline,metadata_bd,vision_standard,sys.modules['vision_batch']):
            for name,old,new in (('read',original_read,guarded_read),('Budget',original_budget,GuardedBudget),
                                 ('ds_call',original_request,guarded_request)):
                if getattr(module,name,None) is old:
                    replacements.append((module,name,old))
                    setattr(module,name,new)
        yield
    finally:
        for module,name,old in reversed(replacements):
            setattr(module,name,old)


class LazyDeepSeek:
    """Archived receipts never cause credential lookup or client creation."""
    def __init__(self):
        self.client = None

    def complete(self, *args, **kwargs):
        if (OUT/'STOP_NEW_REQUESTS').exists():
            raise BudgetStop('Repair stopped')  # raise-class: budget
        if self.client is None:
            try:
                self.client = ds_client()
            except Exception as exc:  # except-class: reraise
                stop_requests('Credential/configuration client initialization failure: ' + type(exc).__name__)
                raise  # raise-class: credentials
        try:
            return self.client.complete(*args, **kwargs)
        except Exception as exc:  # except-class: reraise
            reason = hard_stop_reason(exc)
            if reason or isinstance(exc, (ValueError, KeyError, TypeError)):
                stop_requests(reason or 'Configuration error at client boundary: ' + type(exc).__name__)
            raise  # raise-class: programming

    def close(self):
        if self.client is not None:
            self.client.close()


def status(phase, **details):
    save(OUT/'run_status.json', dict(phase=phase, utc=utc(), pid=os.getpid(),
         credential_persisted=False, **details, **Budget().totals()))


def stage_budget_stop(result):
    """Recognize exact transport receipts from stages that catch BudgetStop.

    These are transport messages, not scientific free-text rules.
    """
    paper_stop = None
    for message, kind in receipt_errors(result):
        if not isinstance(message, str):
            continue
        if message.startswith('BudgetStop: '):
            message = message[len('BudgetStop: '):]
            kind = 'BudgetStop'
        if message in BUDGET_STOPS or kind == 'BudgetStop' or message == 'BudgetStop':
            if message not in PAPER_CAPS:
                return BudgetStop(message)
            paper_stop = BudgetStop(message)
    return paper_stop


def run(key=None):
    try:
        with runner_boundaries():
            return run_wave(key)
    except Exception as exc:  # except-class: reraise
        # Outside per-paper containment, failures affect shared policy/input/state.
        stop_requests(hard_stop_reason(exc) or type(exc).__name__ + ': ' + str(exc))
        save(OUT/'run_status.json', dict(phase='stopped', utc=utc(), error_type=type(exc).__name__))
        raise  # raise-class: input_integrity


def run_wave(key=None):
    policy = read(OUT/'run_policy.json')
    papers = read(OUT/'wave_manifest.json')['papers']
    assert set(p['paper_id'] for p in papers) == set(policy['allowed_paper_ids'])
    assert len(papers) == policy['expected_paper_count'] and policy['remaining_waves_authorized'] is False
    assert policy['full_vision_transport'] == 'Standard' and policy['vision_transport'] == 'Standard'
    assert read(OUT/'offline_gate_passed.json')['passed'] is True
    assert all(sha256(read(OUT/'papers'/p['paper_id']/'source_bundle.json')['pdf_path']) == p['pdf_sha256'] for p in papers)
    if (OUT/'STOP_NEW_REQUESTS').exists():
        raise BudgetStop('Completed or stopped wave; explicit review required')  # raise-class: budget
    ds = LazyDeepSeek()
    oa = None
    start = time.monotonic()
    began = utc()
    progress = {p['paper_id']: 'queued' for p in papers}
    startfile = OUT/'wave_start.json'
    if not startfile.exists():
        save(startfile, dict(started_utc=began, manifest_sha256=sha256(OUT/'wave_manifest.json'), policy_sha256=sha256(OUT/'run_policy.json')))
    else:
        assert read(startfile)['manifest_sha256'] == sha256(OUT/'wave_manifest.json')
        assert read(startfile)['policy_sha256'] == sha256(OUT/'run_policy.json')

    def record(pid, phase):
        progress[pid] = phase
        save(OUT/'progress.json', dict(total=len(papers), counts=dict(collections.Counter(progress.values())),
             papers=progress, elapsed_this_session_seconds=time.monotonic()-start, utc=utc(), **Budget().totals()))

    def contain(paper, stage, exc):
        pid = paper['paper_id']
        reason = hard_stop_reason(exc)
        if reason:
            stop_requests(reason)
        save(OUT/'papers'/pid/'runner_error.json',
             metadata_bd.failure(pid, stage, pid, type(exc).__name__, str(exc)[:600]))
        record(pid, 'partial')

    def check_stage(result):
        if (OUT/'STOP_NEW_REQUESTS').exists():
            raise RunnerHardStop((OUT/'STOP_NEW_REQUESTS').read_text('utf8'))  # raise-class: input_integrity
        hard = receipt_hard_stop(result)
        if hard is not None:
            raise hard  # raise-class: input_integrity
        for attempt in result.get('attempts', []):
            if attempt.get('error') and attempt.get('receipt'):
                receipt = read(attempt['receipt'])
                hard = receipt_hard_stop(receipt) or stage_budget_stop(receipt)
                if hard is not None:
                    raise hard  # raise-class: input_integrity
        stop = stage_budget_stop(result)
        if stop is not None:
            raise stop  # raise-class: budget
        if result.get('status') in ('error', 'failed'):
            raise RuntimeError(result.get('error') or packed(result.get('errors', [])))  # raise-class: programming

    try:
        status('running', started_utc=began)
        # Legacy stages catch BudgetStop internally. Schedule one stage at a time
        # and inspect its receipt before a later request. Concurrency policy values
        # remain ceilings. No extraction/transport module needs to change.
        for paper in papers:
            pid = paper['paper_id']
            folder = OUT/'papers'/pid
            if (OUT/'STOP_NEW_REQUESTS').exists():
                record(pid, 'not_started_wave_stop')
                continue
            stage = 'text'
            try:
                prior = read(folder/'vision_done.json') if (folder/'vision_done.json').exists() else None
                vision_only = policy.get('resume_vision_only')
                if vision_only and prior and prior.get('status') == 'complete':
                    check_stage(prior)
                    record(pid, 'reused_complete_vision')
                    continue
                if ((folder/'production_done.json').exists() and read(folder/'production_done.json').get('status') == 'complete'
                        and not vision_only and not text_pipeline.cached_table_gaps(folder)):
                    record(pid, 'reused_complete')
                    continue
                if vision_only:
                    stage = 'vision_prerequisites'
                    required = ('text_done.json', 'inventory.json', 'source_bundle.json', 'metadata_raw.json')
                    missing = [name for name in required if not (folder/name).is_file()]
                    if missing:
                        raise RunnerHardStop('Vision-only prerequisite failure: missing ' + ', '.join(missing))  # raise-class: input_integrity
                    for name in ('text_done.json', 'metadata_raw.json'):
                        cached = read(folder/name)
                        check_stage(cached)
                        if cached.get('status') not in ('complete','partial'):
                            raise RunnerHardStop('Vision-only prerequisite failure: unusable ' + name)  # raise-class: input_integrity
                else:
                    record(pid, 'text_running')
                    check_stage(text_pipeline.one(ds, paper))
                inv = read(folder/'inventory.json')
                bundle = read(folder/'source_bundle.json')
                soc = any(m.get('outcome_domain') == 'SOC' for m in inv.get('metric_registry', []))
                if vision_only and soc:
                    if not (folder/'bd_raw.json').is_file():
                        raise RunnerHardStop('Vision-only prerequisite failure: missing bd_raw.json')  # raise-class: input_integrity
                    cached = read(folder/'bd_raw.json')
                    check_stage(cached)
                    if cached.get('status') not in ('complete','partial'):
                        raise RunnerHardStop('Vision-only prerequisite failure: unusable bd_raw.json')  # raise-class: input_integrity
                if not vision_only:
                    stage = 'metadata'
                    record(pid, 'metadata_running')
                    check_stage(metadata_bd.run_call(ds, pid, 'metadata', inv, bundle, folder))
                if soc and not vision_only:
                    stage = 'bd'
                    record(pid, 'bd_running')
                    check_stage(metadata_bd.run_call(ds, pid, 'bd', inv, bundle, folder))
                stage = 'vision'
                reuse = prior is not None and (prior.get('status') == 'complete' or not policy.get('resume_vision_only'))
                if reuse:
                    check_stage(prior)
                elif key:
                    if oa is None:
                        def check_request(request):
                            if (OUT/'STOP_NEW_REQUESTS').exists():
                                raise RunnerHardStop('Stopped before OpenAI request')  # raise-class: config
                        def check_response(response):
                            if response.status_code == 402:
                                stop_requests('Account-level budget HTTP failure: 402')
                            if response.status_code in (400, 401, 403, 404, 422):
                                stop_requests('Credential/configuration HTTP failure: ' + str(response.status_code))
                            if (OUT/'STOP_NEW_REQUESTS').exists():
                                raise RunnerHardStop('Stopped at OpenAI client boundary')  # raise-class: config
                        oa = OpenAI(api_key=key, base_url='https://api.openai.com/v1',
                             http_client=httpx.Client(trust_env=False, timeout=httpx.Timeout(900, connect=45),
                                 event_hooks={'request':[check_request],'response':[check_response]}), max_retries=0)
                    record(pid, 'vision_running')
                    check_stage(vision_standard.one(oa, paper))
                else:
                    raise RunnerHardStop('Credential failure: no reusable OpenAI credential; zero vision dispatch')  # raise-class: credentials
                stage = 'assembly'
                stat = assemble_one(paper)
                failures = collect_run_failures(OUT, [paper])
                if failures:
                    save(folder/'runner_error.json', {'errors': failures})
                record(pid, 'partial' if failures else stat['status'])
            except Exception as exc:  # except-class: technical
                contain(paper, stage, exc)
                if not (OUT/'STOP_NEW_REQUESTS').exists() and (folder/'text_done.json').exists():
                    try:
                        assemble_one(paper)
                    except Exception as assembly_exc:  # except-class: technical
                        reason = hard_stop_reason(assembly_exc)
                        if reason:
                            stop_requests(reason)
                        failure = read(folder/'runner_error.json')
                        failure['errors'] = [metadata_bd.failure(pid, 'assembly', pid, type(assembly_exc).__name__, str(assembly_exc)[:600])]
                        save(folder/'runner_error.json', failure)
        stats, summary = aggregate()
        for stat in stats:
            pid = stat['paper_id']
            if progress[pid] == 'partial':
                stat['status'] = 'partial'
                folder = OUT/'papers'/pid
                save(folder/'paper_summary.json', stat)
                done = read(folder/'production_done.json')
                done['status'] = 'partial'
                save(folder/'production_done.json', done)
        summary['statuses'] = dict(collections.Counter(s['status'] for s in stats))
        save(OUT/'delivery/paper_summary.json', stats)
        csv_write(OUT/'delivery/逐篇盘点.csv', stats)
        save(OUT/'delivery/combined_summary.json', summary)
        save(OUT/'wave_end.json', dict(started_utc=read(startfile)['started_utc'], finished_utc=utc(),
             this_session_seconds=time.monotonic()-start,
             wall_seconds=(datetime.now(timezone.utc)-datetime.fromisoformat(read(startfile)['started_utc'])).total_seconds(), summary=summary))
        stopped = (OUT/'STOP_NEW_REQUESTS').exists()
        if not stopped:
            (OUT/'STOP_NEW_REQUESTS').write_text('Authorized wave completed. New requests require explicit review.\n', encoding='utf8')
        status('stopped' if stopped else 'finished', summary=summary)
        return stats, summary
    finally:
        ds.close()
        if oa:
            oa.close()


def main():
    if not sys.stdin.isatty():
        raise RuntimeError('Interactive secure local key input required')  # raise-class: credentials
    policy = read(OUT/'run_policy.json')
    ctypes.windll.kernel32.SetConsoleTitleW('CA extraction | temporary credentials')
    warnings.simplefilter('error', getpass.GetPassWarning)
    status('waiting_for_local_key')
    print('Authorized papers only. CNY cap: '+str(policy['combined_cap_cny'])+'; OpenAI USD cap: '+str(policy['wave_openai_cap_usd']), flush=True)
    key = getpass.getpass('Existing OpenAI API key (hidden, never saved; blank cancels): ').strip()
    if not key:
        status('cancelled')
        return
    try:
        run(key)
    except Exception as exc:  # except-class: technical
        status('stopped', error_type=type(exc).__name__, detail=str(exc)[:400] if isinstance(exc, (ValueError, RuntimeError, AssertionError)) else '')
        aggregate()
    finally:
        key = None


if __name__ == '__main__':
    main()
