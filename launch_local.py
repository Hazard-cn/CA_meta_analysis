"""Run the local pilot or frozen ten-paper sample with resource monitoring."""
from pathlib import Path
from datetime import datetime,timezone
import argparse,hashlib,json,os,shutil,subprocess,time,sys,zipfile
import psutil
ROOT=Path(__file__).resolve().parents[3];CODE=Path(__file__).parent
BASE=ROOT/'reports/ocr_v160_local_20261112'
SOURCE=ROOT/'reports/ocr_v160_new10_20261112'
PYTHON=Path('D:/PaddleOCRVL/.venv/Scripts/python.exe')
RUNTIME=['geometry.py','audit.py','structure.py','tiling.py','validation.py','panels.py','region_processing.py','crop_evidence.py','run_vl_tables.py','l4_support.py','benchmark_support.py','scan_local.py','run_local.py','gpu_runtime.py','output_checks.py']
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def save(p,x):Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8')
def main():
    ap=argparse.ArgumentParser();ap.add_argument('--papers',default='N001');ap.add_argument('--max-seconds',type=int,default=7200);ap.add_argument('--round',default='round_02');a=ap.parse_args()
    assert a.round.replace('_','').isalnum()
    W=BASE/a.round;W.mkdir(exist_ok=True)
    manifest=json.loads((SOURCE/'selection_manifest.json').read_text(encoding='utf-8'))
    assert a.papers=='all' or set(a.papers.split(',')).issubset({r['code'] for r in manifest['selected']})
    inp=W/'input'
    if not inp.exists():
        inp.mkdir();shutil.copytree(SOURCE/'input/pdfs',inp/'pdfs')
        shutil.copyfile(SOURCE/'selection_manifest.json',inp/'sample_manifest.json')
        for n in RUNTIME:shutil.copyfile(CODE/n,inp/n)
        save(inp/'SHA256SUMS.json',{p.relative_to(inp).as_posix():digest(p) for p in inp.rglob('*') if p.is_file()})
    else:
        sums=json.loads((inp/'SHA256SUMS.json').read_text());assert all(digest(inp/n)==h for n,h in sums.items())
        assert all(digest(CODE/n)==sums[n] for n in RUNTIME),'Frozen local code changed; use a new round directory'
    model_manifest=json.loads(Path('D:/PaddleOCRVL/models/model_manifest.json').read_text(encoding='utf-8'))
    model_receipt=W/'models_verified.json'
    if not model_receipt.exists():
        assert all(digest(Path(m['archive']))==m['archive_sha256'] for m in model_manifest['models'])
        save(model_receipt,model_manifest)
    jobid=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'_'+a.papers.replace(',','_')
    job=W/'sessions'/jobid;job.mkdir(parents=True)
    if (W/'results/summary.json').exists():
        with zipfile.ZipFile(job/'prior_results_snapshot.zip','w',zipfile.ZIP_DEFLATED) as z:
            for p in (W/'results').rglob('*'):
                if p.is_file() and p.suffix.lower() not in {'.png','.jpg','.pdf'}:z.write(p,p.relative_to(W/'results').as_posix())
    env=os.environ.copy();cache=BASE/'cache';cache.mkdir(exist_ok=True)
    env.update(PYTHONPATH=str(BASE/'vendor'),PYTHONUTF8='1',PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1',
               OCR_WORKDIR=str(W),OCR_MODEL_ROOT='D:/PaddleOCRVL/models',OCR_PAPERS=a.papers,
               PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK='True',FLAGS_allocator_strategy='auto_growth')
    for name in ['PADDLE_PDX_CACHE_HOME','PADDLE_HOME','PADDLE_EXTENSION_DIR','CUDA_CACHE_PATH','HF_HOME','MODELSCOPE_CACHE','TORCH_HOME','XDG_CACHE_HOME']:
        p=cache/name.lower();p.mkdir(exist_ok=True);env[name]=str(p)
    try:
        import pynvml
        pynvml.nvmlInit();gpu=pynvml.nvmlDeviceGetHandleByIndex(0)
    except Exception:gpu=None
    def sample():
        data={'available_ram_bytes':psutil.virtual_memory().available}
        if gpu is not None:
            mem=pynvml.nvmlDeviceGetMemoryInfo(gpu);use=pynvml.nvmlDeviceGetUtilizationRates(gpu)
            data.update(gpu_used_bytes=mem.used,gpu_free_bytes=mem.free,gpu_util_percent=use.gpu)
        return data
    start=time.perf_counter();baseline=sample();low=0;stop_reason=None;samples=[]
    session={'jobid':jobid,'requested_papers':a.papers,'started_utc':datetime.now(timezone.utc).isoformat(),'baseline':baseline,
             'min_free_ram_gib':4,'max_seconds':a.max_seconds,'cloud_runtime_created':False,'source_accuracy_verified':False}
    save(job/'session.json',session);save(W/'current_session.json',session)
    print('LOCAL_JOB',jobid,flush=True)
    with (job/'console.log').open('w',encoding='utf-8') as log,(job/'resources.jsonl').open('w',encoding='utf-8') as trace:
        proc=subprocess.Popen([str(PYTHON),'-B','-u',str(inp/'run_local.py')],env=env,stdout=log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        parent=psutil.Process(proc.pid);save(job/'process.json',{'pid':proc.pid,'jobid':jobid})
        while proc.poll() is None:
            s=sample();s['elapsed_seconds']=time.perf_counter()-start;rss=0
            try:processes=[parent]+parent.children(recursive=True)
            except psutil.Error:processes=[]
            for p in processes:
                try:rss+=p.memory_info().rss
                except psutil.Error:pass
            s['process_tree_rss_bytes']=rss;samples.append(s);trace.write(json.dumps(s)+'\n');trace.flush()
            low=low+1 if s['available_ram_bytes']<4*1024**3 else 0
            if low>=8 or s['elapsed_seconds']>a.max_seconds:
                stop_reason='low_available_ram' if low>=8 else 'time_limit'
                for p in reversed(processes):
                    try:p.terminate()
                    except psutil.Error:pass
                try:proc.wait(timeout=15)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
                break
            time.sleep(1)
    final={**session,'exit_code':proc.returncode,'stop_reason':stop_reason,'wall_seconds':time.perf_counter()-start,
           'peak_process_tree_rss_bytes':max(s['process_tree_rss_bytes'] for s in samples),
           'minimum_available_ram_bytes':min(s['available_ram_bytes'] for s in samples),
           'peak_whole_gpu_used_bytes':max((s.get('gpu_used_bytes',0) for s in samples)),
           'gpu_scope':'whole GPU including desktop; not solely the OCR process'}
    save(job/'resource_summary.json',final);save(W/'latest_session_result.json',final)
    if (W/'results/summary.json').exists():shutil.copyfile(W/'results/summary.json',job/'worker_summary.json')
    print(json.dumps(final,ensure_ascii=False),flush=True)
    sys.exit(proc.returncode or (124 if stop_reason else 0))
if __name__=='__main__':main()
