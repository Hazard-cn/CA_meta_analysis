"""Exactly one authorized wave; authenticated key remains only in this process."""
import getpass,warnings,ctypes,threading,collections,concurrent.futures
import httpx
from openai import OpenAI
from common import *
import text_pipeline,vision_standard
from assemble import assemble_one,aggregate

def status(phase,**details):save(OUT/'run_status.json',dict(phase=phase,utc=utc(),pid=os.getpid(),credential_persisted=False,**details,**Budget().totals()))
def run(key):
    policy=read(OUT/'run_policy.json');manifest=read(OUT/'wave_manifest.json');papers=manifest['papers']
    assert policy['wave_id']=='wave01' and policy['authorized_wave_ids']==['wave01']
    assert len(papers)==100 and policy['remaining_waves_authorized'] is False
    assert policy['full_vision_transport']=='Standard' and policy['vision_transport']=='Standard'
    assert read(OUT/'offline_gate_passed.json')['passed'] is True
    assert all(x['status']=='ready' for x in read(OUT/'source_preparation.json')['papers'])
    if (OUT/'STOP_NEW_REQUESTS').exists():raise BudgetStop('Completed or stopped wave; explicit review required')
    ds=ds_client();oa=OpenAI(api_key=key,base_url='https://api.openai.com/v1',http_client=httpx.Client(trust_env=False,timeout=httpx.Timeout(900,connect=45)),max_retries=0)
    start=time.monotonic();began=utc();progress={p['paper_id']:'queued' for p in papers};lock=threading.RLock()
    startfile=OUT/'wave_start.json'
    if not startfile.exists():save(startfile,dict(started_utc=began,manifest_sha256=sha256(OUT/'wave_manifest.json'),policy_sha256=sha256(OUT/'run_policy.json')))
    else:assert read(startfile)['manifest_sha256']==sha256(OUT/'wave_manifest.json')
    def record(pid,phase):
        with lock:
            progress[pid]=phase;save(OUT/'progress.json',dict(total=100,counts=dict(collections.Counter(progress.values())),papers=progress,elapsed_this_session_seconds=time.monotonic()-start,utc=utc(),**Budget().totals()))
    def text_work(p):
        folder=OUT/'papers'/p['paper_id']
        if (folder/'production_done.json').exists():record(p['paper_id'],'reused_complete');return False
        record(p['paper_id'],'text_running');text_pipeline.one(ds,p)
        assemble_one(p,final=False);record(p['paper_id'],'vision_queued');return True
    def vision_work(p):
        record(p['paper_id'],'vision_running');folder=OUT/'papers'/p['paper_id']
        if (folder/'inventory.json').exists():vision_standard.one(oa,p)
        else:save(folder/'vision_done.json',dict(status='partial',errors=['inventory_unavailable'],seconds=0))
        stat=assemble_one(p);record(p['paper_id'],stat['status']);return stat
    try:
        status('running',started_utc=began)
        vf=[]
        with concurrent.futures.ThreadPoolExecutor(max_workers=policy['openai_concurrency']) as visuals,concurrent.futures.ThreadPoolExecutor(max_workers=policy['deepseek_concurrency']) as texts:
            tf={texts.submit(text_work,p):p for p in papers}
            for future in concurrent.futures.as_completed(tf):
                p=tf[future]
                try:
                    if future.result():vf.append((visuals.submit(vision_work,p),p))
                except Exception as exc:
                    save(OUT/'papers'/p['paper_id']/'runner_error.json',dict(stage='text_or_assembly',error=type(exc).__name__+': '+str(exc)[:400]));record(p['paper_id'],'error')
            for future,p in vf:
                try:future.result()
                except Exception as exc:
                    save(OUT/'papers'/p['paper_id']/'runner_error.json',dict(stage='vision_or_assembly',error=type(exc).__name__+': '+str(exc)[:400]));record(p['paper_id'],'error')
        stats,summary=aggregate()
        save(OUT/'wave_end.json',dict(started_utc=read(startfile)['started_utc'],finished_utc=utc(),this_session_seconds=time.monotonic()-start,wall_seconds=(datetime.now(timezone.utc)-datetime.fromisoformat(read(startfile)['started_utc'])).total_seconds(),summary=summary))
        (OUT/'STOP_NEW_REQUESTS').write_text('Wave 1 finished. Remaining 1774 require user confirmation.\n',encoding='utf8')
        status('finished',summary=summary)
    finally:ds.close();oa.close()

def main():
    if not sys.stdin.isatty():raise RuntimeError('Interactive secure local key input required')
    ctypes.windll.kernel32.SetConsoleTitleW('CA 正式第1波100篇 | DS ¥60 / OpenAI $8')
    warnings.simplefilter('error',getpass.GetPassWarning);status('waiting_for_local_key')
    print('正式生产第1波100篇。Terra Standard 6并发；DeepSeek high 12并发。完成后自动停止。',flush=True)
    print('仅使用已有密钥，输入不回显、不保存、不写日志。空回车取消。',flush=True)
    key=getpass.getpass('请输入已有 OpenAI API 密钥并按回车：').strip()
    if not key:status('cancelled');return
    try:run(key)
    except Exception as exc:status('stopped',error_type=type(exc).__name__,detail=str(exc)[:400] if isinstance(exc,(ValueError,RuntimeError,AssertionError)) else '')
    finally:key=None
if __name__=='__main__':main()
