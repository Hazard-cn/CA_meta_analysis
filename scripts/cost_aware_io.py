"""Local source indexing, coordinate table grids and compact full-validation reports.

These helpers never certify scientific accuracy or infer treatment membership.
All OCR/text-layer output is provisional until checked against rendered pages.
"""
from __future__ import annotations
import argparse, csv, hashlib, json, re, time
from collections import defaultdict
from pathlib import Path
from datetime import datetime, timezone
from prepare_pdf import sha256

PACKAGE = Path(__file__).resolve().parents[1]

def dump_new(path, data):
    with Path(path).open('x', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write('\n')

def index_source(pdf, output):
    import fitz
    started = time.monotonic()
    pdf, output = Path(pdf).resolve(strict=True), Path(output).resolve()
    if output.exists():
        raise FileExistsError(output)
    output.mkdir(parents=True)
    digest = sha256(pdf)
    pages = []
    with fitz.open(pdf) as doc:
        for number, page in enumerate(doc, 1):
            words = []
            for i, w in enumerate(page.get_text('words', sort=True)):
                words.append({'id':f'p{number:04d}w{i:05d}', 'page':number,
                              'bbox':[round(float(x), 3) for x in w[:4]],
                              'raw':w[4], 'block':w[5], 'line':w[6], 'word':w[7]})
            data = {'page':number, 'source_pdf_sha256':digest,
                    'width':page.rect.width, 'height':page.rect.height,
                    'words':words, 'text_layer_is_not_verified':True}
            dump_new(output/f'page_{number:04d}_words.json',data)
            text = page.get_text('text', sort=True)
            (output/f'page_{number:04d}_text.txt').write_text(text,encoding='utf-8')
            pages.append({'page':number,'words':len(words),'text_characters':len(text),
                          'table_labels':re.findall(r'(?m)^Table\s+\d+\b',text),
                          'figure_labels':re.findall(r'(?m)^Fig\.?\s*\d+\b',text),
                          'words_sha256':sha256(output/f'page_{number:04d}_words.json'),
                          'text_sha256':sha256(output/f'page_{number:04d}_text.txt')})
    if sha256(pdf) != digest:
        raise ValueError('Source changed during indexing')
    result={'pdf':str(pdf),'source_pdf_sha256':digest,'pages':pages,
            'created_at_utc':datetime.now(timezone.utc).isoformat(),
            'duration_seconds':time.monotonic()-started,'model_tokens':0,
            'source_accuracy_verified':False}
    dump_new(output/'index.json',result)
    return result

def grid_from_words(page, bbox, columns, tolerance=2.0):
    """Use user-confirmed column boundaries. Keep empty cells and every raw token.

    Coordinates are PDF points. Selection uses token centres; each selected word
    appears once. Mixed baselines/merged headings remain visible for review.
    """
    if len(bbox)!=4 or bbox[0]>=bbox[2] or bbox[1]>=bbox[3]:
        raise ValueError('Invalid bbox')
    if len(columns)<2 or columns!=sorted(set(columns)):
        raise ValueError('Column boundaries must be strictly increasing')
    if columns[0] > bbox[0] or columns[-1] < bbox[2] or tolerance<=0:
        raise ValueError('Columns must cover the selected bbox; tolerance must be positive')
    selected=[]
    for word in page['words']:
        x0,y0,x1,y1=word['bbox'];cx=(x0+x1)/2;cy=(y0+y1)/2
        if bbox[0]<=cx<bbox[2] and bbox[1]<=cy<bbox[3]:
            selected.append((cy,cx,word))
    rows=[]
    for cy,cx,w in sorted(selected,key=lambda a:(a[0],a[1])):
        if not rows or abs(cy-rows[-1]['centre_y'])>tolerance:
            rows.append({'row_index':len(rows),'centre_y':cy,'cells':[[] for _ in range(len(columns)-1)]})
        col=next((i for i in range(len(columns)-1) if columns[i]<=cx<columns[i+1]),None)
        if col is None:
            raise ValueError('Selected token not assigned to a column')
        rows[-1]['cells'][col].append(w)
    for row in rows:
        row['cells']=[{'column_index':i,'raw':' '.join(w['raw'] for w in sorted(ws,key=lambda w:w['bbox'][0])),
                       'word_ids':[w['id'] for w in ws], 'bbox':[min(w['bbox'][0] for w in ws),min(w['bbox'][1] for w in ws),max(w['bbox'][2] for w in ws),max(w['bbox'][3] for w in ws)] if ws else None}
                      for i,ws in enumerate(row['cells'])]
    return {'source_pdf_sha256':page['source_pdf_sha256'],'page':page['page'],
            'bbox':bbox,'column_boundaries':columns,'tolerance':tolerance,
            'rows':rows,'selected_word_count':len(selected),
            'source_accuracy_verified':False,'review_required':['headers','footnotes','row_and_column_alignment','raw_units','marginal_or_actual_treatment']}

def compile_records(spec, root):
    """Expand explicitly mapped matrix cells without model retyping numeric values.

    Emits provisional source facts, not analysis-ready observations. Mapping must
    supply source semantics; no silent conversion, missing-as-zero, or n inference.
    """
    root=Path(root).resolve(); facts=[];seen=set()
    for matrix in spec['matrices']:
        grid_path=(root/matrix['grid_file']).resolve(strict=True)
        if not grid_path.is_relative_to(root):
            raise ValueError('Grid path outside mapping root')
        grid=json.loads(grid_path.read_text(encoding='utf-8-sig'))
        if sha256(grid_path)!=matrix['grid_sha256'] or grid['source_pdf_sha256']!=spec['source_pdf_sha256']:
            raise ValueError('Grid or source fingerprint mismatch')
        for rb in matrix['rows']:
            row=grid['rows'][rb['index']]
            for cb in matrix['columns']:
                cell=row['cells'][cb['index']]
                key=(matrix['grid_file'],rb['index'],cb['index'])
                if key in seen:raise ValueError('Duplicate mapped source cell')
                seen.add(key)
                fact={**matrix.get('defaults',{}),**rb.get('fields',{}),**cb.get('fields',{})}
                for required in ('outcome_name','unit_reported','treatment_scope','treatment_label'):
                    if not fact.get(required):raise ValueError(f'Missing explicit semantic field: {required}')
                if fact['treatment_scope'] not in ('full_treatment','marginal','two_factor_summary','other_summary'):
                    raise ValueError('Unknown treatment scope')
                raw=cell['raw']
                match=re.fullmatch(r'\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z*]*)\s*',raw)
                fact.update({'fact_id':f"{matrix['id']}_r{rb['index']}_c{cb['index']}",
                             'value_raw':raw,'value_numeric':match.group(1) if match else '',
                             'significance_suffix':match.group(2) if match else '',
                             'value_state':'printed_numeric' if match else 'blank_source_cell' if not raw else 'needs_interpretation',
                             'source_pdf_sha256':grid['source_pdf_sha256'],'source_page':grid['page'],
                             'source_table':matrix['source_table'],'source_word_ids':cell['word_ids'],
                             'source_bbox':cell['bbox'],'source_accuracy_verified':False})
                facts.append(fact)
    return facts

def grouped_messages(messages):
    groups=defaultdict(list)
    for message in messages:
        text=str(message)
        key=re.sub(r'A\d{4}(?:[_-][A-Za-z0-9]+)+','<record>',text)
        key=re.sub(r'(?i)(row|line|行)\s*\d+',r'\1 <n>',key)
        key=re.sub(r'\b\d+\b','<n>',key)
        groups[key].append(text)
    return [{'rule_pattern':key,'count':len(values),'examples':values[:2]} for key,values in sorted(groups.items(),key=lambda x:(-len(x[1]),x[0]))]

def input_fingerprint(folder):
    """Hash all inputs, excluding only generated diagnostic/timing outputs."""
    files={}
    for path in sorted(Path(folder).rglob('*')):
        if not path.is_file() or any(x in path.parts for x in ('__pycache__','.pytest_cache','telemetry')):
            continue
        if any(x.startswith('validation_') for x in path.relative_to(folder).parts):
            continue
        if path.name.startswith('validation_') or path.name in ('codex_events.jsonl','codex_stderr.log','last_message.txt'):
            continue
        files[path.relative_to(folder).as_posix()]=sha256(path)
    return hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest(),files

def compact_validate(folder, output, previous=None):
    from validate_extraction import validate_paper
    folder=Path(folder).resolve(strict=True); output=Path(output).resolve()
    if output.exists():raise FileExistsError(output)
    output.mkdir(parents=True)
    started=time.monotonic();digest,files=input_fingerprint(folder)
    report=validate_paper(folder)
    dump_new(output/'full_validation.json',report)
    from review_queue_router import route_report
    routed=route_report(report)
    dump_new(output/'review_queues.json',routed)
    old={}
    if previous:old=json.loads(Path(previous).read_text(encoding='utf-8-sig'))
    grouped={k:grouped_messages(report[k]) for k in ('errors','blockers','warnings')}
    oldpatterns={k:{g['rule_pattern'] for g in old.get(k,[])} for k in grouped}
    summary={**{k:report[k] for k in ('paper_id','structure_valid','extraction_complete','source_accuracy_verified','analysis_ready','row_counts')},
             **grouped,'issue_counts':{k:len(report[k]) for k in grouped},
             'new_patterns':{k:[g for g in grouped[k] if g['rule_pattern'] not in oldpatterns[k]] for k in grouped},
             'changed_input_files':[p for p,h in files.items() if old.get('input_hashes',{}).get(p)!=h],
             'deleted_input_files':[p for p in old.get('input_hashes',{}) if p not in files],
             'input_fingerprint':digest,'input_hashes':files,'validation_duration_seconds':time.monotonic()-started,
             'full_validation_always_executed':True,'full_details':str(output/'full_validation.json'),
             'model_tokens':0,'review_queue_counts':routed['counts']}
    dump_new(output/'compact_validation.json',summary)
    # Do not print hashes, thousands of repeated rows, or complete file contents.
    visible={k:summary[k] for k in ('paper_id','issue_counts','row_counts','structure_valid','extraction_complete','errors','blockers')}
    visible['full_details']=str(output/'full_validation.json')
    print(json.dumps(visible,ensure_ascii=False,indent=2))
    return summary

def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='command',required=True)
    s=sub.add_parser('index');s.add_argument('--pdf',type=Path,required=True);s.add_argument('--output',type=Path,required=True)
    s=sub.add_parser('grid');s.add_argument('--page-words',type=Path,required=True);s.add_argument('--bbox',type=float,nargs=4,required=True);s.add_argument('--columns',type=float,nargs='+',required=True);s.add_argument('--tolerance',type=float,default=2.0);s.add_argument('--output',type=Path,required=True)
    s=sub.add_parser('compile');s.add_argument('--mapping',type=Path,required=True);s.add_argument('--output',type=Path,required=True)
    s=sub.add_parser('validate');s.add_argument('--input-dir',type=Path,required=True);s.add_argument('--output',type=Path,required=True);s.add_argument('--previous',type=Path)
    s=sub.add_parser('fields');s.add_argument('--table',required=True);s.add_argument('--field',default='')
    a=p.parse_args()
    if a.command=='index':
        result=index_source(a.pdf,a.output);print(json.dumps(result,ensure_ascii=False,indent=2))
    elif a.command=='grid':
        result=grid_from_words(json.loads(a.page_words.read_text(encoding='utf-8-sig')),a.bbox,a.columns,a.tolerance);dump_new(a.output,result)
        print(json.dumps({'rows':len(result['rows']),'words':result['selected_word_count'],'output':str(a.output)},ensure_ascii=False))
    elif a.command=='compile':
        result=compile_records(json.loads(a.mapping.read_text(encoding='utf-8-sig')),a.mapping.parent);dump_new(a.output,result);print(f'Provisional facts: {len(result)}; source review required')
    elif a.command=='validate':compact_validate(a.input_dir,a.output,a.previous)
    elif a.command=='fields':
        with (PACKAGE/'codebook'/'variable_codebook.csv').open(encoding='utf-8-sig',newline='') as f:
            rows=list(csv.DictReader(f))
        # Match named columns when known, preserving full original definitions.
        matches=[r for r in rows if a.table in r.values() and (not a.field or a.field in r.values())]
        print(json.dumps(matches,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
