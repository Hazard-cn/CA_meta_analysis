from pathlib import Path
import json,time
import pymupdf
from geometry import infer
ROOT=Path(__file__).resolve().parents[3];BASE=ROOT/'reports/ocr_v160_local_20261112'
def main():
    manifest=json.loads((ROOT/'reports/ocr31_screenshots_20261112_side/source_manifest.json').read_text(encoding='utf-8'))
    results=[];start=time.perf_counter()
    for e in manifest['entries']:
        expected=json.loads((ROOT/'reports/ocr_v160_new10_20261112/regression31'/(e['id']+'.json')).read_text(encoding='utf-8'))['validation']['geometry']
        with pymupdf.open(e['source_path']) as doc:
            actual=infer(doc[e['pdf_page']-1],e['bbox'],expected['rotation_clockwise'])
        results.append({'id':e['id'],'exact_match':actual==expected})
    out={'pymupdf':pymupdf.VersionBind,'regions':len(results),'all_geometry_exactly_match':all(r['exact_match'] for r in results),'results':results,'seconds':time.perf_counter()-start}
    (BASE/'checks/local31_parity.json').write_text(json.dumps(out,indent=2))
    print(json.dumps({k:v for k,v in out.items() if k!='results'}));assert out['all_geometry_exactly_match']
if __name__=='__main__':main()
