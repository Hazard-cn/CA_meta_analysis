"""Source-reviewed, explicitly scoped identities; never infer numeric values."""
import csv,copy,re
from pathlib import Path
from v32_common import load,digest,save

def binding_fields(row):
    return {k:str(row.get(k,'')) for k in ('arm_observation_id','value_raw','unit_reported','arm_id','source_pdf_page','table_figure_id','measurement_method','depth_basis')}

def time_identity(fields,semantic=None,fallback='not reported explicitly'):
    """Retain actual dates/years alongside a source description, never its alias alone."""
    parts=[str(fields[k]) for k in ('measurement_year','measurement_start_date','measurement_end_date','timepoint_within_year','season_label') if fields.get(k)]
    description=(semantic or {}).get('time_basis','')
    if description and description!='measurement_year':parts.append(description)
    return '; '.join(dict.fromkeys(parts)) or fallback

def year_matches(value,criterion):
    if isinstance(criterion,list):return any(year_matches(value,c) for c in criterion)
    if value==criterion:return True
    span=re.fullmatch(r'(\d{4})\s*[-–]\s*(\d{4})',str(criterion))
    return bool(span and re.fullmatch(r'\d{4}',str(value)) and int(span[1])<=int(value)<=int(span[2]))

def triage_policies(folder,rows):
    folder=Path(folder);indexed={r['arm_observation_id']:r for r in rows};holds={};identities={}
    from shared_materialize import check_source_evidence
    for filename,target in [('v32_mapping_holds.json',holds),('v32_record_identities.json',identities)]:
        path=folder/filename
        if not path.exists():continue
        for record in load(path):
            oid=record['arm_observation_id']
            if oid in target or oid not in indexed or record.get('binding')!=binding_fields(indexed[oid]):raise ValueError('V3.2 record policy binding mismatch')
            if filename=='v32_mapping_holds.json':
                if indexed[oid].get('outcome_id') or not record.get('reason'):raise ValueError('Mapping hold conflicts with assigned identity')
                check_source_evidence(folder,record['evidence'])
            target[oid]=record
    return holds,identities

def resolve(plan,outcome,table,cell,contexts,base,check,result_type=None):
    result={}
    for rule in plan.get('record_semantics',[]):
        match=rule.get('match',{})
        if not match or set(match)-{'outcome_keys','tables','lines','columns','contexts','measurement_year_present','result_types'}:raise ValueError('Invalid record semantics scope')
        candidates={'outcome_keys':outcome,'tables':table,'lines':(cell or {}).get('line'),'columns':(cell or {}).get('index'),'result_types':result_type}
        if any(candidates[k] not in v for k,v in match.items() if k in candidates):continue
        if 'contexts' in match and not set(match['contexts'])<=set(contexts):continue
        if 'measurement_year_present' in match:
            if not isinstance(match['measurement_year_present'],bool):raise ValueError('Year presence must be boolean')
            if match['measurement_year_present']!=bool(base.get('measurement_year')):continue
        check(rule['evidence']);values=rule['values']
        if set(values)-{'n_policy','statistic_level','time_basis','denominator','aggregation','analysis_hold'}:raise ValueError('Unsupported record semantics value')
        if 'analysis_hold' in values and (not isinstance(values['analysis_hold'],str) or not values['analysis_hold'].strip()):raise ValueError('Analysis hold requires concrete source limitation')
        if 'aggregation' in values and values['aggregation'] not in ('cumulative','mean','single_period','unclear'):raise ValueError('Unknown source aggregation')
        if 'n_policy' in values and values['n_policy'] not in ('withhold','inherit_experiment'):raise ValueError('Unknown n policy')
        if 'statistic_level' in values and values['statistic_level'] not in ('arm_mean','marginal_mean','pooled_across_years','reported_contrast','other','unclear'):raise ValueError('Unknown statistic level')
        for key,value in values.items():
            if key in result and result[key]!=value:raise ValueError('Conflicting record semantics rules: '+key)
            result[key]=value
    return result

def formulas(paper,plan,output):
    from formula_contract import HEADERS,BINDING_FIELDS,IDENTITY_FIELDS,formula_family
    from shared_materialize import check_source_evidence
    paper=Path(paper);output=Path(output)
    with (output/'arm_observations.csv').open(encoding='utf-8-sig',newline='') as f:core={r['arm_observation_id']:r for r in csv.DictReader(f)}
    records=[];links=[];holds=[]
    for fact in load(output/'expanded_source_facts.json'):
        od=plan['outcomes'][fact['outcome']];row=core[fact['observation_id']]
        hold=od.get('mapping_hold')
        if hold:
            if row.get('outcome_id') or not hold.get('reason'):raise ValueError('Source mapping hold needs unassigned identity and reason')
            check_source_evidence(paper,hold['evidence'])
            holds.append({**hold,'arm_observation_id':row['arm_observation_id'],'binding':binding_fields(row)})
        formula=od.get('formula')
        if not formula:continue
        if not formula_family(row):
            links.append({'observation_id':fact['observation_id'],'formula':formula,'status':'preserved_not_recognized_efficiency_family'});continue
        proof=formula['evidence'];page=check_source_evidence(paper,proof)
        record={k:row.get(k,'') for k in BINDING_FIELDS}
        record.update({k:formula.get(k,'') for k in IDENTITY_FIELDS+['formula_reported','definition_status','pending_reason']})
        image=f'source/pages/page_{page:04d}.png'
        record.update(source_pdf_sha256=load(paper/'semantic_input/source_lines.json')['pdf_sha256'],definition_pdf_page=str(page),
            source_locator=proof['locator'],source_quote=proof['quote'],evidence_image=image,evidence_image_sha256=digest(paper/image),
            review_status='reviewed',reviewer='deepseek_flash_v32_source_bound_formula')
        records.append(record)
    if records:
        with (output/'outcome_formula_evidence.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=HEADERS);w.writeheader();w.writerows(records)
    if links:save(output/'v32_additional_formula_definitions.json',links)
    if holds:save(output/'v32_mapping_holds.json',holds)
    return len(records)
