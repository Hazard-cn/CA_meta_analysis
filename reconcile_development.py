"""Recheck saved outputs after general rule changes. No GPU or paper overrides."""
from pathlib import Path
import json,time,pymupdf,hashlib
from geometry import infer
from audit import check,choose,typography_guard
from tiling import assemble
from structure import repair_structure
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_general_v150_20261112';RAW=OUT/'raw_results';DEST=OUT/'iteration2';DEST.mkdir(exist_ok=True)
def save(p,x):p.write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8')
def main():
    start=time.perf_counter();summary=[]
    m=json.loads((OUT/'selection_manifest.json').read_text(encoding='utf-8'))
    for paper in m['selected']:
        targetfile=RAW/paper['code']/'targets.json'
        if not targetfile.exists():continue
        targets=json.loads(targetfile.read_text(encoding='utf-8'))
        with pymupdf.open(OUT/'input'/paper['pdf']) as d:
            for t in targets['targets']:
                old=RAW/paper['code']/t['id'];rawfile=old/'baseline/raw_table.html'
                if not (old/'record.json').exists() or not rawfile.exists():continue
                dest=DEST/paper['code']/t['id'];dest.mkdir(parents=True,exist_ok=True);started=time.perf_counter()
                g=infer(d[t['pdf_page']-1],t['source_bbox_points'],t['orientation']['rotation_clockwise']);save(dest/'geometry.json',g)
                raw=rawfile.read_text(encoding='utf-8');current,structural_changes=repair_structure(raw,g);current,changes=typography_guard(current,g);changes=structural_changes+changes;before=check(raw,g);attempts=[]
                candidates=[]
                for p in [old/'retry_full/raw_table.html',old/'retry_assembled.html']:
                    if p.exists():candidates.append((str(p.relative_to(RAW)),p.read_text(encoding='utf-8')))
                planfile=old/'retry_plan.json'
                if planfile.exists() and (old/'geometry.json').exists():
                    oldg=json.loads((old/'geometry.json').read_text(encoding='utf-8'));plan=json.loads(planfile.read_text(encoding='utf-8'))
                    identity=lambda v:[(c['row'],c['column'],c['text']) for c in v.get('cells',[])]
                    if plan.get('tiles') and identity(g)==identity(oldg):
                        paths=[old/f'retry_{i+1:02d}/raw_table.html' for i in range(len(plan['tiles']))]
                        if all(p.exists() for p in paths):
                            assembled,binding=assemble(plan['tiles'],[p.read_text(encoding='utf-8') for p in paths],g);save(dest/'retry_binding_rechecked.json',binding)
                            if assembled:candidates.append(('existing_tiles_rechecked',assembled))
                for name,text in candidates:
                    better,decision=choose(current,text,g);attempts.append({'candidate':name,'decision':decision});current=better
                current,more=typography_guard(current,g);changes+=more;final=check(current,g)
                (dest/'candidate_table.html').write_text(current,encoding='utf-8');save(dest/'baseline_check.json',before);save(dest/'final_check.json',final);save(dest/'changes.json',changes)
                previous=json.loads((old/'record.json').read_text());record={'paper':paper['code'],'paper_id':paper['paper_id'],'region':t['id'],'pdf_page':t['pdf_page'],'source_sha256':paper['sha256'],'geometry_reliable':g['geometry_reliable'],'previous_geometry_reliable':previous['geometry_reliable'],'baseline_issues':before['issues'],'final_issues':final['issues'],'before_agree':before['agree_cells'],'before_compared':before['compared_cells'],'after_agree':final['agree_cells'],'after_compared':final['compared_cells'],'attempts':attempts,'typography_changes':len(changes),'changed_from_baseline':current!=raw,'cpu_seconds':time.perf_counter()-started,'source_accuracy_verified':False,'analysis_ready':False};save(dest/'record.json',record);summary.append(record)
    save(DEST/'summary.json',{'role':'development_iteration2','tables':summary,'cpu_wall_seconds':time.perf_counter()-start,'fresh_gpu_calls':0,'source_accuracy_verified':False})
    print(json.dumps({'regions':len(summary),'geometry_reliable':sum(r['geometry_reliable'] for r in summary),'issue_free':sum(not r['final_issues'] for r in summary),'typo_changes':sum(r['typography_changes'] for r in summary),'retries_selected':sum(a['decision']=='retry_reduced_source_conflicts' for r in summary for a in r['attempts']),'seconds':time.perf_counter()-start}))
if __name__=='__main__':main()
