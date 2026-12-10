"""Regenerate source crops and export reviewable, provenance-bound cell records."""
from pathlib import Path
import json,csv,hashlib,html,re
import pymupdf
from PIL import Image
from audit import parse,canonical
from bs4 import BeautifulSoup
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_general_v150_20261112';RAW=OUT/'raw_results';REVIEW=OUT/'review';REVIEW.mkdir(exist_ok=True)
def main():
    selected=json.loads((OUT/'selection_manifest.json').read_text(encoding='utf-8'))['selected'];pending=[];index=[]
    for record in selected:
        pdir=RAW/record['code'];targetfile=pdir/'targets.json'
        if not targetfile.exists():continue
        m=json.loads(targetfile.read_text(encoding='utf-8'));pdf=OUT/'input'/record['pdf']
        assert hashlib.sha256(pdf.read_bytes()).hexdigest()==record['sha256']
        for q in m.get('native_text_quality',[]):
            if q['external_ocr_pending']:pending.append({'paper':record['code'],'paper_id':record['paper_id'],'source_sha256':record['sha256'],**q})
        with pymupdf.open(pdf) as doc:
            for t in m['targets']:
                src=pdir/t['id'];dest=REVIEW/(record['code']+'_'+t['id']);dest.mkdir(exist_ok=True)
                pix=doc[t['pdf_page']-1].get_pixmap(dpi=250,clip=pymupdf.Rect(t['source_bbox_points']),alpha=False)
                im=Image.frombytes('RGB',(pix.width,pix.height),pix.samples).rotate(-t['orientation']['rotation_clockwise'],expand=True);im.save(dest/'source.png')
                optimized=OUT/'iteration2'/record['code']/t['id']
                candidate=optimized/'candidate_table.html' if (optimized/'candidate_table.html').exists() else src/'candidate_table.html'
                if not candidate.exists():continue
                text=candidate.read_text(encoding='utf-8');check=json.loads((candidate.parent/'final_check.json').read_text(encoding='utf-8'));base=(src/'baseline/raw_table.html').read_text(encoding='utf-8')
                try:parsed=parse(text)
                except Exception:parsed={'cells':[],'rows':0,'columns':0}
                cells=[]
                for c in parsed['cells']:
                    markup=BeautifulSoup(c['html'],'html.parser');annotations=[]
                    for node in markup.find_all(['sup','sub']):
                        value=node.get_text();kind=node.name;annotations.append({'kind':kind,'text':value,'semantic_role':'unclassified'});node.replace_with(('^' if kind=='sup' else '_')+'{'+value+'}')
                    literal=markup.get_text(' ',strip=True)
                    cells.append({**c,'ocr_literal':literal,'annotations':annotations,'numeric_value':None,'paper_id':record['paper_id'],'source_sha256':record['sha256'],'pdf_page':t['pdf_page'],'table_region':t['id'],'table_bbox_pdf':t['source_bbox_points'],'automatic_positional_binding':check['positional_binding'],'review_status':'pending','source_accuracy_verified':False,'analysis_ready':False})
                (dest/'candidate_cells.json').write_text(json.dumps(cells,ensure_ascii=False,indent=2),encoding='utf-8')
                with (dest/'candidate_cells.csv').open('w',newline='',encoding='utf-8-sig') as f:
                    w=csv.DictWriter(f,fieldnames=['row','column','rowspan','colspan','ocr_literal','html','review_status']);w.writeheader();w.writerows({k:c[k] for k in w.fieldnames} for c in cells)
                title=record['code']+' '+t['id'];style='body{font:16px system-ui;margin:24px;color:#18283a}img{max-width:100%}table{border-collapse:collapse;margin:12px 0}td,th{border:1px solid #aab8c7;padding:5px}section{overflow:auto}pre{white-space:pre-wrap} .pair{display:grid;grid-template-columns:1fr 1fr;gap:24px}'
                page=f'<!doctype html><meta charset="utf-8"><title>{title}</title><style>{style}</style><h1>{title}</h1><p>{html.escape(record["name"])}；PDF第{t["pdf_page"]}页。自动匹配不等于原文准确；人工核对另列。</p><img src="source.png"><div class="pair"><section><h2>原始OCR</h2>{base}</section><section><h2>候选结果</h2>{text}</section></div><h2>自动检查</h2><pre>{html.escape(json.dumps(check,ensure_ascii=False,indent=2))}</pre>'
                (dest/'review.html').write_text(page,encoding='utf-8');index.append({'paper':record['code'],'region':t['id'],'name':record['name'],'page':t['pdf_page'],'path':dest.name+'/review.html','issues':check['issues'],'shape':[parsed['rows'],parsed['columns']]})
    (REVIEW/'index.json').write_text(json.dumps(index,ensure_ascii=False,indent=2),encoding='utf-8')
    (OUT/'external_ocr_pending_dev20.json').write_text(json.dumps({'scope':'dev20_only','pages':pending},ensure_ascii=False,indent=2),encoding='utf-8')
    (REVIEW/'index.html').write_text('<!doctype html><meta charset="utf-8"><h1>20篇开发集逐表复核</h1>'+''.join(f'<p><a href="{r["path"]}">{r["paper"]} {r["region"]}</a> PDF第{r["page"]}页；{html.escape(", ".join(r["issues"]))}</p>' for r in index),encoding='utf-8')
    print(json.dumps({'tables':len(index),'pending_pages':len(pending)}))
if __name__=='__main__':main()
