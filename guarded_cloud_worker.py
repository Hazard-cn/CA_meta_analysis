"""MCP batch dispatcher with two table shards and bounded asynchronous archives.

At most two completed batches await local verification. No transient result is
deleted before an exact archive acknowledgement. Frozen OCR files are unchanged.
"""
from pathlib import Path
import argparse,json,hashlib,time,zipfile,subprocess,shutil,os,sys,traceback
from datetime import datetime,timezone


def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(4*1024**2),b''):h.update(b)
    return h.hexdigest()
def read(p):return json.loads(Path(p).read_text())
def save(p,d):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);t=p.with_suffix(p.suffix+'.tmp');t.write_text(json.dumps(d,ensure_ascii=False,indent=2));t.replace(p)


def validate_ack(ack,batch,ready=None):
    if ack.get('batch')!=batch['id'] or ack.get('source_sha256')!=batch['source_sha256'] or not ack.get('local_archive_verified') or ack.get('status')!='complete':
        raise ValueError('invalid archive acknowledgement')
    if ready is not None and ack.get('archive_sha256')!=ready['archive_sha256']:raise ValueError('archive acknowledgement hash mismatch')


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--root',type=Path,required=True);ap.add_argument('--python',required=True)
    ap.add_argument('--orchestration',type=Path,required=True);ap.add_argument('--max-seconds',type=int,default=39600)
    ap.add_argument('--ack-timeout',type=int,default=600);ap.add_argument('--max-pending-archives',type=int,default=2);ap.add_argument('--table-workers',type=int,choices=[2,3],default=2);a=ap.parse_args()
    assert a.max_pending_archives in (1,2)
    os.environ['OCR_TABLE_WORKERS']=str(a.table_workers)
    root=a.root.resolve();bundle=root/'code';sys.path.insert(0,str(bundle))
    from mcp_cloud_worker import extract_safe,verify_files
    plan=read(bundle/'mcp_plan.json');verify_files(bundle,read(bundle/'SHA256SUMS.json'))
    ops=a.orchestration.resolve();op_hashes=read(ops/'orchestration_hashes.json');verify_files(ops,op_hashes)
    assert plan['pending']==2463 and plan['reused']==295
    sources=[s for b in plan['batches'] for s in b['source_sha256']]
    assert len(set(sources))==len(sources)==2463 and not set(sources).intersection(read(bundle/'reuse_index.json'))
    for name in ['inbox','outbox','acks','work']:(root/name).mkdir(exist_ok=True)
    assert 'L4' in subprocess.check_output(['nvidia-smi','--query-gpu=name','--format=csv,noheader'],text=True)
    subprocess.run([a.python,'-c','from pathlib import Path; from run_vl_tables import prepare_models; prepare_models(Path("/content/ocr_v190_models"))'],cwd=bundle,check=True)
    completed=set();archived_hashes={};pending={};start=time.monotonic();active=None;state=root/'status.json'
    byid={b['id']:b for b in plan['batches']}
    def status(kind,**extra):
        save(state,{'status':kind,'completed':[b['id'] for b in plan['batches'] if b['id'] in completed],
            'archive_sha256_by_batch':archived_hashes,
            'computed_pending_archive':list(pending),'mode':'parallel_table_shards_async_archive','utc':datetime.now(timezone.utc).isoformat(),**extra})
    def cleanup(ident,ready):
        validate_ack(read(root/'acks'/(ident+'.json')),byid[ident],ready)
        work=root/'work'/ident
        if work.resolve().parent!=(root/'work').resolve() or work.name!=ident:raise ValueError('unsafe cleanup target')
        if work.exists():shutil.rmtree(work)
        for p in [root/'inbox'/(ident+'.zip'),root/'inbox'/(ident+'.ready.json'),root/'outbox'/(ident+'.zip'),root/'outbox'/(ident+'.ready.json')]:p.unlink(missing_ok=True)
        completed.add(ident)
        archived_hashes[ident]=ready['archive_sha256']
    def collect_acks():
        for ident,ready in list(pending.items()):
            if (root/'acks'/(ident+'.json')).exists():cleanup(ident,ready);del pending[ident]
    def drain(limit):
        waiting=time.monotonic()
        while len(pending)>limit:
            collect_acks()
            if len(pending)<=limit:break
            ident=next(iter(pending));r=pending[ident]
            status('awaiting_verified_archive',batch=ident,output={k:r[k] for k in ['status','archive_sha256','archive_bytes']})
            if time.monotonic()-waiting>a.ack_timeout:raise TimeoutError('local archive verification unavailable; outputs retained')
            time.sleep(3)
    bounded=False;paused=False
    try:
        for b in plan['batches']:
            ident=b['id'];collect_acks();ack=root/'acks'/(ident+'.json')
            if ack.exists():
                receipt=read(ack);validate_ack(receipt,b);completed.add(ident);archived_hashes[ident]=receipt['archive_sha256'];continue
            if (root/'stop_after_batch').exists():paused=True;break
            if time.monotonic()-start>a.max_seconds:bounded=True;break
            drain(a.max_pending_archives-1)
            readyfile=root/'outbox'/(ident+'.ready.json')
            if readyfile.exists():
                ready=read(readyfile)
                if ready['source_sha256']!=b['source_sha256'] or ready['status']!='complete' or sha(root/'outbox'/(ident+'.zip'))!=ready['archive_sha256']:
                    raise ValueError('existing cloud output requires review; do not overwrite')
                pending[ident]=ready;continue
            inbox=root/'inbox'/(ident+'.zip');incomingfile=root/'inbox'/(ident+'.ready.json');waiting=time.monotonic()
            while not incomingfile.exists():
                collect_acks()
                if (root/'stop_after_batch').exists() and not pending:
                    status('boundary_paused',batch=ident);return
                status('awaiting_input',batch=ident)
                if time.monotonic()-waiting>a.ack_timeout:raise TimeoutError('input transport unavailable')
                time.sleep(3)
            incoming=read(incomingfile)
            if sha(inbox)!=incoming['sha256']:raise ValueError('input ZIP hash mismatch')
            work=root/'work'/ident
            if work.exists():raise ValueError('unarchived work already exists; preserve for recovery')
            inp=work/'input';extract_safe(inbox,inp);manifest=read(inp/'sample_manifest.json')
            if [r['sha256'] for r in manifest['selected']]!=b['source_sha256']:raise ValueError('batch source identity mismatch')
            verify_files(inp,read(inp/'SHA256SUMS.json'))
            verify_files(ops,op_hashes)
            for n in plan['runtime_files']:shutil.copyfile(bundle/n,inp/n)
            save(inp/'SHA256SUMS.json',{p.relative_to(inp).as_posix():sha(p) for p in inp.rglob('*') if p.is_file() and p.name!='SHA256SUMS.json'})
            env=os.environ.copy();env.update(OCR_WORKDIR=str(work),OCR_MODEL_ROOT='/content/ocr_v190_models',OCR_EXECUTION_TARGET='Colab L4 via MCP, capacity-tested table workers',
                OCR_PAPERS='all',OCR_MAX_PIXELS='786432',OCR_MAX_TOKENS='4096',PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK='True',FLAGS_allocator_strategy='auto_growth',PYTHONUNBUFFERED='1',OCR_ORCHESTRATION_DIR=str(ops),OCR_CHECKPOINT_ROOT=str(root/'checkpoints'))
            log=work/'console.log';running=time.monotonic()
            with log.open('w') as f:
                active=subprocess.Popen([a.python,'-u',str(ops/'guarded_batch.py')],env=env,stdout=f,stderr=subprocess.STDOUT)
                while active.poll() is None:
                    collect_acks();status('running',batch=ident,papers=len(manifest['selected']),pid=active.pid,elapsed_seconds=time.monotonic()-running)
                    time.sleep(5)
            summary=read(work/'results/summary.json')
            success=active.returncode==0 and summary.get('status')=='complete' and summary.get('papers_processed')==len(manifest['selected'])
            active=None
            artifacts={p.relative_to(work).as_posix():sha(p) for p in (work/'results').rglob('*') if p.is_file() and p.suffix!='.tmp'}
            artifacts['console.log']=sha(log)
            receipt={'batch':ident,'source_sha256':b['source_sha256'],'status':'complete' if success else 'failed','artifact_hashes':artifacts,
                'runtime_hashes':{n:sha(bundle/n) for n in plan['runtime_files']},'orchestration_hashes':op_hashes,
                'execution_mode':'parallel_table_shards_async_archive','requested_table_workers':a.table_workers,
                'cuda_loading_environment':{k:os.environ.get(k) for k in ['CUDA_MODULE_LOADING','CUDA_MODULE_DATA_LOADING']},'seconds':time.monotonic()-running,'source_accuracy_verified':False,'analysis_ready':False}
            archive=root/'outbox'/(ident+'.zip');temporary=archive.with_suffix('.partial')
            with zipfile.ZipFile(temporary,'w',zipfile.ZIP_DEFLATED,compresslevel=2,allowZip64=True) as z:
                for n in artifacts:z.write(work/n,n)
                z.writestr('batch_receipt.json',json.dumps(receipt,ensure_ascii=False,indent=2))
            temporary.replace(archive);ready={**receipt,'archive_sha256':sha(archive),'archive_bytes':archive.stat().st_size};save(readyfile,ready)
            if not success:
                status('failed_batch_ready',batch=ident,artifacts_retained=True)
                raise RuntimeError('failed batch archive is ready; retain all outputs for review')
            pending[ident]=ready;status('batch_computed',batch=ident)
        drain(0)
        status('boundary_paused' if paused else ('session_time_bound' if bounded else 'complete'),papers_completed=sum(len(byid[i]['source_sha256']) for i in completed),source_accuracy_verified=False,analysis_ready=False)
    finally:
        if active is not None and active.poll() is None:
            active.terminate()
            try:active.wait(timeout=10)
            except subprocess.TimeoutExpired:active.kill();active.wait()


if __name__=='__main__':
    try:main()
    except Exception as e:
        if '--root' in sys.argv:
            p=Path(sys.argv[sys.argv.index('--root')+1])/'status.json';old=read(p) if p.exists() else {}
            save(p,{**old,'status':'worker_failed','exception_type':type(e).__name__,'detail':str(e),'artifacts_retained':True})
        traceback.print_exc();raise
