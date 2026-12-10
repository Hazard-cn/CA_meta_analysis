"""Bounded L4 batches with content-hash reuse and persistent region checkpoints.

Run inside Colab AFTER auth.authenticate_user() and drive.mount().
Download credentials are provided by Colab ADC, never serialized by this script.
"""
from pathlib import Path
import argparse, hashlib, json, os, shutil, subprocess, sys, time
from datetime import datetime, timezone

RUNTIME = ['geometry.py','audit.py','structure.py','tiling.py','validation.py','panels.py',
           'region_processing.py','crop_evidence.py','run_vl_tables.py','l4_support.py',
           'benchmark_support.py','scan_local.py','run_local.py','gpu_runtime.py',
           'output_checks.py','numeric_tokens.py','region_review.py','table_shape_guard.py',
           'native_recovery.py','number_comparison.py','multiline_values.py','layout_coverage.py','scope_validation.py','panel_header_recovery.py','panel_tail_recovery.py','header_partitions.py','semantic_roles.py']


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(8*1024**2),b''):h.update(b)
    return h.hexdigest()


def save(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');tmp.replace(path)


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def select_pending(records, prior):
    seen=set();todo=[];reused=[]
    for row in records:
        sha=row['sha256']
        if sha in seen:raise ValueError('duplicate source hash in manifest')
        seen.add(sha)
        if sha in prior:reused.append({'sha256':sha,'prior':prior[sha]})
        else:todo.append(row)
    return todo,reused


def bounded_batches(rows,max_papers=4,max_pages=60):
    batch=[];pages=0
    for r in rows:
        n=r['pages']
        if batch and (len(batch)>=max_papers or pages+n>max_pages):
            yield batch;batch=[];pages=0
        batch.append(r);pages+=n
    if batch:yield batch


def checkpoint(work,dest):
    """Copy changed artifacts atomically; source files are never removed."""
    work=Path(work);dest=Path(dest)
    if not work.exists():return
    for src in work.rglob('*'):
        if not src.is_file() or src.suffix=='.tmp':continue
        rel=src.relative_to(work)
        if src.name in {'console.log','resources.jsonl'}:continue
        target=dest/rel
        if target.exists() and target.stat().st_size==src.stat().st_size and digest(target)==digest(src):continue
        target.parent.mkdir(parents=True,exist_ok=True)
        tmp=target.with_suffix(target.suffix+'.partial');shutil.copyfile(src,tmp)
        # A live worker may update a JSON between the read and copy. Only publish stable copies.
        if digest(tmp)!=digest(src):continue
        tmp.replace(target)


def verify_bundle(bundle):
    sums=read(bundle/'SHA256SUMS.json')
    for n,h in sums.items():
        path=(bundle/n).resolve()
        if not path.is_relative_to(bundle.resolve()) or digest(path)!=h:raise ValueError('bundle hash mismatch: '+n)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--bundle',type=Path,default=Path(__file__).parent)
    ap.add_argument('--output',type=Path,required=True)
    ap.add_argument('--python',type=Path,default=Path('/content/ocr_v190_env/bin/python'))
    ap.add_argument('--local',type=Path,default=Path('/content/ocr_v190_work'))
    ap.add_argument('--model-root',type=Path,default=Path('/content/ocr_v190_models'))
    ap.add_argument('--execute',action='store_true')
    ap.add_argument('--prior-archive',type=Path)
    ap.add_argument('--batch-papers',type=int,default=4)
    ap.add_argument('--batch-pages',type=int,default=60)
    ap.add_argument('--max-batches',type=int,default=1)
    ap.add_argument('--batch-timeout',type=int,default=7200)
    a=ap.parse_args();assert 1<=a.batch_papers<=20 and a.max_batches>0
    verify_bundle(a.bundle)
    manifest=read(a.bundle/'full_manifest.json');prior=read(a.bundle/'reuse_index.json')
    todo,reused=select_pending(manifest['papers'],prior)
    batches=list(bounded_batches(todo,a.batch_papers,a.batch_pages))
    plan={'version':'1.9.0-dev','manifest_sha256':digest(a.bundle/'full_manifest.json'),
          'papers':len(manifest['papers']),'reused':len(reused),'pending':len(todo),'batches':len(batches),
          'max_batches_this_invocation':a.max_batches,'execute':a.execute,
          'source_accuracy_verified':False,'analysis_ready':False}
    print(json.dumps(plan),flush=True)
    if not a.execute:return
    if reused:
        archive=read(a.bundle/'prior_archive.json')
        if not a.prior_archive or not a.prior_archive.is_file() or digest(a.prior_archive)!=archive['sha256']:
            raise ValueError('Supply the verified prior95 results archive before reusing completed papers')
    gpu=subprocess.check_output(['nvidia-smi','--query-gpu=name','--format=csv,noheader'],text=True).strip()
    if 'L4' not in gpu:raise RuntimeError('This profile requires an L4 runtime; observed '+gpu)
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    credentials,_=google.auth.default();session=AuthorizedSession(credentials)
    a.output.mkdir(parents=True,exist_ok=True);a.local.mkdir(parents=True,exist_ok=True)
    save(a.output/'plan.json',plan);save(a.output/'reused.json',reused)
    # Models and source PDFs are downloaded into the disposable Colab runtime.
    subprocess.run([str(a.python),'-c','from pathlib import Path; from run_vl_tables import prepare_models; prepare_models(Path('+repr(str(a.model_root))+'))'],cwd=a.bundle,check=True)
    count=0
    for batch in batches:
        ident=hashlib.sha256(json.dumps({'sources':[r['sha256'] for r in batch],
            'runtime':{n:digest(a.bundle/n) for n in RUNTIME}},sort_keys=True).encode()).hexdigest()[:20]
        durable=a.output/'batches'/ident;work=a.local/ident
        if (durable/'complete.json').exists():
            receipt=read(durable/'complete.json')
            if receipt['source_sha256']==[r['sha256'] for r in batch] and all((durable/n).exists() and digest(durable/n)==h for n,h in receipt['artifact_hashes'].items()):
                print('REUSE_BATCH',ident,flush=True);continue
            raise ValueError('Completed batch archive failed integrity check: '+ident)
        if count>=a.max_batches:break
        count+=1
        if shutil.disk_usage(a.local).free<8*1024**3:raise RuntimeError('Need at least 8 GiB local free space')
        inp=work/'input';inp.mkdir(parents=True,exist_ok=True);(inp/'pdfs').mkdir(exist_ok=True)
        # Region results are mirrored while running; restore them before a resumed worker.
        if (durable/'results').exists() and not (work/'results').exists():
            shutil.copytree(durable/'results',work/'results')
        selected=[]
        for row in batch:
            code='S'+row['sha256'][:16];target=inp/'pdfs'/(code+'.pdf')
            if not target.exists() or digest(target)!=row['sha256']:
                temporary=target.with_suffix('.partial')
                with session.get('https://www.googleapis.com/drive/v3/files/'+row['drive_id'],params={'alt':'media'},stream=True,timeout=180) as response:
                    response.raise_for_status()
                    with temporary.open('wb') as f:
                        for chunk in response.iter_content(1024**2):f.write(chunk)
                if digest(temporary)!=row['sha256']:raise ValueError('PDF hash mismatch '+code)
                temporary.replace(target)
            selected.append({**row,'code':code,'pdf':'pdfs/'+code+'.pdf'})
        for n in RUNTIME:shutil.copyfile(a.bundle/n,inp/n)
        save(inp/'sample_manifest.json',{'selected':selected,'max_papers':20,'allow_full_corpus':True,'excluded_sha256':[]})
        save(inp/'SHA256SUMS.json',{p.relative_to(inp).as_posix():digest(p) for p in inp.rglob('*') if p.is_file() and p.name!='SHA256SUMS.json'})
        env=os.environ.copy();env.update(OCR_WORKDIR=str(work),OCR_MODEL_ROOT=str(a.model_root),OCR_EXECUTION_TARGET='Colab L4',
             OCR_PAPERS='all',OCR_MAX_PIXELS='786432',OCR_MAX_TOKENS='4096',PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK='True',FLAGS_allocator_strategy='auto_growth',PYTHONUNBUFFERED='1')
        start=time.monotonic();status='running';durable.mkdir(parents=True,exist_ok=True)
        with (work/'console.log').open('a',encoding='utf-8') as log:
            worker=subprocess.Popen([str(a.python),'-u',str(inp/'run_local.py')],env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                while worker.poll() is None:
                    checkpoint(work/'results',durable/'results')
                    save(durable/'heartbeat.json',{'elapsed_seconds':time.monotonic()-start,'time_utc':datetime.now(timezone.utc).isoformat(),'status':'running'})
                    print('BATCH',ident,'seconds',round(time.monotonic()-start),flush=True)
                    if time.monotonic()-start>a.batch_timeout:raise TimeoutError('Batch exceeded bound; checkpoint preserved')
                    time.sleep(30)
                status='complete' if worker.returncode==0 else 'failed'
            finally:
                if worker.poll() is None:
                    import psutil
                    status='interrupted_or_timeout'
                    parent=psutil.Process(worker.pid);owned=parent.children(recursive=True)+[parent]
                    for process in reversed(owned):
                        try:process.terminate()
                        except psutil.NoSuchProcess:pass
                    _,alive=psutil.wait_procs(owned,timeout=10)
                    for process in alive:
                        try:process.kill()
                        except psutil.NoSuchProcess:pass
                    worker.wait(timeout=10)
                checkpoint(work/'results',durable/'results')
                shutil.copyfile(work/'console.log',durable/'console.log')
                save(durable/'session.json',{'status':status,'seconds':time.monotonic()-start,'exit_code':worker.returncode,'gpu':gpu})
        if status!='complete':raise RuntimeError('Batch failed; successful regions preserved: '+ident)
        summary=read(work/'results/summary.json')
        if summary['status']!='complete' or summary['papers_processed']!=len(batch):raise ValueError('Incomplete worker summary')
        hashes={p.relative_to(durable).as_posix():digest(p) for p in (durable/'results').rglob('*') if p.is_file()}
        save(durable/'complete.json',{'source_sha256':[r['sha256'] for r in batch],'artifact_hashes':hashes,'source_accuracy_verified':False})
        # Cleanup only the exact, hashed batch under the explicitly selected disposable root.
        resolved=work.resolve();root=a.local.resolve()
        if resolved.parent!=root or resolved.name!=ident:raise ValueError('Unsafe cleanup target')
        shutil.rmtree(resolved)
    print('BOUNDED_INVOCATION_FINISHED',count,flush=True)


if __name__=='__main__':main()
