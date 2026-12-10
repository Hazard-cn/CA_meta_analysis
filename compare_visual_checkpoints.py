"""Compare independently transcribed image checkpoints; never feeds OCR."""
from pathlib import Path
from decimal import Decimal,InvalidOperation
import json,re,collections
from bs4 import BeautifulSoup
from audit import parse,canonical
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_general_v150_20261112'
def equivalent(a,b):
    a,b=canonical(a),canonical(b)
    if a==b:return 'exact_text'
    # Keep signs, units, letters and operators; permit only decimal formatting.
    def signature(s):
        chunks=re.split(r'([+-]?\d+(?:\.\d+)?)',s)
        return [str(Decimal(v).normalize()) if i%2 else v for i,v in enumerate(chunks)]
    try:
        if signature(a)==signature(b):return 'numeric_format_equivalent'
    except InvalidOperation:pass
    return 'mismatch'
def rows(raw):
    result=[]
    for table in BeautifulSoup(raw,'html.parser').find_all('table'):
        p=parse(str(table))
        for r in range(p['rows']):
            anchors=['']*p['columns'];context=['']*p['columns']
            for c in range(p['columns']):
                value=p['occupied'].get((r,c))
                if value:
                    context[c]=canonical(value['html'])
                    if value['row']==r and value['column']==c:anchors[c]=value['html']
            result.append({'anchors':anchors,'context':context})
    return result
def main():
    refs=[]
    for p in sorted(OUT.glob('visual_reference*.json')):refs+=json.loads(p.read_text(encoding='utf-8'))['checks']
    output=[]
    for ref in refs:
        record={**ref,'source_visual_read':True,'comparisons':{}}
        for phase,rel in [('baseline',Path('raw_results')/ref['paper']/ref['region']/'baseline/raw_table.html'),('iteration2',Path('iteration2')/ref['paper']/ref['region']/'candidate_table.html')]:
            path=OUT/rel
            if not path.exists():record['comparisons'][phase]={'status':'not_available'};continue
            data=rows(path.read_text(encoding='utf-8'));parts=ref['row_label'].split(';');label=canonical(parts[-1]);wanted=canonical(parts[0]) if len(parts)>1 else None
            same=[r for r in refs if r['paper']==ref['paper'] and r['region']==ref['region'] and ';' in r['row_label']]
            contexts={canonical(r['row_label'].split(';')[0]) for r in same}|{canonical(v) for v in ref.get('section_labels',[])};active=None;found=[]
            for i,row in enumerate(data):
                if wanted and wanted.isdigit():active=row['context'][0] if row['context'] else None
                else:
                    for context in contexts:
                        if any(v==context or v.startswith(context+'IWM') or (context.endswith('cm') and v.startswith(context)) for v in row['context']):active=context
                labels=[canonical(v) for v in row['anchors']]
                match=any(v==label or (len(label)>0 and v.startswith(label+'(')) for v in labels)
                if ref['row_label']=='single data row':match=i==len(data)-1
                if match and (wanted is None or active==wanted):found.append((i,row))
            if len(found)!=1:
                record['comparisons'][phase]={'status':'row_not_found' if not found else 'multiple_rows_require_review','candidate_count':len(found)};continue
            i,row=found[0];i+=ref.get('value_row_offset',0);row=data[i];expected=ref['expected']
            indices=ref.get('column_indices')
            if indices is None and ref.get('columns')=='Unit':indices=[2]
            actual=[row['anchors'][j] if j<len(row['anchors']) else '' for j in indices] if indices else row['anchors'][-len(expected):]
            comparison=[{'expected':e,'observed':a,'status':equivalent(e,a)} for e,a in zip(expected,actual)]
            record['comparisons'][phase]={'status':'match' if all(c['status']!='mismatch' for c in comparison) else 'difference_requires_visual_adjudication','ocr_row':i,'cells':comparison}
        output.append(record)
    (OUT/'visual_checkpoint_comparison.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({phase:dict(collections.Counter(r['comparisons'][phase]['status'] for r in output)) for phase in ['baseline','iteration2']}))
if __name__=='__main__':main()
