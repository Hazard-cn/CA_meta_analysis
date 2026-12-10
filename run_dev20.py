"""Bounded development experiment. General algorithms; manifest-limited run."""
import os
os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True')
from pathlib import Path
import json,time,hashlib,subprocess,sys,traceback,zipfile,threading,shutil,gc
from datetime import datetime,timezone
W=Path(os.environ.get('OCR_WORKDIR','/content/ocr_general_v150'))
INPUT=W/'input';OUT=W/'results';OUT.mkdir(exist_ok=True)
sys.path.insert(0,str(INPUT))
import run_vl_tables as engine
from geometry import infer
from audit import check,typography_guard,choose,retry_needed
from tiling import make_tiles,assemble
from structure import repair_structure

def save(p,x):Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8')
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def main():
    start=time.perf_counter();events=[];samples=[];stop=threading.Event()
    summary={'version':'1.5.0-dev','status':'started','role':'development_not_independent_test','source_accuracy_verified':False,'analysis_ready':False,'tables':events,'retry_region_budget':30,'full_corpus_run':False}
    def sample():
        while not stop.wait(3):
            try:
                a=subprocess.check_output(['nvidia-smi','--query-gpu=memory.used,utilization.gpu','--format=csv,noheader,nounits'],text=True)
                m,u=map(float,a.strip().split(','));samples.append({'elapsed_seconds':time.perf_counter()-start,'memory_mib':m,'gpu_util_percent':u})
            except Exception:pass
    threading.Thread(target=sample,daemon=True).start()
    try:
        manifest=json.loads((INPUT/'sample_manifest.json').read_text(encoding='utf-8'))
        assert len(manifest['selected'])==manifest['max_papers']==20 and not manifest['allow_full_corpus']
        papers=[]
        for r in manifest['selected']:
            path=INPUT/r['pdf'];assert digest(path)==r['sha256'];assert r['sha256'] not in manifest['excluded_sha256']
            papers.append({'code':r['code'],'pdf':str(path),'sha256':r['sha256'],'paper_id':r['paper_id']})
        save(OUT/'sample_manifest.json',manifest)
        code_fingerprint=hashlib.sha256(json.dumps({p.name:digest(p) for p in sorted(INPUT.glob('*.py'))},sort_keys=True).encode()).hexdigest()
        summary['code_fingerprint']=code_fingerprint
        gpu=subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total','--format=csv,noheader'],text=True).strip();assert 'L4' in gpu
        import importlib.metadata as md
        versions={p:md.version(p) for p in ['paddleocr','paddlex','paddlepaddle-gpu','pymupdf']}
        assert versions['paddleocr']=='3.7.0' and versions['paddlex']=='3.7.2' and versions['paddlepaddle-gpu']=='3.3.0'
        summary.update(gpu=gpu,versions=versions,python=sys.version)
        config={'run_dir':str(OUT),'model_root':str(W/'models'),'dpi':200,'papers':papers}
        save(OUT/'config.json',config);t=time.perf_counter()
        # Separate process releases the layout model before VL loading.
        scan_fingerprint=hashlib.sha256(json.dumps({'scripts':{n:digest(INPUT/n) for n in ['scan_dev20.py','run_vl_tables.py','l4_support.py']},'dpi':config['dpi'],'versions':versions},sort_keys=True).encode()).hexdigest()
        scan_stamp=OUT/'scan_fingerprint.json'
        scan_reusable=scan_stamp.exists() and json.loads(scan_stamp.read_text()).get('sha256')==scan_fingerprint and (OUT/'scan_summary.json').exists() and all((OUT/s['code']/'targets.json').exists() and json.loads((OUT/s['code']/'targets.json').read_text())['source_sha256']==s['sha256'] for s in papers)
        if not scan_reusable:
            subprocess.run([sys.executable,str(INPUT/'scan_dev20.py'),str(OUT/'config.json')],check=True)
            save(scan_stamp,{'sha256':scan_fingerprint})
        summary['scan_wall_seconds']=time.perf_counter()-t
        summary['scan_reused']=scan_reusable
        import paddle,paddlex,pymupdf,yaml
        from PIL import Image
        from paddleocr import PaddleOCRVL
        from benchmark_support import model_precision
        cfg=yaml.safe_load((Path(paddlex.__file__).parent/'configs/pipelines/PaddleOCR-VL-1.6.yaml').read_text())
        cfg.update(batch_size=1,use_queues=False,use_layout_detection=False,use_chart_recognition=False,use_seal_recognition=False,use_ocr_for_image_block=False,markdown_ignore_labels=[])
        cfg['SubModules']['VLRecognition'].update(batch_size=1,model_dir=str(W/'models/PaddleOCR-VL-1.6_infer'))
        (OUT/'effective_pipeline.yaml').write_text(yaml.safe_dump(cfg,sort_keys=False))
        t=time.perf_counter();model=PaddleOCRVL(pipeline_version='v1.6',device='gpu:0',use_doc_orientation_classify=False,use_doc_unwarping=False,use_layout_detection=False,use_chart_recognition=False,use_queues=False,paddlex_config=cfg)
        summary.update(vl_model_load_seconds=time.perf_counter()-t,precision=model_precision(model));retried=0
        def predict(image,dest,kind):
            dest.mkdir(exist_ok=True);t=time.perf_counter()
            result=list(model.predict(str(image),use_layout_detection=False,prompt_label='table',use_chart_recognition=False,max_pixels=1284505,max_new_tokens=4096))[0]
            paddle.device.cuda.synchronize();seconds=time.perf_counter()-t
            result.save_to_json(str(dest/'raw_result.json'))
            data=json.loads((dest/'raw_result.json').read_text());raw='\n'.join(b['block_content'] for b in data['parsing_res_list'])
            (dest/'raw_table.html').write_text(raw,encoding='utf-8')
            call={'kind':kind,'predict_seconds':seconds,'input_sha256':digest(image),'input_size':Image.open(image).size,'output_sha256':digest(dest/'raw_table.html')};save(dest/'call.json',call)
            return raw,call
        for source in papers:
            pdir=OUT/source['code'];targets=json.loads((pdir/'targets.json').read_text())
            with pymupdf.open(source['pdf']) as doc:
                for item in targets['targets']:
                    dest=pdir/item['id'];dest.mkdir(exist_ok=True);t=time.perf_counter()
                    rec={'paper':source['code'],'paper_id':source['paper_id'],'source_sha256':source['sha256'],'code_fingerprint':code_fingerprint,'region':item['id'],'pdf_page':item['pdf_page'],'source_bbox_points':item['source_bbox_points'],'calls':[],'source_accuracy_verified':False,'analysis_ready':False}
                    if (dest/'record.json').exists():
                        previous=json.loads((dest/'record.json').read_text())
                        if previous.get('status')=='processed' and previous.get('code_fingerprint')==code_fingerprint and previous.get('source_sha256')==source['sha256'] and (dest/'candidate_table.html').exists():
                            retried+=int(any(c['kind']!='baseline' for c in previous.get('calls',[]) or previous.get('previous_calls',[])))
                            previous.update(reused=True,previous_calls=previous['calls'] or previous.get('previous_calls',[]),calls=[],wall_seconds=0);events.append(previous);save(OUT/'summary.json',summary);continue
                        # Preserve historical evidence when a source or code
                        # version changes. Old retry files must not leak into
                        # a fresh result directory.
                        backup=dest.with_name(dest.name+'_previous_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f'))
                        dest.rename(backup);dest.mkdir()
                    try:
                        g=infer(doc[item['pdf_page']-1],item['source_bbox_points'],item['orientation']['rotation_clockwise']);save(dest/'geometry.json',g)
                        raw,call=predict(item['crop_file'],dest/'baseline','baseline');rec['calls'].append(call)
                        before=check(raw,g);save(dest/'baseline_check.json',before)
                        corrected,structural_changes=repair_structure(raw,g)
                        corrected,changes=typography_guard(corrected,g);changes=structural_changes+changes;decision='baseline_with_evidence_repairs' if changes else 'baseline_preserved'
                        diagnostics=check(corrected,g)
                        needs_retry=retry_needed(diagnostics,g)
                        # Image-only tables get one independent high-resolution
                        # retry for comparison, but no unattended correction.
                        image_only=g['glyph_count']<20
                        if (needs_retry or image_only) and retried<summary['retry_region_budget']:
                            retried+=1;page=doc[item['pdf_page']-1];pix=page.get_pixmap(dpi=300,colorspace=pymupdf.csRGB,clip=pymupdf.Rect(item['source_bbox_points']),alpha=False)
                            hi=Image.frombytes('RGB',[pix.width,pix.height],pix.samples).rotate(-item['orientation']['rotation_clockwise'],expand=True);hi.save(dest/'retry_source300.png')
                            tiles,reason=make_tiles(dest/'retry_source300.png',g,dest/'tiles')
                            if not tiles:
                                alternative,call=predict(dest/'retry_source300.png',dest/'retry_full','retry_full');rec['calls'].append(call)
                                if g['geometry_reliable']:corrected,decision=choose(corrected,alternative,g)
                                else:decision='unresolved_source_preserve_baseline_and_retry'
                                save(dest/'retry_plan.json',{'method':reason,'fallback':'whole_region300','no_unattended_source_override':not g['geometry_reliable']})
                            else:
                                save(dest/'retry_plan.json',{'method':reason,'tiles':tiles});raws=[]
                                for i,tile in enumerate(tiles):
                                    alternative,call=predict(tile['file'],dest/f'retry_{i+1:02d}','retry_tile');rec['calls'].append(call);raws.append(alternative)
                                alternative,binding=assemble(tiles,raws,g);save(dest/'retry_binding.json',binding)
                                if alternative is not None:
                                    (dest/'retry_assembled.html').write_text(alternative,encoding='utf-8');corrected,decision=choose(corrected,alternative,g)
                                else:decision='tile_binding_unresolved_preserve_baseline'
                        elif needs_retry or image_only:decision='retry_budget_exhausted_preserve_baseline'
                        corrected,more=typography_guard(corrected,g);changes+=more
                        final=check(corrected,g);save(dest/'final_check.json',final);save(dest/'changes.json',changes)
                        (dest/'candidate_table.html').write_text(corrected,encoding='utf-8')
                        rec.update(status='processed',decision=decision,baseline_issues=before['issues'],final_issues=final['issues'],geometry_reliable=g['geometry_reliable'],before_agree=before['agree_cells'],before_compared=before['compared_cells'],after_agree=final['agree_cells'],after_compared=final['compared_cells'],typography_changes=len(changes),review_required=bool(final['issues']))
                    except Exception:rec.update(status='failed',error=traceback.format_exc());print(rec['error'],flush=True)
                    rec['wall_seconds']=time.perf_counter()-t;events.append(rec);save(dest/'record.json',rec);save(OUT/'summary.json',summary)
                    print('TABLE_DONE',source['code'],item['id'],rec['status'],round(rec['wall_seconds'],1),rec.get('decision'),flush=True)
            save(pdir/'paper_complete.json',{'status':'processed','tables':len(targets['targets']),'source_sha256':source['sha256'],'source_accuracy_verified':False})
        summary.update(status='complete' if all(e['status']=='processed' for e in events) else 'partial_failure',papers_processed=len(papers),retried_regions=retried)
    except Exception:
        summary.update(status='failed',error=traceback.format_exc());print(summary['error'],flush=True)
    finally:
        stop.set();summary.update(worker_wall_seconds=time.perf_counter()-start,finished_at=datetime.now(timezone.utc).isoformat(),baseline_predict_seconds=sum(c['predict_seconds'] for e in events for c in e['calls'] if c['kind']=='baseline'),retry_predict_seconds=sum(c['predict_seconds'] for e in events for c in e['calls'] if c['kind']!='baseline'))
        save(OUT/'summary.json',summary);save(OUT/'gpu_samples.json',samples)
        code=OUT/'execution_code';code.mkdir(exist_ok=True)
        for p in INPUT.glob('*.py'):shutil.copyfile(p,code/p.name)
        for name in ['session.json','install_done.json','model_download_done.json','install.log']:
            if (W/name).exists():shutil.copyfile(W/name,OUT/name)
        package=W/'results.zip'
        with zipfile.ZipFile(package,'w',zipfile.ZIP_DEFLATED) as z:
            for p in sorted(OUT.rglob('*')):
                if p.is_file() and p.suffix.lower() not in {'.png','.pdf','.jpg'}:z.write(p,p.relative_to(OUT).as_posix())
        save(W/'worker_done.json',{'status':summary['status'],'bytes':package.stat().st_size,'sha256':digest(package),'worker_wall_seconds':summary['worker_wall_seconds']})
        print('WORKER_DONE',json.dumps(json.loads((W/'worker_done.json').read_text())),flush=True)
if __name__=='__main__':main()
