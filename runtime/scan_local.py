"""Scan only uncached PDFs; detector and VL model live in separate processes."""
from pathlib import Path
import json,sys,os,hashlib
os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True')
import pymupdf as fitz
from gpu_runtime import configure_gpu_dlls
configure_gpu_dlls()
import run_vl_tables as engine
from crop_evidence import crop_table
engine.crop_table=crop_table
def main():
    config=json.load(open(sys.argv[1],encoding='utf-8'));out=Path(config['run_dir']);todo=[];records=[]
    for source in config['papers']:
        path=out/source['code']/'targets.json';reuse=False
        if path.exists():
            m=json.loads(path.read_text(encoding='utf-8'))
            with fitz.open(source['pdf']) as doc:pages=len(doc)
            reuse=m.get('source_sha256')==source['sha256'] and m.get('dpi')==config['dpi'] and len(m.get('pages',[]))==pages and m.get('local_scan_fingerprint')==config['code_fingerprint']
            reuse=reuse and all(Path(t['crop_file']).exists() for t in m.get('targets',[]))
        if not reuse:todo.append(source)
        records.append({'paper':source['code'],'reused':reuse})
    if todo:engine.scan({**config,'papers':todo})
    for source,rec in zip(config['papers'],records):
        path=out/source['code']/'targets.json';m=json.loads(path.read_text(encoding='utf-8'))
        m['local_scan_fingerprint']=config['code_fingerprint'];path.write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8')
        rec.update(targets=len(m['targets']),pages=len(m['pages']))
        from region_review import enrich_manifest
        enrich_manifest(path, source['pdf'])
    (out/'scan_summary.json').write_text(json.dumps({'papers':records,'newly_scanned_papers':len(todo)},indent=2),encoding='utf-8')
if __name__=='__main__':main()
