from pathlib import Path
import json,sys,hashlib,time,importlib.util,os
import pymupdf as fitz
from PIL import Image
from region_processing import process_region
ROOT=Path(__file__).resolve().parents[3]
OUT=Path(os.environ.get('OCR_DEV_OUT',str(ROOT/'reports/ocr_v180_development_20261112')))
def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def save(p,d):p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(d,ensure_ascii=False,indent=2),encoding='utf-8')
def ten():
 old=ROOT/'reports/ocr_v170_disagreement10_20261112';m=read(old/'selection.json');ref=read(old/'codex_source_reference.json')['tables']
 spec=importlib.util.spec_from_file_location('source_compare',old/'compare_source.py');mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
 records=[]
 for r in m['rows']:
  for kind,path in [('historical',old/r['directory']/'old_raw.html'),('fresh_v170',old/r['directory']/'fresh_v170/raw_table.html')]:
   dest=OUT/'regression10'/kind/r['code'];dest.mkdir(parents=True,exist_ok=True)
   assert sha(r['pdf'])==r['source_sha256'];raw=path.read_text(encoding='utf-8')
   with fitz.open(r['pdf']) as doc:result=process_region(raw,doc[r['pdf_page']-1],r['bbox'],r['rotation_clockwise'],image=Image.open(old/r['directory']/'source.png'),source_sha256=r['source_sha256'])
   (dest/'candidate.html').write_text(result.pop('candidate'),encoding='utf-8');save(dest/'diagnostics.json',result)
   evaluation=mod.evaluate(dest/'candidate.html',ref[r['code']]);save(dest/'source_comparison.json',evaluation)
   rec={'code':r['code'],'input':kind,'mismatched_cells':evaluation['mismatched_cells'],'changed_rows':len(result['changes']),
    'change_kinds':[x['change_kind'] for x in result['changes']],'issues':evaluation['issues'],
    'header_rebuilt':bool(result['native_recovery']['header_paths']),'native_abstentions':result['native_recovery']['abstentions']}
   records.append(rec);print(r['code'],kind,'mismatches',rec['mismatched_cells'],'changes',rec['change_kinds'],flush=True)
 save(OUT/'regression10/summary.json',records)
def previous():
 records=[];old95=ROOT/'reports/ocr_three_model_development_20261112'
 # The 434-table corpus includes local10/local30; old31 uses its frozen regression inputs.
 papers={x['key']:x for x in read(old95/'corpus.json')['papers']}
 cases=[]
 for r in read(old95/'regions.json'):
  if r['kind']!='table':continue
  p=papers[r['paper_key']]
  cases.append({'id':r['id'],'raw':r['raw_ocr_path'],'pdf':p['pdf'],'page':r['pdf_page'],'bbox':r['bbox'],'rotation':r['rotation_clockwise'],
    'sha':r['source_sha256'],'image':r['image'],'expected':old95/'v170_outputs'/r['id']/'candidate_table.html'})
 for e in read(ROOT/'reports/ocr31_screenshots_20261112_side/source_manifest.json')['entries']:
  expected=read(ROOT/'reports/ocr_v160_new10_20261112/regression31'/(e['id']+'.json'))
  cases.append({'id':'old31_'+e['id'],'raw':ROOT/'reports/ocr_general_v150_20261112/iteration2'/e['paper']/e['region']/'candidate_table.html',
   'pdf':e['source_path'],'page':e['pdf_page'],'bbox':e['bbox'],'rotation':expected['validation']['geometry']['rotation_clockwise'],'sha':e['source_sha256'],
   'expected_text':expected['candidate']})
 for i,c in enumerate(cases,1):
  raw=Path(c['raw']).read_text(encoding='utf-8');assert sha(c['pdf'])==c['sha']
  with fitz.open(c['pdf']) as doc:r=process_region(raw,doc[c['page']-1],c['bbox'],c['rotation'],image=Image.open(c['image']) if c.get('image') else None,source_sha256=c['sha'])
  candidate=r.pop('candidate');dest=OUT/'previous_replay'/c['id'];dest.mkdir(parents=True,exist_ok=True)
  (dest/'candidate.html').write_text(candidate,encoding='utf-8');save(dest/'diagnostics.json',r)
  expected=c['expected_text'] if 'expected_text' in c else Path(c['expected']).read_text(encoding='utf-8')
  rec={'id':c['id'],'candidate_changed':candidate!=expected,'changes':r['changes'],'native_recovery':r['native_recovery'],
       'source_accuracy_verified':False,'analysis_ready':False}
  records.append(rec)
  if i%25==0:print('PREVIOUS_REPLAY',i,len(cases),flush=True)
 save(OUT/'previous_replay/summary.json',{'regions':len(cases),'changed_regions':sum(r['candidate_changed'] for r in records),'records':records})
if __name__=='__main__':
 OUT.mkdir(exist_ok=True)
 if '--previous' in sys.argv:previous()
 else:ten()
