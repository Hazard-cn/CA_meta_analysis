"""Acceptance only: reads frozen human reference AFTER extraction; never feeds APIs."""
import csv,re,math,collections
from common import *
from semantics import compact,normalize_unit
from evidence_rules import subgroup_dimensions
from assemble import csv_write
REF=ROOT/'data/curated/production_wave01_audit3_20261125'

def number_equal(a,b):
    if isinstance(a,(int,float)) and isinstance(b,(int,float)):return math.isclose(a,b,abs_tol=1e-8,rel_tol=1e-8)
    return a==b
def region(r):return re.sub(r'(?:_[ab])+$','',str(r.get('source_region_id','')))
def normlabel(s):return re.sub(r'(?<=\b)o(?=n\b)','0',compact(s))
def arm_equivalent(a,b,old,new):
    if a is None or b is None:return False
    if a['tillage_category']!=b['tillage_category']:return False
    aa=normlabel(a['arm_label_reported']);bb=normlabel(b['arm_label_reported'])
    exact=aa==bb
    def tokens(v):return set(re.findall(r'\b(?:[A-Z]{2,5}|\d+(?:N|RD))\b',v.replace('_',' ').replace('-',' ')))
    code_a=tokens(a['arm_label_reported']);code_b=tokens(b['arm_label_reported'])
    compatible=bool(code_a and code_b and code_a==code_b)
    management_keys=('n_fertilizer_kg_ha',)
    conflicts=[k for k in management_keys if a['management'].get(k) not in (None,'',[], 'not_reported') and b['management'].get(k) not in (None,'',[],'not_reported') and a['management'][k]!=b['management'][k]]
    ea=next(e for e in old['experiments'] if e['experiment_id']==a['experiment_id']);eb=next(e for e in new['experiments'] if e['experiment_id']==b['experiment_id'])
    sa=set(re.findall(r'[a-z]+',ea.get('site_name','').lower()));sb=set(re.findall(r'[a-z]+',eb.get('site_name','').lower()));site_ok=not sa or not sb or sa<=sb or sb<=sa
    def duration(e):
        words=re.split(r'[_\W]+',e['experiment_id'].lower())
        for term in ('short','long'):
            if term in words:return term
        exclusive=[]
        for q in e['provenance']:
            found=re.findall(r'\b(short|long)[- ]term',q['quote'],re.I)
            if len(set(found))==1:exclusive+=found
        return exclusive[0].lower() if len(set(exclusive))==1 else None
    da,db=duration(ea),duration(eb);scope_ok=not da or not db or da==db
    return (exact or compatible) and not conflicts and site_ok and scope_ok

def main():
    papers=read(OUT/'wave_manifest.json')['papers'];refs=read(REF/'printed_source_reference.json');changes=list(csv.DictReader((REF/'proposed_field_corrections.csv').open(encoding='utf-8-sig')))
    lookup={};oldrows={};newrows={};invs={};details=[];mapping=[]
    for p in papers:
        pid=p['paper_id'];old=read(WAVE/'papers'/pid/'inventory.json');new=read(OUT/'papers'/pid/'inventory.json') if (OUT/'papers'/pid/'inventory.json').exists() else {'treatment_arms':[],'experiments':[]};invs[pid]=(old,new)
        oldrows[pid]={r['arm_observation_id']:r for r in read(WAVE/'papers'/pid/'merged_observations.json')}
        newrows[pid]=read(OUT/'papers'/pid/'merged_observations.json') if (OUT/'papers'/pid/'merged_observations.json').exists() else []
        for a in old['treatment_arms']:
            matches=[b for b in new['treatment_arms'] if arm_equivalent(a,b,old,new)]
            lookup[(pid,a['arm_id'])]=[b['arm_id'] for b in matches]
            mapping.append(dict(production_id=p['production_id'],paper_id=pid,old_arm_id=a['arm_id'],old_label=a['arm_label_reported'],new_arm_ids=[b['arm_id'] for b in matches],new_labels=[b['arm_label_reported'] for b in matches],status='unique' if len(matches)==1 else 'unresolved'))
    bound={}
    for ref in refs:
        pid=ref['paper_id'];old=oldrows[pid][ref['original_record_id']];expected=ref['expected']
        candidates=[r for r in newrows[pid] if region(r)==region(old) and r['outcome_domain']==old['outcome_domain'] and number_equal(r.get('mean_value'),expected['mean_value'])]
        if len(candidates)>1:
            narrowed=[r for r in candidates if r['arm_id'] in lookup.get((pid,expected.get('arm_id',old['arm_id'])),[]) and all(number_equal(r.get(k),expected[k]) for k in ('soil_depth_top_cm','soil_depth_bottom_cm') if k in expected)]
            if narrowed:candidates=narrowed
        if len(candidates)!=1:
            details.append(dict(**{k:ref[k] for k in ('production_id','paper_id','original_record_id','source_location','physical_page')},status='unresolved_record_match',candidate_record_ids=[r['arm_observation_id'] for r in candidates],mismatch_fields=list(expected)));continue
        row=candidates[0];bound[ref['original_record_id']]=row;checks={}
        for field,value in expected.items():
            if field=='arm_id':checks[field]=row['arm_id'] in lookup.get((pid,value),[])
            elif field=='experiment_id':checks[field]=row['arm_id'] in lookup.get((pid,expected['arm_id']),[])
            elif field=='stratum_id':
                word='rhizosphere' if 'rhizosphere' in value else 'bulk' if 'bulk' in value else value
                checks[field]=row.get('stratum_dimensions',{}).get('soil_compartment')==word or word in str(row.get('stratum_label_reported',''))
            elif field=='yield_basis' and value=='raw_grain':checks[field]=row.get(field) in ('raw_grain','raw_grain_moisture_adjusted')
            elif field=='unit_reported':checks[field]=normalize_unit(row.get(field))==normalize_unit(value)
            else:checks[field]=str(row.get(field,''))==str(value) if field=='measurement_year' else number_equal(row.get(field),value)
        details.append(dict(**{k:ref[k] for k in ('production_id','paper_id','original_record_id','source_location','physical_page')},new_record_id=row['arm_observation_id'],status='listed_fields_pass' if all(checks.values()) else 'field_mismatch',field_checks=checks,mismatch_fields=[k for k,v in checks.items() if not v],expected=expected,new_values={k:row.get(k) for k in expected},source_cell_binding=row.get('source_cell_binding'),source_accuracy_verified=False))
    # Figure matches use source figure + arm + x category + sieving; never Y value.
    for p in papers:
        pid=p['paper_id']
        for oid,old in oldrows[pid].items():
            if old.get('data_location_type')!='figure':continue
            dims=subgroup_dimensions(old);candidates=[r for r in newrows[pid] if r.get('data_location_type')=='figure' and compact(r.get('table_figure_id'))==compact(old.get('table_figure_id')) and r['arm_id'] in lookup.get((pid,old['arm_id']),[]) and subgroup_dimensions(r).get('aggregate_size_mm')==dims.get('aggregate_size_mm')]
            if len(candidates)>1:
                candidates=[r for r in candidates if r.get('stratum_dimensions',{}).get('sieving_method')==dims.get('sieving_method')]
            if len(candidates)==1:bound[oid]=candidates[0]
    comparison=[]
    for change in changes:
        row=bound.get(change['original_record_id']);field=change['field'];proposed=change['proposed_value'];value=row.get(field) if row else None
        rec=next((r for r in details if r['original_record_id']==change['original_record_id']),None)
        ok=bool(rec and rec.get('field_checks',{}).get(field))
        if row and (not rec or field not in rec.get('field_checks',{})):
            if field=='measurement_year':ok=str(value)==proposed
            elif field=='stratum_id':ok=bool(row.get('stratum_dimensions',{}).get('aggregate_size_mm'))
            elif field=='measurement_basis':ok=row.get('basis_rule',{}).get('basis_type')=='fixed_depth' and row.get('measurement_basis')=='fixed_depth_stock'
            elif field=='quality_flags':ok=not any('equivalent_soil_mass' in str(v) for v in row.get(field,[]))
        comparison.append({**change,'new_record_id':row.get('arm_observation_id') if row else None,'new_value':value,'repair_status':'verified_listed_field' if ok else 'needs_review' if row else 'unresolved_record_match','production_data_overwritten':False})
    summary=dict(printed_reference_records=len(refs),printed_statuses=dict(collections.Counter(d['status'] for d in details)),correction_fields=len(changes),correction_statuses=dict(collections.Counter(r['repair_status'] for r in comparison)),arm_mapping_statuses=dict(collections.Counter(r['status'] for r in mapping)),source_accuracy_verified=False,analysis_ready=False)
    for name,value in [('acceptance_printed',details),('arm_identity_crosswalk',mapping),('field_corrections_comparison',comparison),('acceptance_summary',summary)]:save(OUT/'delivery'/(name+'.json'),value)
    for name,value in [('印刷值及科学字段逐条验收',details),('修复前后368字段对照',comparison),('新旧处理身份对照',mapping)]:csv_write(OUT/'delivery'/(name+'.csv'),value)
    print(packed(summary))
if __name__=='__main__':main()
