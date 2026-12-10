"""Local hidden-input key, memory only, true Batch rehearsal only."""
import ctypes,getpass,sys,warnings,httpx,collections,traceback
from openai import OpenAI,APIConnectionError,APITimeoutError
from common import *
from vision_batch import *
from batch_transport import counted_spec,execute_phase

def status(phase,**kw):save(OUT/'vision_secure_status.json',{'phase':phase,'utc':utc(),'pid':os.getpid(),'credential_persisted':False,**kw})

def run(key):
    start=utc();timer=time.monotonic()
    while not (OUT/'text_summary.json').exists():status('waiting_for_text_stage');time.sleep(20)
    client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',http_client=httpx.Client(trust_env=False,timeout=180),max_retries=0)
    try:
        jobs=prepare_jobs();status('counting_planning_inputs',figures=len(jobs));specs=[]
        for j in jobs:
            args,schema=arguments(j,'plan');specs.append(counted_spec(client,'plan_'+j['paper_id']+'_'+j['job_id'],j,'plan',args,schema))
        save(OUT/'planning_budget_estimate.json',[{k:v for k,v in s.items() if k not in ('body','schema')} for s in specs]);status('planning_batch',figures=len(jobs))
        plans=execute_phase(client,'plan',specs);save(OUT/'planning_results.json',plans)
        reads=[];frozen=[];errors=[]
        for j in jobs:
            result=next(r for r in plans if r['job_id']==j['job_id'])
            if result['status']!='complete':errors.append({'paper_id':j['paper_id'],'job_id':j['job_id'],'error':result.get('error')});continue
            try:
                items=freeze_slots(j,result['data']);frozen.append({**j,'items':items,'planning_unresolved':result['data']['unresolved'],'excluded_series':result['data']['excluded_series'],'slot_origin':'automatic_Terra_Batch_from_source_image_no_previous_receipts'})
                for i in range(0,len(items),16):
                    chunk=items[i:i+16];args,schema=arguments(j,'read',chunk);reads.append(counted_spec(client,'read_'+j['paper_id']+'_'+j['job_id']+'_'+str(i//16),j,'read',args,schema,chunk))
            except Exception as e:errors.append({'paper_id':j['paper_id'],'job_id':j['job_id'],'error':type(e).__name__+': '+str(e)[:250]})
        save(OUT/'frozen_figure_slots.json',frozen);save(OUT/'planning_errors.json',errors);save(OUT/'reading_budget_estimate.json',[{k:v for k,v in s.items() if k not in ('body','schema','items')} for s in reads]);status('reading_batch',figures=len(frozen),slots=sum(len(j['items']) for j in frozen),requests=len(reads))
        results=execute_phase(client,'read',reads)
        for r in results:
            if r['status']=='complete':
                try:validate_reads(r['data'],r['items'])
                except ValueError as e:r.update(status='error',error=str(e))
        save(OUT/'reading_results.json',results)
        save(OUT/'vision_summary.json',{'started_utc':start,'finished_utc':utc(),'wall_seconds':time.monotonic()-timer,'model':MODEL,'transport':'real_OpenAI_Batch_API','figures':len(jobs),'blind_figures':sum(not j['diagnostic'] for j in jobs),'slots':sum(len(j['items']) for j in frozen),'planning_errors':errors,'reading_statuses':dict(collections.Counter(r['status'] for r in results)),**Budget().totals()})
    finally:client.close()

def main():
    if not sys.stdin.isatty():raise RuntimeError('Local interactive secure input required')
    ctypes.windll.kernel32.SetConsoleTitleW('CA 10篇真实Batch彩排 | OpenAI上限 $0.80')
    warnings.simplefilter('error',getpass.GetPassWarning);status('waiting_for_local_input')
    print('仅运行已冻结的10篇彩排及指定旧图诊断，全量继续冻结。OpenAI本轮硬上限 $0.80。密钥只保存在当前进程内存，不写入文件。',flush=True)
    key=getpass.getpass('请在本机输入已有 OpenAI 密钥并按回车，输入不回显；空回车取消：').strip()
    if not key:status('cancelled');return
    try:
        status('running')
        while True:
            try:run(key);break
            except (APIConnectionError,APITimeoutError):status('connection_recovery_key_retained');time.sleep(30)
        status('finished',budget=Budget().totals())
    except Exception as e:
        detail=str(e)[:300] if isinstance(e,(ValueError,BudgetStop,RuntimeError)) else ''
        status('stopped',error_type=type(e).__name__,http_status=getattr(e,'status_code',None),detail=detail,budget=Budget().totals())
    finally:key=None

if __name__=='__main__':main()
