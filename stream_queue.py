"""Consume individually verified papers from a shared inbox, longest ready PDF first."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from pathlib import Path
import json
import sys
import time
from four_slot_queue import LIMIT, exclusive, plan, run_job
from item_gate import load,save

def consume(cfg):
    inbox=Path(cfg['inbox']);store=Path(cfg['store'])
    store.mkdir(parents=True,exist_ok=True)
    receipts=store/'dispatch';receipts.mkdir(exist_ok=True)
    with exclusive(Path(cfg['dispatch_lock'])), ThreadPoolExecutor(max_workers=LIMIT) as pool:
        reviewed={}
        for name in cfg['prior_registries']:
            if Path(name).exists():reviewed.update(load(Path(name)))
        active={};idle_since=time.time();checked={};aliases={}
        while True:
            for f,k in list(active.items()):
                if f.done():
                    try:result=f.result()
                    except Exception as exc:result=dict(state='dispatch_failed',reason=str(exc))
                    save(receipts/(k+'.json'),result)
                    del active[f]
            for receipt in inbox.glob('*/ready.json'):
                k=receipt.parent.name
                if k in checked:continue
                job=load(receipt);pid=job['paper_id']
                if aliases.setdefault(pid,k)!=k:raise ValueError('Conflicting paper label '+pid)
                checked[k]=(int(job['pages']),pid,receipt.parent)
            available=sorted([(-pages,pid,k,folder) for k,(pages,pid,folder) in checked.items()
                if k not in active.values() and not (receipts/(k+'.json')).exists()])
            for _,pid,k,folder in available[:LIMIT-len(active)]:
                entries,skips=plan([folder],reviewed)
                if not entries:
                    save(receipts/(k+'.json'),dict(state='skipped',reason=skips));continue
                entry,=entries
                active[pool.submit(run_job,entry,Path(cfg['template']),store,cfg['python'])]=k
                with (store/'starts.jsonl').open('a') as out:
                    out.write(json.dumps(dict(paper=pid,start=time.time(),pages=checked[k][0],active=len(active)))+'\n')
            if active or available:idle_since=time.time()
            if not active and time.time()-idle_since>=cfg.get('idle_seconds',90):
                with exclusive(inbox.parent/'admit.lock'):
                    if any(p.parent.name not in checked for p in inbox.glob('*/ready.json')):continue
                    mark=inbox.parent/'consumer.json'
                    if mark.exists():save(mark,dict(load(mark),retiring=True))
                    return
            if active:wait(active,timeout=.3,return_when=FIRST_COMPLETED)
            else:time.sleep(.3)

if __name__=='__main__':consume(load(Path(sys.argv[1])))
