"""Build an independent dispatcher copy; never edit the live queue's files."""
from pathlib import Path
import hashlib,json


def main():
    d=Path(__file__).resolve().parent;src=d.parent/'corpus295/parallel_cloud_worker.py'
    blob=src.read_bytes();h=hashlib.sha256(blob).hexdigest()
    target=d/'baseline/parallel_cloud_worker.py'
    if target.exists() and target.read_bytes()!=blob:raise ValueError('existing baseline differs')
    target.write_bytes(blob)
    if hashlib.sha256(src.read_bytes()).hexdigest()!=h:raise ValueError('live source changed while taking snapshot')
    p=d/'BASELINE_SHA256.json';manifest=json.loads(p.read_text());manifest['parallel_cloud_worker.py']=h
    p.write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    s=blob.decode('utf-8')
    changes=[('default=1800','default=600'),("str(ops/'parallel_batch.py')","str(ops/'guarded_batch.py')"),
        ("OCR_ORCHESTRATION_DIR=str(ops))","OCR_ORCHESTRATION_DIR=str(ops),OCR_CHECKPOINT_ROOT=str(root/'checkpoints'))"),
        ("while not incomingfile.exists():\n                collect_acks();status('awaiting_input',batch=ident)",
         "while not incomingfile.exists():\n                collect_acks()\n                if (root/'stop_after_batch').exists() and not pending:\n                    status('boundary_paused',batch=ident);return\n                status('awaiting_input',batch=ident)")]
    for old,new in changes:
        if s.count(old)!=1:raise ValueError('dispatcher source changed at expected hook')
        s=s.replace(old,new)
    (d/'guarded_cloud_worker.py').write_text(s,encoding='utf-8')
    print('Independent guarded dispatcher prepared')


if __name__=='__main__':main()
