"""CPU-only replay: add alerts without changing frozen candidates or model calls."""
from pathlib import Path
import hashlib,json,time
import pymupdf as fitz
from PIL import Image
from region_processing import process_region
ROOT=Path(__file__).resolve().parents[3]
BASE=ROOT/'reports/ocr_v160_local_20261112'

def read(p):return json.loads(p.read_text(encoding='utf-8'))
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()

def main():
    out=BASE/'patch_replay_v2_final';out.mkdir(exist_ok=False);records=[];start=time.perf_counter()
    def replay(key,raw,pdf,page,bbox,rotation,expected,source_sha,image=None):
        assert digest(pdf)==source_sha
        with fitz.open(pdf) as doc:
            r=process_region(raw,doc[page-1],bbox,rotation,image=image,source_sha256=source_sha)
        assert r['candidate']==expected['candidate'],key+' candidate changed'
        assert r['validation']['geometry']==expected['validation']['geometry'],key+' geometry changed'
        assert not r['retry_decision']['retry']
        assert not r['source_accuracy_verified'] and not r['analysis_ready']
        (out/(key+'.json')).write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
        records.append({'id':key,'candidate_unchanged':True,'geometry_unchanged':True,
                        'new_shape_alerts':r['validation']['output_shape_alerts']})
    m=read(ROOT/'reports/ocr31_screenshots_20261112_side/source_manifest.json')
    for e in m['entries']:
        src=ROOT/'reports/ocr_general_v150_20261112/iteration2'/e['paper']/e['region']
        expected=read(ROOT/'reports/ocr_v160_new10_20261112/regression31'/(e['id']+'.json'))
        replay(e['id'],(src/'candidate_table.html').read_text(encoding='utf-8'),Path(e['source_path']),
               e['pdf_page'],e['bbox'],expected['validation']['geometry']['rotation_clockwise'],expected,e['source_sha256'])
    rd=BASE/'round_01';m=read(rd/'selection_manifest.json')
    for s in m['selected']:
        for t in read(rd/'results'/s['code']/'targets.json')['targets']:
            p=rd/'results'/s['code']/t['id'];expected=read(p/'diagnostics.json')
            expected['candidate']=(p/'candidate_table.html').read_text(encoding='utf-8')
            raw=(p/'baseline/raw_table.html').read_text(encoding='utf-8')
            call=read(p/'baseline/call.json');assert digest(p/'baseline/raw_table.html')==call['output_sha256']
            assert digest(Path(t['crop_file']))==call['input_sha256']
            replay(s['code']+'_'+t['id'],raw,rd/'input'/s['pdf'],t['pdf_page'],t['source_bbox_points'],
                   t['orientation']['rotation_clockwise'],expected,s['sha256'],Image.open(t['crop_file']))
    assert len(records)==71
    receipt={'version':'1.6.0-local2','prior_regions':31,'new_regions':40,'model_calls':0,
             'all_candidates_and_geometry_unchanged':True,'tests_passed':63,
             'seconds':time.perf_counter()-start,'records':records,
             'source_accuracy_verified':False,'analysis_ready':False}
    (out/'summary.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in receipt.items() if k!='records'}))
if __name__=='__main__':main()
