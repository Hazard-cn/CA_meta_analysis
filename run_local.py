"""Portable bounded batch worker. Raw predictions and source identities persist."""
import os
os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True')
from pathlib import Path
from datetime import datetime,timezone
import hashlib,json,time,subprocess,sys,traceback,zipfile,threading,shutil
W=Path(os.environ.get('OCR_WORKDIR',str(Path(__file__).resolve().parents[1])))
INPUT=W/'input';OUT=W/'results'
MODEL_ROOT=Path(os.environ['OCR_MODEL_ROOT'])
MAX_PIXELS=int(os.environ.get('OCR_MAX_PIXELS','786432'))
MAX_TOKENS=int(os.environ.get('OCR_MAX_TOKENS','4096'))
sys.path.insert(0,str(INPUT))
from gpu_runtime import configure_gpu_dlls
configure_gpu_dlls()
from region_processing import process_region
from panels import save_panels

def save(p,x):
    p=Path(p);tmp=p.with_suffix(p.suffix+'.tmp');tmp.write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8');tmp.replace(p)
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def main():
    OUT.mkdir(exist_ok=True);start=time.perf_counter();events=[];samples=[];stop=threading.Event()
    summary={'version':'1.8.3-dev','status':'started','role':'bounded_manifest_batch','tables':events,
             'source_accuracy_verified':False,'analysis_ready':False,'full_corpus_run':False,
             'automatic_gpu_retry_budget':0,'policy':'one_first_pass_per_region; evidence-bound CPU edits; unresolved items queued'}
    def sample():
        while not stop.wait(3):
            try:
                line=subprocess.check_output(['nvidia-smi','--query-gpu=memory.used,utilization.gpu','--format=csv,noheader,nounits'],text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                mem,use=map(float,line.strip().split(','));samples.append({'seconds':time.perf_counter()-start,'memory_mib':mem,'gpu_util_percent':use})
            except Exception:pass
    threading.Thread(target=sample,daemon=True).start()
    try:
        manifest=json.loads((INPUT/'sample_manifest.json').read_text(encoding='utf-8'))
        assert 0<len(manifest['selected'])<=manifest['max_papers']<=20
        assert len({r['sha256'] for r in manifest['selected']})==len(manifest['selected'])
        summary.update(full_corpus_run=bool(manifest.get('allow_full_corpus')),bounded_batch_run=True)
        requested=os.environ.get('OCR_PAPERS','all')
        if requested!='all':
            codes=set(requested.split(','));assert codes and codes.issubset({r['code'] for r in manifest['selected']})
            manifest={**manifest,'selected':[r for r in manifest['selected'] if r['code'] in codes],'parent_sample_size':len(manifest['selected'])}
        summary['requested_papers']=[r['code'] for r in manifest['selected']]
        sums=json.loads((INPUT/'SHA256SUMS.json').read_text())
        assert all(digest(INPUT/n)==h for n,h in sums.items()),'input hash mismatch'
        papers=[]
        for r in manifest['selected']:
            p=INPUT/r['pdf'];assert digest(p)==r['sha256'] and r['sha256'] not in manifest['excluded_sha256']
            papers.append({'code':r['code'],'pdf':str(p),'sha256':r['sha256'],'paper_id':r['paper_id']})
        save(OUT/'sample_manifest.json',manifest)
        fingerprint=hashlib.sha256(json.dumps({p.name:digest(p) for p in sorted(INPUT.glob('*.py'))},sort_keys=True).encode()).hexdigest()
        fingerprint=hashlib.sha256((fingerprint+str(MAX_PIXELS)+str(MAX_TOKENS)+str(MODEL_ROOT)).encode()).hexdigest()
        summary['code_fingerprint']=fingerprint
        summary.update(execution_target=os.environ.get('OCR_EXECUTION_TARGET','local'),max_pixels=MAX_PIXELS,max_new_tokens=MAX_TOKENS)
        gpu=subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total','--format=csv,noheader'],text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).strip();assert 'NVIDIA' in gpu
        import importlib.metadata as md
        versions={p:md.version(p) for p in ['paddleocr','paddlex','paddlepaddle-gpu','pymupdf']}
        assert versions=={'paddleocr':'3.7.0','paddlex':'3.7.2','paddlepaddle-gpu':'3.3.0','pymupdf':'1.27.2.2'}
        summary.update(gpu=gpu,versions=versions,python=sys.version)
        config={'run_dir':str(OUT),'model_root':str(MODEL_ROOT),'dpi':200,'papers':papers,'code_fingerprint':fingerprint}
        save(OUT/'config.json',config);t=time.perf_counter()
        stamp=OUT/'scan_fingerprint.json'
        if not (stamp.exists() and json.loads(stamp.read_text())['sha256']==fingerprint and (OUT/'scan_summary.json').exists() and all((OUT/p['code']/'targets.json').exists() for p in papers)):
            with (OUT/'scan.log').open('w',encoding='utf-8') as scan_log:
                subprocess.run([sys.executable,str(INPUT/'scan_local.py'),str(OUT/'config.json')],check=True,stdout=scan_log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            save(stamp,{'sha256':fingerprint})
        summary['scan_wall_seconds']=time.perf_counter()-t
        # Caption proxies flag potential missed detections, never synthesize a box.
        detection_review=[]
        for source in manifest['selected']:
            targets=json.loads((OUT/source['code']/'targets.json').read_text())
            table_pages={x['pdf_page'] for x in targets['targets']}
            caption_pages={x['page'] for x in source.get('caption_evidence',[]) if x['kind']=='table'}
            for n in sorted(caption_pages-table_pages):
                detection_review.append({'paper':source['code'],'pdf_page':n,'reason':'table_caption_proxy_without_detected_table','source_accuracy_verified':False})
        save(OUT/'detection_review_queue.json',detection_review)
        import paddle,paddlex,pymupdf,yaml
        from PIL import Image
        from paddleocr import PaddleOCRVL
        from benchmark_support import model_precision
        cfg=yaml.safe_load((Path(paddlex.__file__).parent/'configs/pipelines/PaddleOCR-VL-1.6.yaml').read_text())
        cfg.update(batch_size=1,use_queues=False,use_layout_detection=False,use_chart_recognition=False,use_seal_recognition=False,use_ocr_for_image_block=False,markdown_ignore_labels=[])
        cfg['SubModules']['VLRecognition'].update(batch_size=1,model_dir=str(MODEL_ROOT/'PaddleOCR-VL-1.6_infer'))
        (OUT/'effective_pipeline.yaml').write_text(yaml.safe_dump(cfg,sort_keys=False))
        model=None
        summary.update(vl_model_load_seconds=0,precision={'observed':False,'reason':'model not loaded until first uncached region'})
        for source in papers:
            pdir=OUT/source['code'];targets=json.loads((pdir/'targets.json').read_text())
            assert targets['source_sha256']==source['sha256']
            with pymupdf.open(source['pdf']) as doc:
                for item in targets['targets']:
                    dest=pdir/item['id'];dest.mkdir(exist_ok=True);t=time.perf_counter()
                    rec={'paper':source['code'],'paper_id':source['paper_id'],'region':item['id'],'pdf_page':item['pdf_page'],
                         'source_bbox_points':item['source_bbox_points'],'source_sha256':source['sha256'],'code_fingerprint':fingerprint,
                         'source_accuracy_verified':False,'analysis_ready':False,'calls':[]}
                    try:
                        image=Path(item['crop_file']);image_hash=digest(image);base=dest/'baseline';base.mkdir(exist_ok=True)
                        raw_path=base/'raw_table.html';call_path=base/'call.json'
                        cached=json.loads(call_path.read_text()) if call_path.exists() else {}
                        if raw_path.exists() and cached.get('input_sha256')==image_hash and cached.get('code_fingerprint')==fingerprint and cached.get('output_sha256')==digest(raw_path):
                            raw=raw_path.read_text(encoding='utf-8');rec['cached_call']=cached
                        else:
                            if model is None:
                                loaded=time.perf_counter()
                                model=PaddleOCRVL(pipeline_version='v1.6',device='gpu:0',use_doc_orientation_classify=False,use_doc_unwarping=False,use_layout_detection=False,use_chart_recognition=False,use_queues=False,paddlex_config=cfg)
                                summary.update(vl_model_load_seconds=time.perf_counter()-loaded,precision=model_precision(model))
                            ts=time.perf_counter()
                            result=list(model.predict(str(image),use_layout_detection=False,prompt_label='table',use_chart_recognition=False,max_pixels=MAX_PIXELS,max_new_tokens=MAX_TOKENS))[0]
                            paddle.device.synchronize();seconds=time.perf_counter()-ts
                            result.save_to_json(str(base/'raw_result.json'))
                            data=json.loads((base/'raw_result.json').read_text());raw='\n'.join(b['block_content'] for b in data['parsing_res_list'])
                            raw_path.write_text(raw,encoding='utf-8')
                            call={'kind':'first_pass','predict_seconds':seconds,'input_sha256':image_hash,'input_size':Image.open(image).size,
                                  'output_sha256':digest(raw_path),'code_fingerprint':fingerprint}
                            save(call_path,call);rec['calls'].append(call)
                        page=doc[item['pdf_page']-1]
                        r=process_region(raw,page,item['source_bbox_points'],item['orientation']['rotation_clockwise'],image=Image.open(image),source_sha256=source['sha256'])
                        candidate=r.pop('candidate');(dest/'candidate_table.html').write_text(candidate,encoding='utf-8')
                        from table_shape_guard import table_shape_guard
                        save(dest/'table_shape_guard.json',{'raw_alerts':table_shape_guard(raw),'candidate_alerts':table_shape_guard(candidate),
                                                           'source_accuracy_verified':False,'automatic_edit':False})
                        save(dest/'diagnostics.json',r);save(dest/'geometry.json',r['validation']['geometry']);save(dest/'changes.json',r['changes'])
                        try:panels=save_panels(candidate,dest);parse_error=None
                        except ValueError as exc:panels=[];parse_error=str(exc)
                        save(dest/'panel_manifest.json',panels)
                        final=r['validation'];g=final['geometry']
                        rec.update(status='processed',panel_count=len(panels),parse_error=parse_error,geometry_reliable=g['geometry_reliable'],
                                   validation_route=final['validation_route'],capability_limits=final['capability_limits'],
                                   suspected_conflicts=len(final['suspected_content_conflicts']),changes=len(r['changes']),review_required=True,
                                   retry_decision=r['retry_decision'],candidate_sha256=digest(dest/'candidate_table.html'))
                    except Exception:
                        rec.update(status='failed',error=traceback.format_exc());print(rec['error'],flush=True)
                    rec['wall_seconds']=time.perf_counter()-t;events.append(rec);save(dest/'record.json',rec);save(OUT/'summary.json',summary)
                    print('REGION_DONE',source['code'],item['id'],rec['status'],round(rec['wall_seconds'],1),flush=True)
                    if rec['status']=='failed':raise RuntimeError('Stop local run after region failure; preserve all evidence')
                    if model is not None:paddle.device.cuda.empty_cache()
            save(pdir/'paper_complete.json',{'regions':len(targets['targets']),'source_sha256':source['sha256'],'source_accuracy_verified':False})
        summary.update(status='complete' if all(e['status']=='processed' for e in events) else 'partial_failure',papers_processed=len(papers))
    except Exception:
        summary.update(status='failed',error=traceback.format_exc());print(summary['error'],flush=True)
    finally:
        stop.set();summary.update(worker_wall_seconds=time.perf_counter()-start,finished_at=datetime.now(timezone.utc).isoformat(),
                                 predict_seconds=sum(c['predict_seconds'] for e in events for c in e['calls']),
                                 processed_regions=sum(e['status']=='processed' for e in events),failed_regions=sum(e['status']=='failed' for e in events))
        save(OUT/'summary.json',summary);save(OUT/'gpu_samples.json',samples)
        code=OUT/'execution_code';code.mkdir(exist_ok=True)
        for p in INPUT.glob('*.py'):shutil.copyfile(p,code/p.name)
        for name in ['session.json','install_done.json','model_download_done.json','install.log']:
            if (W/name).exists():shutil.copyfile(W/name,OUT/name)
        files={p.relative_to(OUT).as_posix():digest(p) for p in OUT.rglob('*') if p.is_file() and p.suffix.lower() not in {'.png','.pdf','.jpg'} and p.name!='OUTPUT_SHA256SUMS.json'}
        save(OUT/'OUTPUT_SHA256SUMS.json',files)
        package=W/'results.zip'
        with zipfile.ZipFile(package,'w',zipfile.ZIP_DEFLATED) as z:
            for n in sorted(files):z.write(OUT/n,n)
            z.write(OUT/'OUTPUT_SHA256SUMS.json','OUTPUT_SHA256SUMS.json')
        save(W/'worker_done.json',{'status':summary['status'],'bytes':package.stat().st_size,'sha256':digest(package),'worker_wall_seconds':summary['worker_wall_seconds']})
        print('WORKER_DONE',json.dumps(json.loads((W/'worker_done.json').read_text())),flush=True)
if __name__=='__main__':
    main()
    sys.exit(0 if json.loads((W/'worker_done.json').read_text())['status']=='complete' else 1)
