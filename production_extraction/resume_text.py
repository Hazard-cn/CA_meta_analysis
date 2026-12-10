"""Resume only authorized paper text from valid cached inventory instances."""
import shutil,concurrent.futures,jsonschema
from common import *
import text_pipeline
from assemble import assemble_one,aggregate
def main():
    policy=read(OUT/'run_policy.json');papers=read(OUT/'wave_manifest.json')['papers']
    assert len(papers)==3 and {p['paper_id'] for p in papers}==set(policy['allowed_paper_ids'])
    assert not read(ROOT/'config/production_extraction.json')['authorized_wave_ids']
    old=read(OUT/'run_status.json');assert old['phase'] in ('finished','text_recovery_finished')
    history=OUT/'attempt_history'/utc().replace(':','-');history.mkdir(parents=True,exist_ok=True)
    for name in ('run_status.json','wave_end.json','progress.json','STOP_NEW_REQUESTS'):
        f=OUT/name
        if f.exists():shutil.copy2(f,history/name)
    for p in papers:
        pid=p['paper_id'];folder=OUT/'papers'/pid
        if not (folder/'inventory_raw.json').exists():
            candidates=[]
            for f in (OUT/'requests'/pid).glob('inventory*/response.json'):
                r=read(f)
                if r['status']!='complete':continue
                d=json.loads(r['content'])
                try:jsonschema.validate(d,text_pipeline.INV);text_pipeline.inv_check(d,read(folder/'source_bundle.json'))
                except (ValueError,jsonschema.ValidationError):continue
                candidates.append((f.stat().st_mtime,f,d))
            if not candidates:raise RuntimeError('No validated inventory cache; refusing broad paid replay')
            _,f,d=max(candidates,key=lambda x:x[0]);save(folder/'inventory_raw.json',d);save(folder/'inventory_cache_recovery.json',dict(source_response=str(f),source_sha256=sha256(f),utc=utc(),no_new_inventory_API=True))
        for name in ('text_done.json','vision_done.json','production_done.json'):
            f=folder/name
            if f.exists():
                destination=history/pid/name;destination.parent.mkdir(exist_ok=True);shutil.copy2(f,destination);f.unlink()
    (OUT/'STOP_NEW_REQUESTS').unlink(missing_ok=True)
    save(OUT/'run_status.json',dict(phase='text_recovery_running',pid=os.getpid(),utc=utc(),**Budget().totals()))
    start=time.monotonic();client=ds_client()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures={pool.submit(text_pipeline.one,client,p):p for p in papers}
            for future in concurrent.futures.as_completed(futures):
                p=futures[future];result=future.result();assemble_one(p,False)
                save(OUT/'text_recovery_progress.json',dict(completed_paper=p['production_id'],result=result,utc=utc(),**Budget().totals()))
        aggregate()
    finally:client.close();save(OUT/'run_status.json',dict(phase='text_recovery_finished',utc=utc(),seconds=time.monotonic()-start,**Budget().totals()))
if __name__=='__main__':main()
