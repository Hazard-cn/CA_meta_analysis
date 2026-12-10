"""Only run the allowlisted six regions, split into 18 image tiles.

The worker never reads source_grid.json or corrected answers. It preserves raw
output even when the independently supplied geometry rejects its structure.
"""
import os
os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True')
os.environ.setdefault('PADDLE_PDX_MODEL_SOURCE','BOS')
from pathlib import Path
import hashlib,json,time,subprocess,traceback,zipfile,threading,sys,shutil,re
from datetime import datetime,timezone

W=Path('/content/ocr6_v141')
OUTPUT_NAME=os.environ.get('OCR6_OUTPUT_NAME','results')
assert re.fullmatch(r'(?:results|retry_[0-9]{2})',OUTPUT_NAME)
INPUT=W/('retry_input' if OUTPUT_NAME!='results' else 'input');OUT=W/OUTPUT_NAME
OUT.mkdir(exist_ok=False)
(OUT/'execution_code').mkdir()
shutil.copyfile(Path(__file__),OUT/'execution_code/run_region_ocr.py')
for name in ['run_vl_tables.py','benchmark_support.py']:
    shutil.copyfile(W/'input'/name,OUT/'execution_code'/name)
started=time.perf_counter();events=[];resources=[];stop=threading.Event()
def save(p,x):Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8')
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def sample():
    while not stop.wait(2):
        try:
            s=subprocess.check_output(['nvidia-smi','--query-gpu=memory.used,utilization.gpu','--format=csv,noheader,nounits'],text=True)
            mem,util=map(float,s.strip().split(','));resources.append({'elapsed_seconds':time.perf_counter()-started,'memory_mib':mem,'gpu_util_percent':util})
        except Exception:pass
threading.Thread(target=sample,daemon=True).start()
summary={'status':'started','version':'1.4.1-region-repair','scope':'six_regions_only','source_accuracy_verified':False,'analysis_ready':False,'tiles':events}
try:
    manifest=json.loads((INPUT/'manifest.json').read_text(encoding='utf-8'))
    allowed={'A5922_p03_table_01','A7079_p03_table_01','A7118_p06_table_01','A5784_p05_table_01','A5922_p08_table_01','A5922_p08_table_02'}
    assert {r['key'] for r in manifest['regions']}==allowed and len(manifest['regions'])==6
    assert sum(len(r['tiles']) for r in manifest['regions'])==18
    requested=set(json.loads(os.environ.get('OCR6_TILE_ALLOWLIST','[]')))
    all_tiles={t['file'] for r in manifest['regions'] for t in r['tiles']}
    assert requested.issubset(all_tiles)
    if OUTPUT_NAME!='results':assert requested,'A retry must explicitly select its tiles'
    summary['requested_tiles']=sorted(requested) if requested else sorted(all_tiles)
    save(OUT/'input_manifest.json',manifest)
    gpu=subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total','--format=csv,noheader'],text=True).strip()
    assert 'L4' in gpu,gpu
    import importlib.metadata as md
    versions={p:md.version(p) for p in ['paddleocr','paddlex','paddlepaddle-gpu','pymupdf']}
    assert versions['paddleocr']=='3.7.0' and versions['paddlex']=='3.7.2' and versions['paddlepaddle-gpu']=='3.3.0'
    import run_vl_tables as engine
    engine.MODEL_ASSETS=[v for v in engine.MODEL_ASSETS if v[0]=='PaddleOCR-VL-1.6_infer']
    model_root=W/'models';t=time.perf_counter();assets=engine.prepare_models(model_root)
    summary.update(gpu=gpu,versions=versions,python=sys.version,models=assets,model_download_seconds=time.perf_counter()-t)
    import paddle,paddlex,yaml
    summary['paddle_cuda_build']=paddle.version.cuda()
    from paddleocr import PaddleOCRVL
    from benchmark_support import model_precision
    cfg=yaml.safe_load((Path(paddlex.__file__).parent/'configs/pipelines/PaddleOCR-VL-1.6.yaml').read_text())
    cfg.update(batch_size=1,use_queues=False,use_layout_detection=False,use_chart_recognition=False,use_seal_recognition=False,use_ocr_for_image_block=False,markdown_ignore_labels=[])
    cfg['SubModules']['VLRecognition'].update(batch_size=1,model_dir=str(model_root/'PaddleOCR-VL-1.6_infer'))
    (OUT/'effective_pipeline.yaml').write_text(yaml.safe_dump(cfg,sort_keys=False))
    t=time.perf_counter()
    model=PaddleOCRVL(pipeline_version='v1.6',device='gpu:0',use_doc_orientation_classify=False,use_doc_unwarping=False,use_layout_detection=False,use_chart_recognition=False,use_queues=False,paddlex_config=cfg)
    summary.update(model_load_seconds=time.perf_counter()-t,precision=model_precision(model))
    for region in manifest['regions']:
        for tile in region['tiles']:
            if requested and tile['file'] not in requested:continue
            image=INPUT/tile['file'];assert digest(image)==tile['sha256']
            dest=OUT/region['key']/image.stem;dest.mkdir(parents=True)
            if requested:shutil.copyfile(image,dest/'retry_input.png')
            rec={'region':region['key'],'tile':image.stem,'input_sha256':tile['sha256'],'expected_rows':tile['expected_rows'],'expected_columns':tile['expected_columns'],'global_rows':tile['global_rows'],'global_columns':tile['global_columns']}
            try:
                t=time.perf_counter()
                result=list(model.predict(str(image),use_layout_detection=False,prompt_label='table',use_chart_recognition=False,max_pixels=1284505,max_new_tokens=4096))[0]
                paddle.device.cuda.synchronize();rec['predict_seconds']=time.perf_counter()-t
                result.save_to_json(str(dest/'raw_result.json'));result.save_to_markdown(str(dest/'raw_result.md'))
                data=json.loads((dest/'raw_result.json').read_text())
                raw='\n'.join(b['block_content'] for b in data['parsing_res_list'])
                (dest/'raw_table.html').write_text(raw,encoding='utf-8')
                maps=engine.export_cells(raw,dest,'raw_table')
                shape_ok=len(maps)==1 and maps[0]['rows']==tile['expected_rows'] and maps[0]['columns']==tile['expected_columns']
                rec.update(status='predicted',structure_status='shape_matches_reference' if shape_ok else 'review_required_shape_mismatch',observed_shapes=[[m['rows'],m['columns']] for m in maps],raw_sha256=digest(dest/'raw_table.html'))
            except Exception:rec.update(status='failed',error=traceback.format_exc())
            events.append(rec);save(dest/'timing_and_shape.json',rec);save(OUT/'summary.json',summary)
            print(json.dumps(rec,ensure_ascii=False),flush=True)
    summary['status']='complete' if all(r['status']=='predicted' for r in events) else 'partial_failure'
except Exception:
    summary.update(status='failed',error=traceback.format_exc());print(summary['error'],flush=True)
finally:
    stop.set();summary.update(worker_wall_seconds=time.perf_counter()-started,sum_predict_seconds=sum(r.get('predict_seconds',0) for r in events),finished_at=datetime.now(timezone.utc).isoformat(),resource_peak_mib=max((r['memory_mib'] for r in resources),default=None))
    save(OUT/'summary.json',summary);save(OUT/'gpu_samples.json',resources)
    save(OUT/'session.json',json.loads((W/'session.json').read_text()))
    if (W/'install_done.json').exists():save(OUT/'install_done.json',json.loads((W/'install_done.json').read_text()))
    for name in ['install.log','model_download_done.json','prefetch.log']:
        if (W/name).exists():shutil.copyfile(W/name,OUT/name)
    package=W/('ocr6_raw_results.zip' if OUTPUT_NAME=='results' else 'ocr6_'+OUTPUT_NAME+'.zip')
    with zipfile.ZipFile(package,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for p in sorted(OUT.rglob('*')):
            if p.is_file():z.write(p,p.relative_to(OUT).as_posix())
    done=W/('worker_done.json' if OUTPUT_NAME=='results' else OUTPUT_NAME+'_done.json')
    save(done,{'status':summary['status'],'sha256':digest(package),'bytes':package.stat().st_size,'worker_wall_seconds':summary['worker_wall_seconds'],'sum_predict_seconds':summary['sum_predict_seconds']})
    print('WORKER_DONE',json.dumps(json.loads(done.read_text())),flush=True)
