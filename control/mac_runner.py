"""Single-paper Mac supervisor with immutable assignment, exact receipts and no retries."""
from pathlib import Path
from datetime import datetime,timezone
import hashlib,json,os,shutil,subprocess,sys,time,traceback,zipfile
import psutil
ROOT=Path(__file__).resolve().parents[1]
PILOT=ROOT.parent/'ocr_pilot_20261112'
def utc(): return datetime.now(timezone.utc).isoformat()
def read(p): return json.loads(Path(p).read_text())
def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(4*1024**2),b''):h.update(b)
    return h.hexdigest()
def save(p,v):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    q=p.with_suffix(p.suffix+'.tmp');q.write_text(json.dumps(v,ensure_ascii=False,indent=2));q.replace(p)
def stop_tree(p):
    try: children=psutil.Process(p.pid).children(recursive=True)
    except psutil.NoSuchProcess: children=[]
    for c in reversed(children):
        try:c.terminate()
        except psutil.NoSuchProcess:pass
    if p.poll() is None:p.terminate()
    _,alive=psutil.wait_procs(children,timeout=15)
    for c in alive:
        try:c.kill()
        except psutil.NoSuchProcess:pass
    try:p.wait(timeout=15)
    except subprocess.TimeoutExpired:p.kill();p.wait()
def verify(work,row,signature):
    out=work/'results';done=read(work/'worker_done.json');summary=read(out/'summary.json')
    assert done['status']==summary['status']=='complete'
    assert sha(work/'results.zip')==done['sha256']
    with zipfile.ZipFile(work/'results.zip') as z:assert z.testzip() is None
    for n,h in read(out/'OUTPUT_SHA256SUMS.json').items():assert sha(out/n)==h,n
    assert sha(work/'input'/row['pdf'])==row['sha256']
    pdir=out/row['code'];targets=read(pdir/'targets.json');complete=read(pdir/'paper_complete.json')
    assert complete['source_sha256']==targets['source_sha256']==row['sha256']
    assert len(targets['pages'])==row['pages']
    for t in targets['targets']:
        rec=read(pdir/t['id']/'record.json')
        assert rec['status']=='processed' and rec['source_sha256']==row['sha256']
    for t in targets['targets']+targets.get('figures',[]):assert Path(t['crop_file']).is_file()
    sums={p.relative_to(out).as_posix():sha(p) for p in out.rglob('*') if p.is_file()}
    save(work/'ALL_ARTIFACT_SHA256SUMS.json',sums)
    receipt={'status':'complete','run_fingerprint':signature,**{k:row[k] for k in ['paper_id','code','sha256','name','forward_position','pages']},
        'tables':len(targets['targets']),'figures':len(targets.get('figures',[])),
        'archive_sha256':done['sha256'],'archive_bytes':done['bytes'],'remote_results':str(pdir),
        'workdir':str(work),'all_artifacts_manifest_sha256':sha(work/'ALL_ARTIFACT_SHA256SUMS.json'),
        'backend':'Apple M2 / MLX BF16 / CPU layout','source_accuracy_verified':False,'analysis_ready':False,'verified_utc':utc()}
    save(work/'verified_paper.json',receipt);return receipt
def main():
    import argparse
    ap=argparse.ArgumentParser();ap.add_argument('--limit',type=int);args=ap.parse_args()
    # A PID and creation-time lock rejects duplicate dispatchers without touching others.
    lock=ROOT/'runner_lock.json'
    if lock.exists():
        old=read(lock)
        try:
            if abs(psutil.Process(old['pid']).create_time()-old['created_unix'])<.01:raise RuntimeError('Mac dispatcher already running')
        except psutil.NoSuchProcess:pass
    save(lock,{'pid':os.getpid(),'created_unix':psutil.Process().create_time()})
    queue=read(ROOT/'assignment.json');rows=queue['papers'];sums=read(ROOT/'runtime/SHA256SUMS.json')
    for n,h in sums.items():assert sha(ROOT/'runtime'/n)==h,n
    signature=sha(ROOT/'assignment.json')+sha(ROOT/'runtime/SHA256SUMS.json')
    events=[];p=None;awake=subprocess.Popen(['/usr/bin/caffeinate','-i','-w',str(os.getpid())])
    st={'status':'running','supervisor_pid':os.getpid(),'started_utc':utc(),'assigned_papers':len(rows),
        'from_position':rows[0]['forward_position'],'to_position':rows[-1]['forward_position'],
        'source_accuracy_verified':False,'analysis_ready':False,'run_fingerprint':signature}
    def update():
        st.update(updated_utc=utc(),completed_papers=len(events),completed_pages=sum(e['pages'] for e in events),
            completed_tables=sum(e['tables'] for e in events),disk_free_gib=round(shutil.disk_usage(ROOT).free/1024**3,1))
        save(ROOT/'mac_state.json',st);save(ROOT/'completed_mac_papers.json',{'papers':events})
    env={**os.environ,'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','HF_HOME':str(PILOT/'cache/huggingface'),
        'PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK':'True','TOKENIZERS_PARALLELISM':'false','OMP_NUM_THREADS':'1',
        'OPENBLAS_NUM_THREADS':'1','VECLIB_MAXIMUM_THREADS':'4','PYTHONDONTWRITEBYTECODE':'1',
        'OCR_MODEL_ROOT':str(PILOT/'models'),'OCR_PAPERS':'all','OCR_MAX_PIXELS':'786432','OCR_MAX_TOKENS':'4096',
        'OCR_EXECUTION_TARGET':'Mac mini M2 / MLX BF16 / CPU layout / v190 independent assignment'}
    try:
        for row in rows:
            work=ROOT/'papers'/f"{row['forward_position']:04d}_{row['code']}"
            if (work/'verified_paper.json').exists():
                rec=read(work/'verified_paper.json');assert rec['run_fingerprint']==signature
                assert sha(work/'results.zip')==rec['archive_sha256'];events.append(rec);update();continue
            if args.limit is not None and len(events)>=args.limit:st['status']='pilot_complete';break
            if (ROOT/'STOP_AFTER_PAPER').exists():st['status']='stopped_at_paper_boundary';break
            assert shutil.disk_usage(ROOT).free>20*1024**3,'Mac free space below 20 GiB'
            st.update(current_paper_id=row['paper_id'],current_name=row['name'],current_forward_position=row['forward_position'])
            source=ROOT/'pdfs'/(row['sha256']+'.pdf')
            while not source.exists():
                st['status']='waiting_input';update();time.sleep(15)
                if (ROOT/'STOP_AFTER_PAPER').exists():st['status']='stopped_at_paper_boundary';return
            assert sha(source)==row['sha256']
            inp=work/'input';(inp/'pdfs').mkdir(parents=True,exist_ok=True)
            dest=inp/row['pdf']
            if not dest.exists():os.link(source,dest)
            for n,h in sums.items():
                assert sha(ROOT/'runtime'/n)==h;shutil.copyfile(ROOT/'runtime'/n,inp/n)
            save(inp/'sample_manifest.json',{'selected':[row],'max_papers':1,'excluded_sha256':[],
                'parent_sample_size':2463,'allow_full_corpus':False,'task_scope':'Mac disjoint assigned range'})
            save(inp/'SHA256SUMS.json',{p.relative_to(inp).as_posix():sha(p) for p in inp.rglob('*') if p.is_file() and p.name!='SHA256SUMS.json'})
            env['OCR_WORKDIR']=str(work);log=work/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'_console.log')
            timer=time.monotonic();st.update(status='running',current_started_utc=utc(),current_log=str(log))
            with log.open('w') as f:
                p=subprocess.Popen([str(PILOT/'.venv-v170/bin/python'),'-B','-u',str(inp/'run_local_mac.py')],env=env,stdout=f,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL)
                st['worker_pid']=p.pid;update();print('PAPER_STARTED',row['forward_position'],flush=True)
                while p.poll() is None:
                    if time.monotonic()-timer>7200:stop_tree(p);raise TimeoutError('Paper exceeded 7200 seconds; evidence retained')
                    update();time.sleep(10)
            if p.returncode:raise RuntimeError('Mac worker failed; inspect '+str(log))
            events.append(verify(work,row,signature));update();print('PAPER_VERIFIED',row['forward_position'],flush=True)
        else:st['status']='assignment_complete'
    except BaseException:
        if p is not None and p.poll() is None:stop_tree(p)
        st.update(status='needs_attention',error=traceback.format_exc());raise
    finally:
        st['ended_utc']=utc();update();awake.terminate();awake.wait(timeout=10)
if __name__=='__main__':main()
