"""Authorized rehearsal-only Standard Responses path, retaining all old costs."""
import collections
import ctypes
import getpass
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
import jsonschema
from openai import OpenAI, APIStatusError

from common import *
from batch_retry import cancel_and_settle
from batch_transport import counted_spec, ledger, reconcile_confirmed_zero_batches
from vision_batch import arguments, freeze_slots, prepare_jobs, response_text, validate_reads


def status(phase, **details):
    save(OUT/'vision_secure_status.json', {'phase':phase, 'utc':utc(),
        'pid':os.getpid(), 'credential_persisted':False, **details})


def standard_spec(client, job, phase, items=None, index=0):
    args, schema = arguments(job, phase, items)
    args['service_tier'] = 'default'
    spec = counted_spec(client, 'std_'+phase+'_'+job['job_id']+'_'+str(index),
                        job, phase, args, schema, items)
    spec['maximum_usd'] *= 2
    spec['transport'] = 'OpenAI_Standard_Responses'
    return spec


def request(client, spec):
    folder = OUT/'standard_requests'/spec['custom_id']
    resultfile = folder/'result.json'
    if resultfile.exists():
        result = read(resultfile)
        if result['body_sha256'] != spec['body_sha256']:
            raise ValueError('Cached request body changed')
        return result
    key = spec['custom_id']
    existing = next((r for r in Budget().records() if r['key']==key), None)
    if existing:
        raise BudgetStop('Prior Standard request has no recoverable result; unknown cost retained, no duplicate request')
    metadata = {k:v for k,v in spec.items() if k!='body'}
    save(folder/'request.json', metadata)
    Budget().reserve_many([dict(key=key, provider='openai', paper=spec['paper_id'],
                               phase=spec['phase'], reserved=spec['maximum_usd'])])
    try:
        ledger().reserve(key, spec['maximum_usd'])
    except Exception:
        Budget().settle(key, 0, {'reason':'second_ledger_rejected_before_dispatch'})
        raise
    started = utc(); start = time.monotonic(); receipt = {}; trace = {'events':{}}
    result = {**metadata, 'batch_id':None, 'status':'error', 'cost_usd':None,
              'usage':None, 'response_id':None, 'started_utc':started}
    try:
        terminal = None
        with client.responses.stream(**spec['body']) as stream:
            for event in stream:
                trace['events'][event.type] = trace['events'].get(event.type, 0)+1
                if event.type=='response.created':
                    trace['response_id'] = event.response.id
                    save(folder/'stream_trace.json', trace)
                if event.type in ('response.completed','response.incomplete','response.failed'):
                    terminal = event.response
                    receipt = terminal.model_dump(mode='json')
                    save(folder/'provider_receipt.json', receipt)
            if terminal is None:
                terminal = stream.get_final_response()
                receipt = terminal.model_dump(mode='json')
                save(folder/'provider_receipt.json', receipt)
        usage = receipt.get('usage')
        cost = openai_cost(usage, batch=False) if usage else None
        audit = {'usage':usage, 'response_id':receipt.get('id'), 'provider_status':receipt.get('status'),
                 'transport':'OpenAI_Standard_Responses', 'pricing':'documented_Terra_Standard_no_Batch_discount',
                 'service_tier':receipt.get('service_tier'), 'account_invoice_verified':False,
                 'request_started_utc':started, 'request_completed_utc':utc()}
        Budget().settle(key, cost, audit); ledger().settle(key, cost, audit)
        result.update(cost_usd=cost, usage=usage, response_id=receipt.get('id'))
        if receipt.get('status')!='completed':
            raise ValueError('Response incomplete: '+str(receipt.get('incomplete_details') or receipt.get('error'))[:180])
        data = json.loads(response_text(receipt))
        jsonschema.validate(data, spec['schema'])
        if spec['phase']=='read': validate_reads(data, spec['items'])
        result.update(status='complete', data=data)
    except Exception as exc:
        record = next(r for r in Budget().records() if r['key']==key)
        if record['state']=='reserved':
            usage = receipt.get('usage')
            cost = openai_cost(usage, batch=False) if usage else None
            if not usage and isinstance(exc, APIStatusError) and exc.status_code in (400,401,403,404,422,429): cost=0
            audit = {'usage':usage, 'response_id':trace.get('response_id'), 'error_type':type(exc).__name__,
                     'http_status':getattr(exc,'status_code',None), 'transport':'OpenAI_Standard_Responses',
                     'pricing':'documented_Terra_Standard_no_Batch_discount', 'account_invoice_verified':False,
                     'request_started_utc':started, 'request_completed_utc':utc()}
            Budget().settle(key,cost,audit); ledger().settle(key,cost,audit)
            result.update(cost_usd=cost,usage=usage,response_id=trace.get('response_id'))
        result.update(error_type=type(exc).__name__, error=str(exc).split('\n')[0][:250] if isinstance(exc, ValueError) else type(exc).__name__)
    result.update(seconds=time.monotonic()-start, finished_utc=utc())
    save(folder/'stream_trace.json',trace); save(resultfile,result)
    return result


def execute_phase(client, phase, specs):
    results=[]
    def progress():
        save(OUT/'standard_progress.json', {'phase':phase, 'total':len(specs), 'done':len(results),
            'completed':sum(r['status']=='complete' for r in results),
            'failed':sum(r['status']!='complete' for r in results), 'utc':utc(), **Budget().totals()})
    progress()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures={pool.submit(request,client,s):s for s in specs}
        for future in as_completed(futures):
            spec=futures[future]
            try: result=future.result()
            except BudgetStop as exc:
                result={**{k:v for k,v in spec.items() if k!='body'}, 'batch_id':None,
                        'status':'not_dispatched_budget_guard', 'error':str(exc), 'cost_usd':0, 'usage':None}
            results.append(result);progress()
    return results


def run(key):
    auth=read(OUT/'standard_switch_authorization.json')
    assert auth['authorized'] and auth['action']=='cancel_batch_then_finish_with_terra_standard'
    assert read(OUT/'run_policy.json')['full_batch_authorized'] is False
    start=time.monotonic(); began=utc()
    client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',
                  http_client=httpx.Client(trust_env=False,timeout=900),max_retries=0)
    try:
        reused={}
        for name in auth['cancel_batches']:
            old,_=cancel_and_settle(client,name,reason='explicit_user_authorized_switch_to_Terra_Standard')
            for r in old:
                if r['status']=='complete': reused[r['job_id']]=r
        reconcile_confirmed_zero_batches()
        save(OUT/'standard_reused_batch_results.json',list(reused.values()))
        policy=read(OUT/'run_policy.json')
        if not (OUT/'run_policy_before_standard.json').exists():save(OUT/'run_policy_before_standard.json',policy)
        policy.update(vision_transport='Standard',full_vision_transport='Batch',standard_switch_authorized=True)
        save(OUT/'run_policy.json',policy)
        stop=OUT/'STOP_NEW_REQUESTS'
        if stop.exists():os.replace(stop,OUT/'STANDARD_SWITCH_PREPARATION_STOP.txt')
        jobs=prepare_jobs()
        specs=[standard_spec(client,j,'plan') for j in jobs if j['job_id'] not in reused]
        save(OUT/'standard_planning_budget.json',[{k:v for k,v in s.items() if k not in ('body','schema')} for s in specs])
        status('standard_planning',requests=len(specs),reused_plans=len(reused))
        plans=list(reused.values())+execute_phase(client,'plan',specs)
        save(OUT/'planning_results.json',plans)
        frozen=[];errors=[];reads=[]
        for job in jobs:
            result=next((r for r in plans if r['job_id']==job['job_id']),None)
            if not result or result['status']!='complete':
                errors.append({'job_id':job['job_id'],'paper_id':job['paper_id'],'error':result.get('error') if result else 'No planning result'});continue
            try:
                items=freeze_slots(job,result['data'])
                frozen.append({**job,'items':items,'planning_unresolved':result['data']['unresolved'],
                    'excluded_series':result['data']['excluded_series'],
                    'slot_origin':'automatic_Terra_from_source_image_no_previous_numerical_receipts',
                    'planning_transport':result.get('transport','OpenAI_Batch')})
                for i in range(0,len(items),16):
                    reads.append(standard_spec(client,job,'read',items[i:i+16],i//16))
            except (ValueError,KeyError) as exc:
                errors.append({'job_id':job['job_id'],'paper_id':job['paper_id'],'error':str(exc)[:250]})
        save(OUT/'frozen_figure_slots.json',frozen);save(OUT/'planning_errors.json',errors)
        save(OUT/'standard_reading_budget.json',[{k:v for k,v in s.items() if k not in ('body','schema','items')} for s in reads])
        status('standard_reading',requests=len(reads),slots=sum(len(j['items']) for j in frozen))
        results=execute_phase(client,'read',reads);save(OUT/'reading_results.json',results)
        save(OUT/'vision_summary.json',{'started_utc':began,'finished_utc':utc(),'wall_seconds':time.monotonic()-start,
            'model':MODEL,'transport':'OpenAI_Standard_Responses_after_cancelled_Batch',
            'real_batch_reading_completed':False,'figures':len(jobs),'blind_figures':sum(not j['diagnostic'] for j in jobs),
            'slots':sum(len(j['items']) for j in frozen),'reused_batch_plans':len(reused),
            'planning_errors':errors,'reading_statuses':dict(collections.Counter(r['status'] for r in results)),**Budget().totals()})
    finally:client.close()


def main():
    if not sys.stdin.isatty():raise RuntimeError('Local interactive secure input required')
    ctypes.windll.kernel32.SetConsoleTitleW('CA Terra标准接口彩排 | 总上限 $0.80')
    warnings.simplefilter('error',getpass.GetPassWarning)
    status('waiting_for_local_standard_input')
    print('先取消并结算现有 Batch，再用 Terra 标准接口续跑。旧费用及未知费用计入原 $0.80 上限。密钥只在本进程内存。',flush=True)
    key=getpass.getpass('请输入已有密钥并按回车，输入不回显；空回车取消：').strip()
    if not key:status('cancelled');return
    try:run(key);status('finished',budget=Budget().totals())
    except Exception as exc:
        status('stopped',error_type=type(exc).__name__,http_status=getattr(exc,'status_code',None),
               detail=str(exc)[:300] if isinstance(exc,(ValueError,RuntimeError)) else '',budget=Budget().totals())
    finally:key=None


if __name__=='__main__':main()
