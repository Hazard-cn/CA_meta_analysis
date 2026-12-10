"""Secure local-key continuation; cached text is never dispatched again."""
import getpass,warnings,ctypes,httpx,concurrent.futures
from openai import OpenAI
from common import *
import vision_standard
from assemble import assemble_one,aggregate
def main():
    assert sys.stdin.isatty()
    ctypes.windll.kernel32.SetConsoleTitleW('CA 三篇修复图值续跑 | 累计 ¥5 / OpenAI $0.50')
    warnings.simplefilter('error',getpass.GetPassWarning)
    print('仅继续已批准三篇的图值通道；复用已完成文本，累计费用仍在原5元上限内。密钥仅在本进程内存，不保存。',flush=True)
    key=getpass.getpass('请输入已有 OpenAI API 密钥并按回车：').strip()
    if not key:return
    client=None
    try:
        while read(OUT/'run_status.json')['phase']=='text_recovery_running':time.sleep(2)
        assert read(OUT/'run_status.json')['phase']=='text_recovery_finished'
        assert not read(ROOT/'config/production_extraction.json')['authorized_wave_ids']
        policy=read(OUT/'run_policy.json');papers=read(OUT/'wave_manifest.json')['papers'];assert len(papers)==3 and {p['paper_id'] for p in papers}==set(policy['allowed_paper_ids'])
        client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',http_client=httpx.Client(trust_env=False,timeout=httpx.Timeout(900,connect=45)),max_retries=0)
        start=time.monotonic();save(OUT/'run_status.json',dict(phase='vision_recovery_running',pid=os.getpid(),utc=utc(),**Budget().totals()))
        def one(p):
            result=vision_standard.one(client,p);assemble_one(p);save(OUT/'vision_recovery_progress.json',dict(production_id=p['production_id'],result=result,utc=utc(),**Budget().totals()))
        with concurrent.futures.ThreadPoolExecutor(max_workers=policy['openai_concurrency']) as pool:list(pool.map(one,papers))
        stats,summary=aggregate();save(OUT/'repair_end.json',dict(finished_utc=utc(),vision_session_seconds=time.monotonic()-start,summary=summary))
        (OUT/'STOP_NEW_REQUESTS').write_text('Authorized three-paper repair stopped. All production waves remain frozen.\n',encoding='utf8')
        save(OUT/'run_status.json',dict(phase='finished',utc=utc(),summary=summary,**Budget().totals()))
    except Exception as e:save(OUT/'vision_resume_error.json',dict(error_type=type(e).__name__,message=str(e)[:300] if isinstance(e,(AssertionError,ValueError)) else '',utc=utc()))
    finally:
        key=None
        if client:client.close()
if __name__=='__main__':main()
