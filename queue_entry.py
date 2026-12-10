"""Register one or more complete local input bundles with the shared four-paper dispatcher."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import fitz
from four_slot_queue import LIMIT,exclusive,plan
from item_gate import load,save

def ensure_consumer(config,cfg):
    home=Path(cfg['inbox']).parent
    mark=home/'consumer.json'
    if mark.exists():
        rec=load(mark)
        if not rec.get('retiring'):
            try:os.kill(rec['pid'],0);return
            except ProcessLookupError:pass
    with (home/'queue.log').open('ab') as log:
        worker=subprocess.Popen(['/usr/bin/caffeinate','-i',cfg['python'],str(config.parent/'stream_queue.py'),str(config)],
            stdout=log,stderr=log,start_new_session=True)
    save(mark,dict(pid=worker.pid,epoch=time.time(),retiring=False))

def register(config,bundles):
    cfg=load(config);inbox=Path(cfg['inbox']);inbox.mkdir(parents=True,exist_ok=True)
    historical={}
    for path in map(Path,cfg['prior_registries']):
        if path.is_file():historical.update(load(path))
    candidates=[]
    for bundle in bundles:
        proto=load(bundle/'protocol.json')
        candidates.extend((p,proto,bundle.resolve()) for p in proto['papers'])
    candidates.sort(key=lambda e:(-int(e[0]['pages']),e[0]['paper_id']))
    admitted=[];skipped=[]
    for paper,proto,bundle in candidates:
        protocol=dict(proto,papers=[paper])
        pid=paper['paper_id'];key=paper['pdf_sha256'];dest=inbox/key
        with tempfile.TemporaryDirectory(dir=inbox.parent) as tmp:
            one=Path(tmp)/'candidate';one.mkdir()
            save(one/'protocol.json',protocol)
            (one/'inputs').symlink_to(bundle/'inputs',target_is_directory=True)
            if (bundle/'state').is_dir():(one/'state').symlink_to(bundle/'state',target_is_directory=True)
            try:
                entries,existing=plan([one],historical)
                skipped.extend(existing)
                if not entries:continue
                _,_,pdf,sidecars=entries[0]
                with fitz.open(pdf) as doc:pages=len(doc)
                if pages!=paper['pages']:raise ValueError('Page count differs from original: '+pid)
            except (OSError,ValueError) as exc:
                skipped.append(dict(paper_id=pid,pdf_sha256=key,state='input_not_ready',reason=str(exc)));continue
            staged=Path(tmp)/'bundle';inputs=staged/'inputs/pdfs';inputs.mkdir(parents=True)
            shutil.copyfile(pdf,inputs/pdf.name);shutil.copytree(sidecars,staged/'inputs/external_packages'/pid)
            save(staged/'protocol.json',protocol)
            with exclusive(inbox.parent/'admit.lock'):
                for f in inbox.glob('*/ready.json'):
                    if f.parent!=dest and load(f)['paper_id']==pid:raise ValueError('Label already belongs to another PDF: '+pid)
                if not dest.exists():
                    save(staged/'ready.json',dict(paper_id=pid,pages=pages,ready=time.time()));staged.rename(dest)
                elif load(dest/'protocol.json')['papers'][0]['paper_id']!=pid:
                    skipped.append(dict(paper_id=pid,pdf_sha256=key,state='already_registered_as_another_label'));continue
                ensure_consumer(config,cfg)
        if key not in admitted:admitted.append(key)
    return admitted,skipped

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=Path(__file__).resolve().parent/'queue_config.json')
    parser.add_argument('--submit-only',action='store_true');parser.add_argument('bundles',nargs='*',type=Path)
    args=parser.parse_args()
    if not args.bundles:return dict(capacity=LIMIT,work_unit='one paper',priority='verified PDF pages descending',retry='queued fields only')
    cfg=load(args.config);keys,skipped=register(args.config,args.bundles)
    if args.submit_only:return dict(capacity=LIMIT,submitted=keys,skipped=skipped)
    receipts=Path(cfg['store'])/'dispatch'
    while any(not (receipts/(k+'.json')).exists() for k in keys):
        with exclusive(Path(cfg['inbox']).parent/'admit.lock'):ensure_consumer(args.config,cfg)
        time.sleep(1)
    return dict(capacity=LIMIT,papers=[load(receipts/(k+'.json')) for k in keys],skipped=skipped)
if __name__=='__main__':
    result=main();print(json.dumps(result))
    failed=any(r.get('state')=='dispatch_failed' or r.get('returncode',0) for r in result.get('papers',[]))
    if failed or any(r.get('state')=='input_not_ready' for r in result.get('skipped',[])):raise SystemExit(1)
