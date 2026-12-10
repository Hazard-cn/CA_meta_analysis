"""Replay the frozen 31 prior regions, preserving the original OCR strings."""
from pathlib import Path
from collections import Counter
import hashlib,json,time
import pymupdf as fitz
from PIL import Image
from geometry import collect_glyphs,make_rows
from region_processing import process_region
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_v160_new10_20261112'
def main():
    start=time.perf_counter();dest=OUT/'regression31';dest.mkdir(exist_ok=False)
    m=json.loads((ROOT/'reports/ocr31_screenshots_20261112_side/source_manifest.json').read_text(encoding='utf-8'))
    records=[];hashes={}
    for folder in ['tools/ocr20_workflow/general_v150','reports/ocr_make_rows_fix_20261112/code','reports/ocr31_rule_review_20261112_side/code']:
        for p in (ROOT/folder).glob('*.py'):hashes[str(p)]=hashlib.sha256(p.read_bytes()).hexdigest()
    for e in m['entries']:
        pdf=Path(e['source_path']);assert hashlib.sha256(pdf.read_bytes()).hexdigest()==e['source_sha256']
        src=ROOT/'reports/ocr_general_v150_20261112/iteration2'/e['paper']/e['region']
        p=src/'candidate_table.html';hashes[str(p)]=hashlib.sha256(p.read_bytes()).hexdigest()
        old=json.loads((src/'geometry.json').read_text());raw=p.read_text(encoding='utf-8')
        with fitz.open(pdf) as doc:
            page=doc[e['pdf_page']-1];chars,_,_,_=collect_glyphs(page,e['bbox'],old['rotation_clockwise'])
            rows,unbound=make_rows(chars)
            assert len(chars)==sum(len(r['chars']) for r in rows)+unbound
            assert len({id(c) for r in rows for c in r['chars']})==len(chars)-unbound
            r=process_region(raw,page,e['bbox'],old['rotation_clockwise'],source_sha256=e['source_sha256'])
        (dest/(e['id']+'.json')).write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
        assert not r['retry_decision']['retry']
        records.append({'id':e['id'],'glyphs':len(chars),'unbound':unbound,'geometry_reliable':r['validation']['geometry']['geometry_reliable'],
                        'route':r['validation']['validation_route'],'changes':len(r['changes']),'numeric_conflicts':len(r['validation']['suspected_content_conflicts'])})
    assert len(records)==31
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in hashes.items())
    (OUT/'preserved_inputs_sha256.json').write_text(json.dumps(hashes,indent=2),encoding='utf-8')
    s={'regions':31,'records':records,'seconds':time.perf_counter()-start,'input_hashes_unchanged':True,
       'routes':dict(Counter(r['route'] for r in records)),'total_unbound_glyphs':sum(r['unbound'] for r in records),
       'source_accuracy_verified':False,'analysis_ready':False}
    (dest/'summary.json').write_text(json.dumps(s,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps({k:v for k,v in s.items() if k!='records'}))
if __name__=='__main__':main()
