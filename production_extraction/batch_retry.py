"""Explicitly authorized cancel/re-submit, retaining usage and partial successes."""
import ctypes,getpass,sys,warnings,httpx,copy,collections
from openai import OpenAI,APIConnectionError,APITimeoutError,APIStatusError
from common import *
from vision_batch import arguments,freeze_slots,validate_reads,prepare_jobs
from batch_transport import safe_read,counted_spec,execute_phase,execute_wave,TERMINAL

def status(phase,**kw):save(OUT/'vision_secure_status.json',{'phase':phase,'utc':utc(),'pid':os.getpid(),'credential_persisted':False,**kw})

def retry_specs(old,all_specs,label):
    successful={r['job_id']:r for r in old if r['status']=='complete'}
    return successful,[{**s,'custom_id':s['custom_id']+'_'+label} for s in all_specs if s['job_id'] not in successful]

def cancel_and_settle(client,name,reason='explicit_user_request_to_resubmit_stalled_batch'):
    folder=OUT/'batches'/name;state=read(folder/'state.json');bid=state['batch_id'];audit=folder/'retry_cancellation.json'
    batch=safe_read(client.batches.retrieve,bid)
    if batch.status not in TERMINAL and batch.status!='cancelling':
        save(audit,{'batch_id':bid,'cancel_requested_utc':utc(),'reason':reason})
        try:batch=safe_read(client.batches.cancel,bid)
        except APIStatusError as e:
            if e.status_code not in (400,409):raise
            batch=safe_read(client.batches.retrieve,bid)
    while batch.status not in TERMINAL:
        status('cancelling_old_batch',batch_id=bid,provider_status=batch.status)
        save(audit,{'batch_id':bid,'latest_utc':utc(),'receipt':batch.model_dump(mode='json')});time.sleep(20);batch=safe_read(client.batches.retrieve,bid)
    save(audit,{'batch_id':bid,'terminal_utc':utc(),'receipt':batch.model_dump(mode='json')})
    # Existing Batch ID is always resumed; execute_wave cannot submit it again.
    manifest=read(folder/'manifest.json');lines=[json.loads(s) for s in (folder/'input.jsonl').read_text(encoding='utf8').splitlines() if s.strip()];bodies={s['custom_id']:s['body'] for s in lines}
    specs=[{**m,'body':bodies[m['custom_id']]} for m in manifest]
    return execute_wave(client,name,specs),specs

def read_plans(client,jobs,plans,retry_label):
    frozen=[];errors=[];specs=[]
    for j in jobs:
        r=next((r for r in plans if r['job_id']==j['job_id']),None)
        if not r or r['status']!='complete':errors.append({'job_id':j['job_id'],'paper_id':j['paper_id'],'error':r.get('error') if r else 'No planning receipt'});continue
        try:
            items=freeze_slots(j,r['data']);frozen.append({**j,'items':items,'planning_unresolved':r['data']['unresolved'],'excluded_series':r['data']['excluded_series'],'slot_origin':'automatic_Terra_Batch_from_source_image_no_previous_receipts'})
            for i in range(0,len(items),16):
                chunk=items[i:i+16];args,schema=arguments(j,'read',chunk);specs.append(counted_spec(client,'read_'+j['paper_id']+'_'+j['job_id']+'_'+str(i//16)+'_'+retry_label,j,'read',args,schema,chunk))
        except (ValueError,KeyError) as e:errors.append({'job_id':j['job_id'],'paper_id':j['paper_id'],'error':str(e)[:300]})
    save(OUT/'frozen_figure_slots.json',frozen);save(OUT/'planning_errors.json',errors);save(OUT/'reading_budget_estimate.json',[{k:v for k,v in s.items() if k not in ('body','schema','items')} for s in specs])
    status('reading_batch',requests=len(specs),slots=sum(len(j['items']) for j in frozen))
    results=execute_phase(client,'read_'+retry_label,specs)
    for r in results:
        if r['status']=='complete':
            try:validate_reads(r['data'],r['items'])
            except ValueError as e:r.update(status='error',error=str(e))
    save(OUT/'reading_results.json',results);return frozen,errors,results

def run(key):
    authorization=read(OUT/'batch_retry_authorization.json');assert authorization['authorized'] and authorization['action']=='cancel_and_resubmit';label=authorization['retry_label']
    client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',http_client=httpx.Client(trust_env=False,timeout=180),max_retries=0);start=time.monotonic();began=utc()
    try:
        old=[];all_specs=[]
        for name in authorization['batch_names']:
            results,specs=cancel_and_settle(client,name);old+=results;all_specs+=specs
        save(OUT/'superseded_planning_results.json',old)
        successful,retry=retry_specs(old,all_specs,label)
        save(OUT/'retry_plan.json',{'label':label,'old_batches':authorization['batch_names'],'preserved_successes':len(successful),'resubmit_requests':len(retry),'new_maximum_usd':sum(s['maximum_usd'] for s in retry),'old_usage_or_maximum_retained':True,'same_frozen_input_bodies':True,'budget_before':Budget().totals()})
        stop=OUT/'STOP_NEW_REQUESTS'
        if stop.exists():stop.rename(OUT/('RETRY_PREPARATION_STOP_'+label+'.txt'))
        status('retry_planning_batch',requests=len(retry),preserved_successes=len(successful))
        newer=execute_phase(client,'plan_'+label,retry);plans=list(successful.values())+newer;save(OUT/'planning_results.json',plans)
        jobs=prepare_jobs();frozen,errors,reads=read_plans(client,jobs,plans,label)
        save(OUT/'vision_summary.json',{'started_utc':began,'finished_utc':utc(),'wall_seconds':time.monotonic()-start,'model':MODEL,'transport':'real_OpenAI_Batch_API','explicit_retry':label,'figures':len(jobs),'blind_figures':sum(not j['diagnostic'] for j in jobs),'slots':sum(len(j['items']) for j in frozen),'planning_errors':errors,'reading_statuses':dict(collections.Counter(r['status'] for r in reads)),**Budget().totals()})
    finally:client.close()

def main():
    if not sys.stdin.isatty():raise RuntimeError('Local interactive secure input required')
    ctypes.windll.kernel32.SetConsoleTitleW('CA Batch取消与重提 | 总上限 $0.80');warnings.simplefilter('error',getpass.GetPassWarning);status('waiting_for_local_retry_input')
    print('按已批准的指令取消旧 Batch 并重新提交；旧费用/未知费用保留计入总上限 $0.80。密钥只保存在本进程内存。',flush=True)
    key=getpass.getpass('请在本机输入已有密钥并按回车，输入不回显；空回车取消：').strip()
    if not key:status('cancelled');return
    try:
        while True:
            try:run(key);break
            except (APIConnectionError,APITimeoutError):status('connection_recovery_key_retained');time.sleep(30)
        status('finished',budget=Budget().totals())
    except Exception as e:status('stopped',error_type=type(e).__name__,http_status=getattr(e,'status_code',None),detail=str(e)[:300] if isinstance(e,(ValueError,RuntimeError)) else '',budget=Budget().totals())
    finally:key=None

if __name__=='__main__':main()
