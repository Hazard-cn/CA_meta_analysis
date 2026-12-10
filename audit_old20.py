"""Regression diagnostics on old outputs; not independent performance evidence."""
from pathlib import Path
import json,collections,time
import pymupdf
from geometry import infer
from audit import check
ROOT=Path(__file__).resolve().parents[3];OLD=ROOT/'reports/ocr20_L4_review_20261111/extracted';OUT=ROOT/'reports/ocr_general_v150_20261112';rows=[]
for f in OLD.glob('*/targets.json'):
    m=json.loads(f.read_text(encoding='utf-8'))
    with pymupdf.open(f.parent/'source.pdf') as doc:
        for t in m['targets']:
            raw=f.parent/t['id']/'raw_table.html'
            if not raw.exists():continue
            g=infer(doc[t['pdf_page']-1],t['source_bbox_points'],t['orientation']['rotation_clockwise']);c=check(raw.read_text(encoding='utf-8'),g)
            rows.append({'paper':f.parent.name,'region':t['id'],'geometry_reliable':g['geometry_reliable'],'geometry_reasons':g['reasons'],'inferred_shape':[g.get('rows'),g.get('columns')],'check':c})
(OUT/'old20_generic_diagnostics.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'regions':len(rows),'geometry_reliable':sum(r['geometry_reliable'] for r in rows),'bound':sum(r['check']['positional_binding'] for r in rows),'reasons':dict(collections.Counter(v for r in rows for v in r['geometry_reasons']))}))
