"""One source-geometry rebind for incomplete crops, within the original ledger."""
import getpass,warnings,ctypes,shutil,httpx
from openai import OpenAI
from common import *
from vision_batch import groups_for,freeze_slots
from vision_standard import request
from figure_binding import mismatch_reported
from assemble import assemble_one,aggregate

def prepare():
    work=[]
    for p in read(OUT/'wave_manifest.json')['papers']:
        folder=OUT/'papers'/p['paper_id'];b=read(folder/'source_bundle.json');inv=read(folder/'inventory.json')
        before={j['job_id']:j for j in read(folder/'frozen_figure_slots.json')}
        for j in groups_for(p['paper_id'],b,inv):
            old=before.get(j['job_id'])
            if old and old['crop_sha256']!=j['crop_sha256'] and mismatch_reported({'unresolved':old['planning_unresolved']}):
                work.append(dict(paper_id=p['paper_id'],production_id=p['production_id'],job=j,old_regions=old['region_ids'],reason='missing_panel_plus_verified_native_caption_component',maximum_rebinds=1))
    save(OUT/'figure_context_repair_plan.json',work);return work

def main():
    work=prepare()
    if not work:return
    assert sys.stdin.isatty()
    ctypes.windll.kernel32.SetConsoleTitleW('CA 图注与子图自动重绑 | 累计 ¥5 / OpenAI $0.50')
    warnings.simplefilter('error',getpass.GetPassWarning)
    print('仅补跑原文几何验证后发现裁图不完整的图。此前所有费用仍计入同一本账本。密钥不保存。',flush=True)
    key=getpass.getpass('请输入已有 OpenAI API 密钥并按回车：').strip()
    if not key:return
    client=None
    try:
        assert read(OUT/'run_status.json')['phase']=='finished'
        assert not read(ROOT/'config/production_extraction.json')['authorized_wave_ids']
        (OUT/'STOP_NEW_REQUESTS').unlink(missing_ok=True)
        client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',http_client=httpx.Client(trust_env=False,timeout=httpx.Timeout(900,connect=45)),max_retries=0)
        start=time.monotonic();save(OUT/'run_status.json',dict(phase='context_rebind_running',pid=os.getpid(),utc=utc(),**Budget().totals()))
        for entry in work:
            j=entry['job'];pid=entry['paper_id'];folder=OUT/'papers'/pid;paper=next(p for p in read(OUT/'wave_manifest.json')['papers'] if p['paper_id']==pid)
            history=folder/'context_rebind_previous';history.mkdir(exist_ok=True)
            for name in ('figure_jobs','planning_results','frozen_figure_slots','reading_results','vision_errors','vision_done'):
                f=folder/(name+'.json')
                if f.exists() and not (history/f.name).exists():shutil.copy2(f,history/f.name)
            plan=request(client,j,'plan',index=1)
            if plan['status']!='complete' or mismatch_reported(plan.get('data',{})):raise ValueError('One allowed native-caption rebind failed; manual review required')
            items=freeze_slots(j,plan['data']);results=[]
            for offset in range(0,len(items),16):
                result=request(client,j,'read',items[offset:offset+16],100+offset//16);results.append(result)
                save(folder/'context_rebind_receipts.json',dict(plan=plan,results=results))
            frozen=[x for x in read(folder/'frozen_figure_slots.json') if x['job_id']!=j['job_id']]
            frozen.append({**j,'items':items,'planning_unresolved':plan['data']['unresolved'],'excluded_series':plan['data']['excluded_series'],'slot_origin':'automatic_Terra_original_image_after_native_caption_rebind','planning_transport':'Standard'})
            jobs=[x for x in read(folder/'figure_jobs.json') if x['job_id']!=j['job_id']]+[j]
            active=[x for x in read(folder/'reading_results.json') if x['job_id']!=j['job_id']]+results
            plans=read(folder/'planning_results.json')+[plan]
            errors=[x for x in read(folder/'vision_errors.json') if x.get('job_id')!=j['job_id']]
            if plan['data']['unresolved']:errors.append(dict(job_id=j['job_id'],stage='planning_coverage',error=plan['data']['unresolved']))
            for r in results:
                if r['status']!='complete' or r['data']['unresolved']:errors.append(dict(job_id=j['job_id'],stage='reading_coverage',error=r.get('error') or r['data']['unresolved']))
            for name,value in [('figure_jobs',jobs),('planning_results',plans),('frozen_figure_slots',frozen),('reading_results',active),('vision_errors',errors)]:save(folder/(name+'.json'),value)
            old=read(folder/'vision_done.json');done={**old,'status':'partial' if errors else 'complete','slots':sum(len(x['items']) for x in frozen),'read_points':sum(x['status']=='read' for r in active if r['status']=='complete' for x in r['data']['items']),'errors':errors,'seconds':old['seconds']+time.monotonic()-start,'utc':utc(),'native_caption_rebinds':1};save(folder/'vision_done.json',done);assemble_one(paper)
        stats,summary=aggregate();save(OUT/'context_rebind_summary.json',dict(seconds=time.monotonic()-start,summary=summary,utc=utc()))
        (OUT/'STOP_NEW_REQUESTS').write_text('Repair finished; all production waves frozen.\n',encoding='utf8')
        save(OUT/'run_status.json',dict(phase='finished',pid=os.getpid(),utc=utc(),summary=summary,**Budget().totals()))
        # Keep the console available for local inspection until the orchestrator
        # verifies delivery. No commands or further requests are accepted here.
        while not (OUT/'RELEASE_SECURE_SESSION').exists():time.sleep(2)
    except Exception as e:save(OUT/'context_rebind_error.json',dict(error_type=type(e).__name__,detail=str(e)[:300] if isinstance(e,(ValueError,BudgetStop,AssertionError)) else '',utc=utc()))
    finally:
        key=None
        if client:client.close()
if __name__=='__main__':
    if '--prepare-only' in sys.argv:print(packed([dict(production_id=x['production_id'],job_id=x['job']['job_id'],old_regions=x['old_regions'],new_regions=x['job']['region_ids']) for x in prepare()]))
    else:main()
