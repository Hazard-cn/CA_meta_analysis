"""Offline by default; paid execution requires explicit cap authorization and a hidden TTY prompt."""
import argparse
import getpass
import signal
import sys
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import contextmanager
from pathlib import Path
from .budget import Budget, GateStop, StopController
from .common import FLAGS, MODEL, ROOT, RUN, REPORTS, iso, parse_time, read, sha256, utcnow, write
from .pipeline import paper_pipeline, pending_queue
from .prepare import base_policy, continuation_fields
from .report import generate
from .transport import Transport, classify_error, make_client

def self_check(run, policy_hash, resume=False, clock=utcnow, verify_code=True):
    run = Path(run)
    if sha256(run / 'run_policy.json') != policy_hash:
        raise ValueError('Policy SHA256 mismatch')
    policy = read(run / 'run_policy.json')
    expected_policy = base_policy()
    if 'continuation_new_spend_cap_usd' in policy:
        expected_policy.update(continuation_fields(policy['ledger_committed_before_continuation_usd']))
        if not resume:
            raise ValueError('Continuation requires --resume')
    for key, value in expected_policy.items():
        if policy.get(key) != value:
            raise ValueError('Policy differs from bounded contract: ' + key)
    if sha256(run / 'queue.json') != policy['queue_sha256']:
        raise ValueError('Queue SHA256 mismatch')
    queue = read(run / 'queue.json')
    if len(queue) != 1616 or len({p['paper_id'] for p in queue}) != 1616:
        raise ValueError('Invalid main queue size or duplicate IDs')
    if clock() >= parse_time(policy['operational_cutoff']):
        raise ValueError('Operational cutoff already passed')
    if clock() >= parse_time(policy['request_dispatch_deadline']):
        raise ValueError('Request dispatch deadline already passed')
    if not resume and clock() >= parse_time(policy['paper_admission_deadline']):
        raise ValueError('New-paper admission deadline already passed')
    if (run / 'STOP_NEW_REQUESTS').exists() or (run / 'hard_stop.json').exists():
        raise ValueError('Run stop marker exists; never clear automatically')
    ledger = run / 'ledger/budget.sqlite'
    if ledger.exists() and not resume:
        raise ValueError('Existing ledger requires --resume')
    if (run / 'STARTED.json').exists() and not resume:
        raise ValueError('Existing STARTED marker requires --resume')
    if (run / 'papers').exists() and not resume:
        raise ValueError('Existing paper artifacts require --resume')
    if resume and (run / 'STARTED.json').exists() and not ledger.exists():
        raise ValueError('Started run has no ledger; refuse unsafe recovery')
    if verify_code:
        current = {str(p.relative_to(ROOT)).replace('\\', '/') for p in (ROOT / 'figure_run').rglob('*.py')}
        if current != set(policy['code_sha256']):
            raise ValueError('Code file set differs from policy')
        for relative, expected in policy['code_sha256'].items():
            path = (ROOT / relative).resolve()
            if not path.is_relative_to((ROOT / 'figure_run').resolve()) or sha256(path) != expected:
                raise ValueError('Code SHA256 mismatch')
    return policy

@contextmanager
def run_lock(run):
    """OS lock survives only while this launcher is alive; stale file contents are harmless."""
    import msvcrt
    path = Path(run) / '.launcher.lock'
    with path.open('a+b') as f:
        f.seek(0, 2)
        if f.tell() == 0:
            f.write(b'0')
            f.flush()
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ValueError('Another launcher holds the run lock') from None
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

def preflight(run, key, controller, http_transport=None):
    client = make_client(key, controller, http_transport)
    try:
        with controller.dispatch():
            client.models.retrieve(MODEL)
        write(Path(run) / 'auth_preflight.json', {'status': 'passed', 'model': MODEL, 'operation': 'models.retrieve',
                                               'generations': 0, 'spend_usd': 0, 'at': iso(), **FLAGS})
        print('PASS: one non-generating model preflight; no generation spend.', flush=True)
        return True
    except Exception as exc:
        detail = classify_error(exc)
        write(Path(run) / 'auth_preflight.json', {**detail, 'status': 'failed', 'model': MODEL,
                                               'operation': 'models.retrieve', 'generations': 0,
                                               'spend_usd': 0, 'at': iso(), **FLAGS})
        controller.stop('auth_preflight_failed', hard=True)
        print('STOP: authentication/model preflight failed; HTTP=' + str(detail['status_code']) + '; no generation spend.', flush=True)
        return False
    finally:
        client.close()

def execute(run, policy, key, slots=4, http_transport=None, clock=utcnow):
    run = Path(run)
    controller = StopController(run, policy, clock=clock)
    transport, budget, exit_reason, pool = None, None, None, None
    old_signal = None
    if threading.current_thread() is threading.main_thread():
        old_signal = signal.signal(signal.SIGINT, lambda *_: controller.stop('ctrl_c'))
    try:
        if not preflight(run, key, controller, http_transport):
            exit_reason = 'auth_preflight_failed'
            return 2
        budget = Budget(run, policy['total_cap_usd'])
        # Count historical rejected requests so resume cannot reset the 5x400 safety limit.
        import json
        controller.bad_requests = max(controller.bad_requests, sum((json.loads(r['audit'] or '{}').get('status_code') in (400, 422)) for r in budget.records()))
        if controller.bad_requests >= 5:
            controller.stop('systematic_400_422', hard=True)
            return 2
        runtime_policy = {**policy, 'paper_slots': slots}
        transport = Transport(key, budget, controller, runtime_policy,
                              semaphore=threading.BoundedSemaphore(slots * policy['figure_concurrency']),
                              http_transport=http_transport)
        if not (run / 'STARTED.json').exists():
            write(run / 'STARTED.json', {'at': iso(), 'model': MODEL, 'paper_slots': slots, **FLAGS})
        write(run / 'runtime_config.json', {'paper_slots': slots, 'figure_concurrency': policy['figure_concurrency'],
                                          'global_inflight_cap': slots * policy['figure_concurrency'], **FLAGS})
        queue = pending_queue(read(run / 'queue.json'), run)
        ramp = threading.Event()
        active = {}
        admission_open = True
        last_summary = time.monotonic()
        pool = ThreadPoolExecutor(max_workers=slots)
        while queue or active:
            limit = slots if ramp.is_set() else 1
            while queue and len(active) < limit and admission_open:
                try:
                    controller.check('paper', budget)
                except GateStop as exc:
                    exit_reason, admission_open = exc.reason, False
                    break
                paper = queue.pop(0)
                print(f'START {paper["paper_id"]} committed_usd={budget.totals()["committed_usd"]:.6f}', flush=True)
                active[pool.submit(paper_pipeline, paper, run, transport, runtime_policy, ramp.set)] = paper['paper_id']
            if not active:
                break
            done, _ = wait(active, timeout=.5, return_when=FIRST_COMPLETED)
            for future in done:
                pid = active.pop(future)
                try:
                    status = future.result()['status']
                except Exception as exc:
                    status = 'failed'
                    write(run / 'papers' / pid / 'paper_status.json', {'paper_id': pid, 'status': status,
                                                                   'error_type': type(exc).__name__, **FLAGS})
                print(f'END {pid} status={status} committed_usd={budget.totals()["committed_usd"]:.6f}', flush=True)
            if time.monotonic() - last_summary >= 60:
                progress = generate(run)
                papers_done = sum(v for k, v in progress['papers'].items() if k not in ('not_started', 'in_progress', 'stopped'))
                remaining = (parse_time(policy['operational_cutoff']) - clock()).total_seconds()
                print(f'SUMMARY papers_done={papers_done} figures_extracted={progress["figures"]["extracted"]} '
                      f'settled_usd={progress["spend"]["measured_settled_usd"]:.6f} '
                      f'committed_usd={progress["spend"]["committed_usd"]:.6f} cutoff_seconds={remaining:.0f}', flush=True)
                last_summary = time.monotonic()
        exit_reason = controller.reason or exit_reason
        return 2 if controller.event.is_set() else 0
    except BaseException as exc:
        exit_reason = 'launcher_' + type(exc).__name__
        controller.stop(exit_reason)
        print('STOP: ' + exit_reason + '; waiting for in-flight requests.', flush=True)
        return 2
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=False)
        if transport is not None:
            transport.close()
        try:
            progress = generate(run, exit_reason=exit_reason or controller.reason)
            write(run / 'run_result.json', {**progress, 'ended_at': iso(), 'status': 'finished' if not exit_reason else 'stopped', **FLAGS})
        except Exception as exc:
            write(run / 'run_result.json', {'status': 'finalization_failed', 'error_type': type(exc).__name__,
                                         'stop_reason': exit_reason, **FLAGS})
        if old_signal is not None:
            signal.signal(signal.SIGINT, old_signal)

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--policy-sha256', required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--authorize-total-usd', type=str)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--paper-slots', type=int)
    parser.add_argument('--confirm-user-approved-slots', action='store_true')
    args = parser.parse_args(argv)
    key = None
    policy_verified, execution_entered = False, False
    prelaunch_reason = 'prelaunch_stopped'
    try:
        policy = self_check(RUN, args.policy_sha256, args.resume)
        policy_verified = True
        if args.paper_slots is not None and not args.confirm_user_approved_slots:
            raise ValueError('--paper-slots requires --confirm-user-approved-slots')
        slots = args.paper_slots if args.paper_slots is not None else 4
        if not 1 <= slots <= policy['max_user_approved_paper_slots']:
            raise ValueError('Paper slots must be between 1 and ' + str(policy['max_user_approved_paper_slots']))
        if not args.execute:
            print('PASS: policy, queue, code, run state and deadline verified offline; no prompt, no network.')
            return 0
        from decimal import Decimal
        authorization = policy.get('continuation_new_spend_cap_usd', policy['total_cap_usd'])
        if args.authorize_total_usd is None or Decimal(args.authorize_total_usd) != Decimal(str(authorization)):
            raise ValueError('Explicit --authorize-total-usd ' + str(authorization) + ' required')
        kind = 'continuation new spend cap' if 'continuation_new_spend_cap_usd' in policy else 'total spend cap'
        print(f'PASS: accepted authorization USD {authorization} ({kind}); resulting ledger cap USD {policy["total_cap_usd"]}.', flush=True)
        if not sys.stdin.isatty():
            raise ValueError('Hidden key prompt requires a TTY')
        with run_lock(RUN):
            self_check(RUN, args.policy_sha256, args.resume)
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                key = getpass.getpass('OpenAI key (hidden): ')
            original_length = len(key)
            key = key.strip()
            print(f'Key sanity: characters={len(key)}; whitespace_removed={original_length != len(key)}; starts_with_sk={key.startswith("sk-")}', flush=True)
            if not key:
                print('STOP: empty key.')
                prelaunch_reason = 'empty_key'
                return 2
            execution_entered = True
            return execute(RUN, policy, key, slots)
    except Exception as exc:
        # Validation errors contain only local contract facts. After key entry, print only type.
        print('STOP: ' + (type(exc).__name__ if key is not None else str(exc)))
        prelaunch_reason = 'prelaunch_' + type(exc).__name__
        return 2
    finally:
        key = None
        if args.execute and policy_verified and not execution_entered:
            try:
                progress = generate(RUN, exit_reason=prelaunch_reason)
                write(RUN / 'run_result.json', {**progress, 'status': 'not_started', 'ended_at': iso(), **FLAGS})
            except Exception:
                # A failed validation/report must never create a ledger or initiate a provider call.
                print('STOP: pre-launch report could not be written.')

if __name__ == '__main__':
    raise SystemExit(main())
