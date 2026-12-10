"""Apply explicitly source-reviewed depth bindings to an independent revision.

This is an executor, not a source-interpretation or correctness oracle. The plan
must identify every record, its exact old values and a hashed source page.
No means, units, n, errors or review/analysis gates are inferred or cleared.
"""
from __future__ import annotations
import argparse,csv,json,hashlib
from decimal import Decimal,InvalidOperation
from pathlib import Path
from prepare_revision import prepare_revision
from change_log_contract import CHANGE_LOG_HEADER,safe_baseline_path

ALLOWED={'soil_depth_top_cm','soil_depth_bottom_cm','depth_basis'}
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def checked_changes(folder,plan):
    folder=Path(folder)
    core=folder/'arm_observations.csv'
    if digest(core)!=plan['input_csv_sha256']:raise ValueError('Input snapshot changed')
    if not plan.get('source_version') or not plan.get('reviewer'):
        raise ValueError('Explicit source version and actual reviewer required')
    rows=list(csv.DictReader(core.open(encoding='utf-8-sig',newline='')))
    indexed={r['arm_observation_id']:r for r in rows}
    if len(indexed)!=len(rows):raise ValueError('Duplicate observation IDs')
    changes=[];seen=set()
    for binding in plan['bindings']:
        image=safe_baseline_path(folder,binding['evidence_image'])
        if digest(image)!=binding['image_sha256']:raise ValueError('Source image changed')
        if not binding.get('source_quote') or not binding.get('source_locator') or not str(binding.get('source_pdf_page','')).isdigit():
            raise ValueError('Source quote, locator and PDF page required')
        for rec in binding['records']:
            rid=rec['record_id']
            if rid not in indexed:raise ValueError('Unknown observation ID')
            if not rec['new'] or set(rec['new'])!=set(rec['old']) or not set(rec['new'])<=ALLOWED:
                raise ValueError('Only explicitly specified depth context may change')
            for field,new in rec['new'].items():
                key=(rid,field);old=rec['old'][field]
                if key in seen:raise ValueError('Duplicate field binding')
                seen.add(key)
                if indexed[rid][field]!=old:raise ValueError('Stale old field value')
                if field!='depth_basis' and old!='':raise ValueError('Existing depth requires separate conflict adjudication')
                if field=='depth_basis' and old not in ('','unknown','not_reported','not_applicable'):
                    raise ValueError('Existing depth basis cannot be replaced')
                if old==new:raise ValueError('No-op binding')
                changes.append({'source_version':plan['source_version'],'table':'arm_observations','record_id':rid,
                    'field':field,'old_value':old,'new_value':str(new),'source_pdf_page':str(binding['source_pdf_page']),
                    'table_figure_id':binding['source_locator'],'reason':binding['source_quote']+'; source review: '+plan['reviewer'],
                    'review_status':'reviewed'})
    if not changes:raise ValueError('No changes supplied')
    for c in changes:indexed[c['record_id']][c['field']]=c['new_value']
    for rid in {c['record_id'] for c in changes}:
        row=indexed[rid]
        try:top,bottom=Decimal(row['soil_depth_top_cm']),Decimal(row['soil_depth_bottom_cm'])
        except InvalidOperation as e:raise ValueError('Depth must be numeric') from e
        if not top.is_finite() or not bottom.is_finite() or top<0 or bottom<=top or row['depth_basis']!='fixed_depth':
            raise ValueError('Invalid fixed-depth interval')
    return rows,changes

def apply(input_dir,output_dir,plan):
    # Validate the entire plan before creating any output. Never edit the input.
    rows,changes=checked_changes(input_dir,plan)
    result=prepare_revision(input_dir,output_dir,plan['source_version'])
    output=Path(output_dir)
    for name,header,data in [('arm_observations.csv',list(rows[0]),rows),('change_log.csv',CHANGE_LOG_HEADER,changes)]:
        with (output/name).open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=header,lineterminator='\n');writer.writeheader();writer.writerows(data)
    meta=output/'metadata_evidence.csv'
    if meta.exists():
        with meta.open(encoding='utf-8-sig',newline='') as f:
            reader=csv.DictReader(f);header=reader.fieldnames;metadata=list(reader)
        for binding in plan['bindings']:
            for rec in binding['records']:
                for field,value in rec['new'].items():
                    if field=='depth_basis':continue
                    metadata=[m for m in metadata if (m['table'],m['record_id'],m['field'])!=('arm_observations',rec['record_id'],field)]
                    metadata.append({'table':'arm_observations','record_id':rec['record_id'],'field':field,
                        'reported_value':binding['source_quote'],'normalized_value':str(value),
                        'definition':'Explicit source-reviewed shared sampling-depth context; no depth conversion.',
                        'source_pdf_page':str(binding['source_pdf_page']),'source_locator':binding['source_locator'],
                        'evidence_image':binding['evidence_image'],'review_status':'reviewed','reviewer':plan['reviewer']})
        with meta.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=header,lineterminator='\n');writer.writeheader();writer.writerows(metadata)
    (output/'source_context_bindings.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf-8')
    result.update(corrections_applied=True,changed_records=len({c['record_id'] for c in changes}),changed_fields=len(changes),
                  source_accuracy_verified=False,analysis_ready=False)
    (output/'context_patch_result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input-dir',type=Path,required=True);p.add_argument('--output-dir',type=Path,required=True)
    p.add_argument('--bindings',type=Path,required=True);a=p.parse_args()
    print(json.dumps(apply(a.input_dir,a.output_dir,json.loads(a.bindings.read_text(encoding='utf-8'))),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
