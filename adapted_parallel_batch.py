"""Shared frozen layout scan, two disjoint table shards, unchanged v1.9 processing.

Only scheduling and aggregation differ. Every table is processed by the original
run_local.py in exactly one shard. The original full-paper scan is retained.
"""
from pathlib import Path
import os,sys,json,time,hashlib,shutil,subprocess,threading,traceback,zipfile,uuid
from datetime import datetime,timezone


def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(8*1024**2),b''):h.update(b)
    return h.hexdigest()
def save(p,d):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);t=p.with_suffix(p.suffix+'.tmp')
    t.write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding='utf-8');t.replace(p)


def fingerprint(inp,model_root,max_pixels,max_tokens):
    first=hashlib.sha256(json.dumps({p.name:sha(p) for p in sorted(Path(inp).glob('*.py'))},sort_keys=True).encode()).hexdigest()
    return hashlib.sha256((first+str(max_pixels)+str(max_tokens)+str(model_root)).encode()).hexdigest()


def split_tasks(tasks,workers=2):
    assert len({(x['paper'],x['region']) for x in tasks})==len(tasks)
    groups=[[] for _ in range(workers)];loads=[0.]*workers
    for x in sorted(tasks,key=lambda r:(-r['weight'],r['paper'],r['region'])):
        i=min(range(workers),key=lambda n:(loads[n],n));groups[i].append(x);loads[i]+=x['weight']
    assert all(groups)
    return groups


def require_exact_coverage(expected,records):
    keys=[(r['paper'],r['region']) for r in records]
    if len(keys)!=len(set(keys)) or set(keys)!=set(expected):raise ValueError('table shard coverage mismatch')
    if any(r.get('status')!='processed' for r in records):raise ValueError('failed region in shard')


def package(work,summary,samples,start):
    out=work/'results';summary.update(worker_wall_seconds=time.perf_counter()-start,finished_at=datetime.now(timezone.utc).isoformat())
    summary['cuda_loading_environment']={k:os.environ.get(k) for k in ['CUDA_MODULE_LOADING','CUDA_MODULE_DATA_LOADING']}
    summary['requested_table_workers']=int(os.environ.get('OCR_TABLE_WORKERS','2'))
    save(out/'summary.json',summary);save(out/'gpu_samples.json',samples)
    code=out/'execution_code';code.mkdir(exist_ok=True)
    for p in (work/'input').glob('*.py'):shutil.copyfile(p,code/p.name)
    ops=out/'execution_orchestration';ops.mkdir(exist_ok=True)
    opdir=Path(os.environ['OCR_ORCHESTRATION_DIR'])
    for p in opdir.glob('*.py'):shutil.copyfile(p,ops/p.name)
    if (opdir/'orchestration_hashes.json').exists():shutil.copyfile(opdir/'orchestration_hashes.json',ops/'orchestration_hashes.json')
    files={p.relative_to(out).as_posix():sha(p) for p in out.rglob('*') if p.is_file() and p.suffix.lower() not in {'.png','.pdf','.jpg'} and p.name!='OUTPUT_SHA256SUMS.json'}
    save(out/'OUTPUT_SHA256SUMS.json',files)
    with zipfile.ZipFile(work/'results.zip','w',zipfile.ZIP_DEFLATED) as z:
        for n in sorted(files):z.write(out/n,n)
        z.write(out/'OUTPUT_SHA256SUMS.json','OUTPUT_SHA256SUMS.json')
    save(work/'worker_done.json',{'status':summary['status'],'bytes':(work/'results.zip').stat().st_size,'sha256':sha(work/'results.zip'),'worker_wall_seconds':summary['worker_wall_seconds']})


def main():
    work=Path(os.environ['OCR_WORKDIR']);inp=work/'input';out=work/'results';out.mkdir(exist_ok=True)
    model_root=Path(os.environ['OCR_MODEL_ROOT']);max_pixels=int(os.environ.get('OCR_MAX_PIXELS','786432'));max_tokens=int(os.environ.get('OCR_MAX_TOKENS','4096'))
    requested_workers=int(os.environ.get('OCR_TABLE_WORKERS','2'));assert requested_workers in (2,3)
    start=time.perf_counter();samples=[];stop=threading.Event();children=[];logs=[];attempt=None
    summary={'version':'1.9.0-dev','status':'started','tables':[],'source_accuracy_verified':False,'analysis_ready':False,
             'orchestration_version':'mcp-capacity-v5','automatic_gpu_retry_budget':0}
    def sample():
        while not stop.is_set():
            try:
                m,u=map(float,subprocess.check_output(['nvidia-smi','--query-gpu=memory.used,utilization.gpu','--format=csv,noheader,nounits'],text=True).strip().split(','))
                samples.append({'seconds':time.perf_counter()-start,'memory_mib':m,'gpu_util_percent':u})
            except Exception:pass
            stop.wait(1)
    thread=threading.Thread(target=sample,daemon=True);thread.start()
    try:
        manifest=read(inp/'sample_manifest.json');assert 0<len(manifest['selected'])<=manifest['max_papers']<=20
        assert len({p['sha256'] for p in manifest['selected']})==len(manifest['selected'])
        for n,h in read(inp/'SHA256SUMS.json').items():assert sha(inp/n)==h,'input hash mismatch'
        papers=[]
        for p in manifest['selected']:
            assert sha(inp/p['pdf'])==p['sha256'] and p['sha256'] not in manifest['excluded_sha256']
            papers.append({'code':p['code'],'pdf':str(inp/p['pdf']),'sha256':p['sha256'],'paper_id':p['paper_id']})
        fp=fingerprint(inp,model_root,max_pixels,max_tokens)
        config={'run_dir':str(out),'model_root':str(model_root),'dpi':200,'papers':papers,'code_fingerprint':fp}
        save(out/'sample_manifest.json',manifest);save(out/'config.json',config)
        scan_start=time.perf_counter();stamp=out/'scan_fingerprint.json'
        if not (stamp.exists() and read(stamp).get('sha256')==fp and (out/'scan_summary.json').exists() and all((out/p['code']/'targets.json').exists() for p in papers)):
            with (out/'scan.log').open('w') as log:subprocess.run([sys.executable,str(inp/'scan_local.py'),str(out/'config.json')],stdout=log,stderr=subprocess.STDOUT,check=True)
            save(stamp,{'sha256':fp})
        scan_seconds=time.perf_counter()-scan_start
        from PIL import Image
        targets={p['code']:read(out/p['code']/'targets.json') for p in papers};tasks=[]
        for p in papers:
            assert targets[p['code']]['source_sha256']==p['sha256']
            for t in targets[p['code']]['targets']:
                image=Path(t['crop_file']);assert image.resolve().is_relative_to(out.resolve())
                with Image.open(image) as im:weight=im.width*im.height
                tasks.append({'paper':p['code'],'region':t['id'],'weight':weight,'input_sha256':sha(image)})
        if len(tasks)<2:
            # The frozen worker handles zero/one table without an unnecessary replica.
            with (work/'single_fallback.log').open('w') as log:subprocess.run([sys.executable,str(inp/'run_local.py')],check=True,stdout=log,stderr=subprocess.STDOUT)
            summary=read(out/'summary.json');summary.update(orchestration_version='mcp-capacity-v5',workers_used=1 if tasks else 0,
                scan_wall_seconds=scan_seconds,shared_layout_scan=True,prediction_time_semantics='sum of per-call latency; one worker')
        else:
            groups=split_tasks(tasks,min(requested_workers,len(tasks)));attempt=work/('parallel_attempt_'+uuid.uuid4().hex[:12]);attempt.mkdir()
            save(attempt/'assignment.json',{'tasks':groups,'policy':'largest crop area first, balanced disjoint table shards','code_fingerprint':fp})
            phase_start=time.perf_counter()
            for i,group in enumerate(groups):
                sw=attempt/('worker_'+str(i));si=sw/'input';so=sw/'results';sw.mkdir();so.mkdir();shutil.copytree(inp,si)
                keys={(r['paper'],r['region']) for r in group};codes={r['paper'] for r in group}
                sm={**manifest,'selected':[p for p in manifest['selected'] if p['code'] in codes],
                    'processing_scope':'disjoint table shard of original full-paper scan','shard_index':i,'parent_paper_count':len(papers)}
                save(si/'sample_manifest.json',sm)
                save(si/'SHA256SUMS.json',{p.relative_to(si).as_posix():sha(p) for p in si.rglob('*') if p.is_file() and p.name!='SHA256SUMS.json'})
                for code in sorted(codes):
                    t=targets[code];sd=so/code;sd.mkdir()
                    save(sd/'targets.json',{**t,'targets':[x for x in t['targets'] if (code,x['id']) in keys],
                        'processing_scope':'selected table shard; full layout evidence remains in parent results','selected_target_ids':[r for c,r in sorted(keys) if c==code]})
                save(so/'scan_fingerprint.json',{'sha256':fp})
                save(so/'scan_summary.json',{'phase':'shared_scan_reuse','source':str(out/'scan_summary.json'),
                    'papers':[{'paper':c,'targets':sum(x['paper']==c for x in group)} for c in sorted(codes)]})
                env=os.environ.copy();env.update(OCR_WORKDIR=str(sw),OCR_PAPERS='all',OCR_EXECUTION_TARGET='Colab L4 via MCP, disjoint table shard '+str(i))
                log=(sw/'console.log').open('w');logs.append(log)
                if len(groups)>=2:
                    ready=sw/'model_ready.json';go=attempt/'models_loaded.go'
                    command=[sys.executable,'-u',str(Path(os.environ['OCR_ORCHESTRATION_DIR'])/'worker_init_gate.py'),
                        '--script',str(si/'run_local.py'),'--ready',str(ready),'--go',str(go)]
                else:command=[sys.executable,'-u',str(si/'run_local.py')]
                children.append(subprocess.Popen(command,env=env,stdout=log,stderr=subprocess.STDOUT))
                if len(groups)>=2:
                    deadline=time.monotonic()+float(os.environ.get('OCR_INIT_READY_TIMEOUT_SECONDS','180'))
                    while not ready.exists():
                        if any(p.poll() not in (None,0) for p in children):raise RuntimeError('model init gate worker failed before readiness')
                        if children[-1].poll()==0:break  # Fully restored shard needs no model constructor.
                        if time.monotonic()>deadline:raise TimeoutError('model init gate readiness exceeded 180 seconds')
                        time.sleep(.1)
            if len(groups)>=2:(attempt/'models_loaded.go').write_text('all model constructors complete; allow unchanged inference')
            while any(p.poll() is None for p in children):
                if any(p.poll() not in (None,0) for p in children):raise RuntimeError('table shard failed; all shard artifacts retained')
                time.sleep(1)
            assert all(p.returncode==0 for p in children)
            for log in logs:log.close()
            phase_seconds=time.perf_counter()-phase_start
            shard_summaries=[read(attempt/('worker_'+str(i))/'results/summary.json') for i in range(len(groups))]
            records=[r for s in shard_summaries for r in s['tables']]
            expected={(t['paper'],t['region']) for t in tasks};require_exact_coverage(expected,records)
            taskmap={(t['paper'],t['region']):t for t in tasks}
            metadata=out/'orchestration';metadata.mkdir(exist_ok=True);save(metadata/'assignment.json',read(attempt/'assignment.json'))
            for i,s in enumerate(shard_summaries):
                assert s['status']=='complete' and s['code_fingerprint']==fp and s['max_pixels']==max_pixels and s['max_new_tokens']==max_tokens
                sw=attempt/('worker_'+str(i));shutil.copyfile(sw/'results.zip',metadata/('worker_'+str(i)+'_results.zip'))
                if (sw/'model_ready.json').exists():shutil.copyfile(sw/'model_ready.json',metadata/('worker_'+str(i)+'_model_ready.json'))
                shutil.copyfile(sw/'console.log',metadata/('worker_'+str(i)+'_console.log'))
                for r in s['tables']:
                    src=sw/'results'/r['paper']/r['region'];dst=out/r['paper']/r['region']
                    assert not dst.exists(),'refuse to overwrite existing region outputs'
                    call=read(src/'baseline/call.json');assert call['input_sha256']==taskmap[(r['paper'],r['region'])]['input_sha256']
                    assert call['output_sha256']==sha(src/'baseline/raw_table.html') and r['candidate_sha256']==sha(src/'candidate_table.html')
                    shutil.copytree(src,dst)
            order={p['code']:i for i,p in enumerate(papers)};records.sort(key=lambda r:(order[r['paper']],r['pdf_page'],r['region']))
            summary={**shard_summaries[0],'tables':records,'status':'complete','requested_papers':[p['code'] for p in papers],
                'papers_processed':len(papers),'processed_regions':len(records),'failed_regions':0,
                'scan_wall_seconds':scan_seconds,'predict_seconds':sum(s['predict_seconds'] for s in shard_summaries),
                'vl_model_load_seconds':sum(s.get('vl_model_load_seconds',0) for s in shard_summaries),
                'model_load_seconds_aggregation':'sum across workers; may overlap',
                'prediction_time_semantics':'sum of per-call latency across workers; calls overlap',
                'parallel_workers_wall_seconds':phase_seconds,'workers_used':len(groups),'orchestration_version':'mcp-capacity-v5',
                'shared_layout_scan':True,'staggered_model_initialization':len(groups)>=2,'execution_target':'Colab L4 via MCP, disjoint table workers',
                'shard_worker_wall_seconds':[s['worker_wall_seconds'] for s in shard_summaries],
                'worker_precisions':[s['precision'] for s in shard_summaries]}
            detection=[]
            for p in manifest['selected']:
                pages={t['pdf_page'] for t in targets[p['code']]['targets']}
                for page in sorted({c['page'] for c in p.get('caption_evidence',[]) if c['kind']=='table'}-pages):
                    detection.append({'paper':p['code'],'pdf_page':page,'reason':'table_caption_proxy_without_detected_table','source_accuracy_verified':False})
                save(out/p['code']/'paper_complete.json',{'regions':len(targets[p['code']]['targets']),'source_sha256':p['sha256'],'source_accuracy_verified':False})
            save(out/'detection_review_queue.json',detection)
            shutil.copyfile(attempt/'worker_0/results/effective_pipeline.yaml',out/'effective_pipeline.yaml')
    except Exception:
        summary.update(status='failed',error=traceback.format_exc());print(summary['error'],flush=True)
    finally:
        for p in children:
            if p.poll() is None:p.terminate()
        for p in children:
            try:p.wait(timeout=10)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        for log in logs:
            if not log.closed:log.close()
        if summary['status']!='complete' and attempt is not None:
            failed=out/'orchestration_failed';failed.mkdir(exist_ok=True)
            for sw in attempt.glob('worker_*'):
                if (sw/'results').exists():shutil.copytree(sw/'results',failed/sw.name/'results')
                if (sw/'console.log').exists():shutil.copyfile(sw/'console.log',failed/sw.name/'console.log')
            save(failed/'scope.json',{'status':'partial_failed_attempt','source_accuracy_verified':False,
                'note':'Retained partial child outputs. Do not treat them as completed papers.'})
        stop.set();thread.join(timeout=2)
        package(work,summary,samples,start)
        print('PARALLEL_BATCH_DONE',json.dumps({'status':summary['status'],'papers':summary.get('papers_processed'),
            'tables':len(summary['tables']),'seconds':summary['worker_wall_seconds']}),flush=True)
    return 0 if summary['status']=='complete' else 1


if __name__=='__main__':sys.exit(main())
