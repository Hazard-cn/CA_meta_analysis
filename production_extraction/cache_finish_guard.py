"""Stop paid dispatch once all uncached slots are already submitted.

This process has no API client or credential. It permits an in-flight final read
to settle, then leaves verified prior figure receipts for offline assembly.
"""
import time
from common import OUT,read,save,Budget,utc
from vision_cache import reuse

def ready():
    pending=[];uncached=0;dispatched={}
    ledger={r['key']:r for r in Budget().records()}
    for file in (OUT/'standard_requests').glob('*/*/request.json'):
        req=read(file)
        if req['phase']!='read':continue
        if not any(req['custom_id'] in k and r['state'] in ('reserved','settled') for k,r in ledger.items()):continue
        dispatched.setdefault(req['job_id'],set()).update(x['item_id'] for x in req['items'])
    for paper in read(OUT/'wave_manifest.json')['papers']:
        folder=OUT/'papers'/paper['paper_id']
        if not (folder/'figure_jobs.json').exists():return None
        inv=read(folder/'inventory.json');frozen={j['job_id']:j for j in read(folder/'frozen_figure_slots.json')}
        for job in read(folder/'figure_jobs.json'):
            cached=reuse(job,inv)
            if cached and 'rejected' not in cached:
                pending.append(dict(paper_id=paper['paper_id'],job_id=job['job_id'],source=cached['source'],receipt_sha256=cached['source_sha256']));continue
            uncached+=1
            slots=frozen.get(job['job_id'],{}).get('items',[])
            if not slots or not {x['item_id'] for x in slots}<=dispatched.get(job['job_id'],set()):return None
    return dict(utc=utc(),uncached_figures_all_slots_submitted=uncached,cached_figures_for_offline_finish=pending) if uncached and pending else None

def main():
    while not (OUT/'wave_end.json').exists() and not (OUT/'STOP_NEW_REQUESTS').exists():
        result=ready()
        if result:
            save(OUT/'offline_cache_finish_pending.json',result)
            (OUT/'STOP_NEW_REQUESTS').write_text('All uncached figure slots dispatched. Final in-flight receipt may settle; verified cached figures finish offline.\n',encoding='utf-8')
            print('Stopped further paid dispatch; finishing verified cache offline.',flush=True);return
        time.sleep(1)

if __name__=='__main__':main()
