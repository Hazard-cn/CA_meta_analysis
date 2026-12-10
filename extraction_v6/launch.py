"""Explicitly authorized Standard run: one hidden key, four refillable paper slots."""
import argparse
import getpass
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import closing
from pathlib import Path
from .util import RUN, MODEL, PLAN_SHA256, PROVISIONAL, read, write, sha256, packed
from .budget import Budget, StopController, HardStop, classify_error
from .transport import PaidTerra
from .pipeline import paper_pipeline
from .prepare_policy import validate_policy
from .packet import validate_packet_input

def self_check(run,policy_hash):
    policy=read(run/'run_policy.json')
    if sha256(run/'run_policy.json')!=policy_hash: raise HardStop('Policy SHA256 mismatch')
    validate_policy(policy)
    if policy['plan_sha256']!=PLAN_SHA256: raise HardStop('Plan identity mismatch')
    if sha256(run/'input_manifest.json')!=policy['input_manifest_sha256']: raise HardStop('Input manifest hash mismatch')
    manifest=read(run/'input_manifest.json')
    if len(policy['allowed_paper_ids'])!=30 or len(set(policy['allowed_paper_ids']))!=30 or policy['allowed_paper_ids']!=manifest['selected_paper_ids']:
        raise HardStop('Selection mismatch')
    for item in manifest['files']:
        path=Path(item['path'])
        if not path.is_file() or path.stat().st_size!=item['bytes'] or sha256(path)!=item['sha256']:
            raise HardStop('Frozen input mismatch: '+str(path))
    for pid in policy['allowed_paper_ids']:
        path=run/'packets'/pid/'packet.json'
        if not path.exists() or str(path.resolve()) not in {str(Path(i['path']).resolve()) for i in manifest['files']}:
            raise HardStop('Missing or unfrozen original-PDF packet')
        packet=read(path)
        validate_packet_input(packet)
    if any((run/name).exists() for name in ('STARTED.json','STOP_NEW_REQUESTS','hard_stop.json')):
        raise HardStop('Run already started/stopped; no duplicate dispatch')
    if (run/'ledgers/combined_budget.sqlite').exists(): raise HardStop('Existing ledger requires coordinator review before another run')
    return policy

def preflight_auth(run,key,controller):
    """One non-generating model lookup with the exact paper client configuration."""
    try:
        # Reuse construction, URL, no-retry transport and stop hooks. No budget or
        # paper files exist yet, and neither token counting nor generation runs.
        with closing(PaidTerra(key,None,controller,'preflight',run/'preflight')) as client:
            with controller.dispatch():
                client.client.models.retrieve(MODEL)
    except Exception as exc:
        code=getattr(exc,'status_code',None)
        code=code if type(code) is int else None
        if code in (401,403):
            reason=f'STOP: OpenAI rejected the key (HTTP {code}); nothing was spent'
        elif code==404:
            reason=f'STOP: Model {MODEL} is unavailable to this key (HTTP 404); nothing was spent'
        else:
            reason='STOP: OpenAI authentication preflight failed; no paper started; nothing was spent'
        # Exception messages, bodies and request headers can contain credentials.
        controller.stop(reason)
        detail={'phase':'authentication_preflight','model':MODEL,'status':'failed',
                'status_code':code,'reason':reason,'paper_slots_started':0,'spend_usd':0}
        write(run/'hard_stop.json',detail)
        write(run/'auth_preflight.json',detail)
        print(reason,flush=True)
        return False
    write(run/'auth_preflight.json',{'phase':'authentication_preflight','model':MODEL,
        'status':'passed','operation':'models.retrieve','spend_usd':0})
    print('PASS: OpenAI authentication preflight; no generation or spend.',flush=True)
    return True

def execute(run,policy,key):
    controller=StopController(run)
    if not preflight_auth(run,key,controller):return 2
    budget=Budget(run_dir=run,policy=policy)
    write(run/'STARTED.json',{'started_at':time.time(),'model':MODEL,'slots':4,**PROVISIONAL})
    pending=list(policy['allowed_paper_ids']);failures=[];completed=[]
    def worker(pid):
        folder=run/'papers'/pid
        client=PaidTerra(key,budget,controller,pid,folder)
        try:
            controller.check()
            return paper_pipeline(read(run/'packets'/pid/'packet.json'),client,folder)
        except Exception as exc:
            kind=classify_error(exc)
            if kind=='hard_stop':controller.stop(type(exc).__name__)
            detail={'paper_id':pid,'classification':kind,'error_type':type(exc).__name__,'status_code':getattr(exc,'status_code',None),
                    'output_saturated':any(c.get('output_saturated',False) for c in client.calls),**PROVISIONAL}
            write(folder/'failure.json',detail)
            return {'failure':detail}
        finally:
            records=[r for r in budget.records() if r['paper']==pid]
            ledger=read(folder/'ledger.json') if (folder/'ledger.json').exists() else {'paper_id':pid,'status':'failed','scope':{'checked':'partial artifacts only; see requests and review queue'},**PROVISIONAL}
            ledger.update(cost_usd=sum(r['cost'] or 0 for r in records),
                reserved_or_actual_usd=sum(r['cost'] if r['state']=='settled' else r['reserved'] for r in records),
                provider_calls=client.token_count_requests+client.generation_requests,
                token_count_requests=client.token_count_requests,generation_requests=client.generation_requests,
                reserved_requests=len(records),unknown_cost_requests=sum(r['state']!='settled' for r in records),
                first_pass_seconds=sum(c['seconds'] for c in client.calls if not c['rework']),
                rework_seconds=sum(c['seconds'] for c in client.calls if c['rework']),calls=client.calls)
            write(folder/'ledger.json',ledger)
            client.close()
    with ThreadPoolExecutor(max_workers=4) as pool:
        active={}
        while pending or active:
            while pending and len(active)<4 and not controller.event.is_set():
                pid=pending.pop(0);active[pool.submit(worker,pid)]=pid
            if not active: break
            done,_=wait(active,timeout=1,return_when=FIRST_COMPLETED)
            for future in done:
                pid=active.pop(future);result=future.result()
                if 'failure' in result:failures.append(result['failure'])
                else:completed.append(pid)
                print(pid+': '+('failed' if 'failure' in result else 'completed'),flush=True)
    write(run/'run_result.json',{'completed':completed,'failures':failures,'not_started':pending,'totals':budget.totals(),**PROVISIONAL})
    from .score_dev30 import run_score
    run_score(run)
    return 2 if controller.event.is_set() else 1 if failures else 0

def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--execution-mode',choices=('offline','live'),default='offline')
    parser.add_argument('--manifest')
    parser.add_argument('--table-mode',choices=('interpret_ocr','replay_observations','auto_prefer_replay'),default='interpret_ocr')
    parser.add_argument('--figure-index',default='D:/CA_meta_analysis/reports/gpt_remaining_figures_20261201/codex_subscription_20261201/UNIFIED_INDEX.json')
    parser.add_argument('--figure-tier',choices=('explicit_mean','legacy_central','none'),default='explicit_mean')
    parser.add_argument('--run-dir')
    parser.add_argument('--strict-dev30-policy',action='store_true')
    parser.add_argument('--policy-sha256')
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--authorize-total-usd',type=float)
    parser.add_argument('--authorize-per-paper-usd',type=float)
    parser.add_argument('--confirm-key-revoked',action='store_true')
    raw_args=list(sys.argv[1:] if argv is None else argv)
    args=parser.parse_args(raw_args)
    offline_only=('--manifest','--table-mode','--figure-index','--figure-tier','--run-dir','--strict-dev30-policy')
    supplied={token.split('=',1)[0] for token in raw_args if token.startswith('--') and token!='--'}
    if args.execution_mode=='live' and any(option.startswith(token) for option in offline_only for token in supplied):
        parser.error('offline-only flags cannot be combined with --execution-mode live; live retains the historical Dev-30 PDF-only policy. Use --execution-mode offline for archived OCR, replay and figures. No key prompt or provider call was made.')
    if args.execution_mode=='offline':
        if not args.manifest or not args.run_dir:
            parser.error('Offline execution requires --manifest and --run-dir; no key or TTY is needed')
        from .offline_run import execute as execute_offline
        return execute_offline(args)
    try:
        policy=self_check(RUN,args.policy_sha256)
        if not args.execute:
            print('PASS: policy and frozen inputs verified; no prompt, no provider calls.');return 0
        if (args.authorize_total_usd,args.authorize_per_paper_usd,args.confirm_key_revoked)!=(policy['total_cap_usd'],policy['per_paper_cap_usd'],True):
            raise HardStop('Explicit owner cap authorization and key-revocation confirmation required')
        if not sys.stdin.isatty(): raise HardStop('Hidden prompt requires an interactive terminal')
    except Exception as exc:
        print('STOP: '+str(exc));return 2
    # Never use environment credentials or getpass echo fallback.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            key=getpass.getpass('OpenAI key (hidden): ')
        original_length=len(key)
        key=key.strip()
        print(f'Key sanity: characters={len(key)}; whitespace_removed={original_length!=len(key)}; starts_with_sk={key.startswith("sk-")}',flush=True)
        if not key: print('STOP: empty key');return 2
        return execute(RUN,policy,key)
    except BaseException as exc:
        # Do not print exceptions or tracebacks which could contain the key.
        print('STOP: '+type(exc).__name__);return 2
    finally:
        key=None

if __name__=='__main__': raise SystemExit(main())
