"""Create a local entry from the frozen v1.6 worker without changing predecessors."""
from pathlib import Path
import ast
CODE=Path(__file__).parent
def main():
    s=(CODE.parent/'general_v160/run_new10.py').read_text(encoding='utf-8')
    s=s.replace('Frozen ten-paper Colab pass.','Bounded local ten-paper pass.')
    s=s.replace("'/content/ocr_v160_new10'","str(Path(__file__).resolve().parents[1])")
    s=s.replace("INPUT=W/'input';OUT=W/'results'","INPUT=W/'input';OUT=W/'results'\nMODEL_ROOT=Path(os.environ['OCR_MODEL_ROOT'])\nMAX_PIXELS=int(os.environ.get('OCR_MAX_PIXELS','1284505'))")
    s=s.replace('from region_processing import process_region','from gpu_runtime import configure_gpu_dlls\nconfigure_gpu_dlls()\nfrom region_processing import process_region')
    old="assert len(manifest['selected'])==manifest['max_papers']==10 and not manifest['allow_full_corpus']"
    s=s.replace(old,old+"\n        requested=os.environ.get('OCR_PAPERS','all')\n        if requested!='all':\n            codes=set(requested.split(','));assert codes and codes.issubset({r['code'] for r in manifest['selected']})\n            manifest={**manifest,'selected':[r for r in manifest['selected'] if r['code'] in codes],'parent_sample_size':10}\n        summary['requested_papers']=[r['code'] for r in manifest['selected']]")
    s=s.replace(";assert 'L4' in gpu",";assert 'NVIDIA' in gpu")
    s=s.replace("str(W/'models')","str(MODEL_ROOT)")
    s=s.replace("str(W/'models/PaddleOCR-VL-1.6_infer')","str(MODEL_ROOT/'PaddleOCR-VL-1.6_infer')")
    s=s.replace("'dpi':200,'papers':papers","'dpi':200,'papers':papers,'code_fingerprint':fingerprint")
    s=s.replace("'scan_new10.py'","'scan_local.py'")
    s=s.replace("and (OUT/'scan_summary.json').exists()", "and (OUT/'scan_summary.json').exists() and all((OUT/p['code']/'targets.json').exists() for p in papers)")
    s=s.replace("text=True).strip()","text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).strip()")
    s=s.replace("text=True)\n                mem", "text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))\n                mem")
    s=s.replace("subprocess.run([sys.executable,str(INPUT/'scan_local.py'),str(OUT/'config.json')],check=True)","with (OUT/'scan.log').open('w',encoding='utf-8') as scan_log:\n                subprocess.run([sys.executable,str(INPUT/'scan_local.py'),str(OUT/'config.json')],check=True,stdout=scan_log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))")
    s=s.replace("summary['code_fingerprint']=fingerprint","fingerprint=hashlib.sha256((fingerprint+str(MAX_PIXELS)+str(MODEL_ROOT)).encode()).hexdigest()\n        summary['code_fingerprint']=fingerprint\n        summary.update(execution_target='local',max_pixels=MAX_PIXELS)")
    s=s.replace('max_pixels=1284505','max_pixels=MAX_PIXELS')
    s=s.replace("cached.get('output_sha256')==digest(raw_path):","cached.get('output_sha256')==digest(raw_path):")
    s=s.replace("paddle.device.cuda.synchronize()","paddle.device.synchronize()")
    s=s.replace("rec['wall_seconds']=time.perf_counter()-t;events.append(rec);", "rec['wall_seconds']=time.perf_counter()-t;events.append(rec);")
    needle="print('REGION_DONE',source['code'],item['id'],rec['status'],round(rec['wall_seconds'],1),flush=True)"
    s=s.replace(needle,needle+"\n                    if rec['status']=='failed':raise RuntimeError('Stop local run after region failure; preserve all evidence')\n                    paddle.device.cuda.empty_cache()")
    # Report process failure to the supervising launcher after persisting the archive.
    s=s.replace("if __name__=='__main__':main()", "if __name__=='__main__':\n    main()\n    sys.exit(0 if json.loads((W/'worker_done.json').read_text())['status']=='complete' else 1)")
    ast.parse(s);(CODE/'run_local.py').write_text(s,encoding='utf-8')
    print('Local entry generated')
if __name__=='__main__':main()
