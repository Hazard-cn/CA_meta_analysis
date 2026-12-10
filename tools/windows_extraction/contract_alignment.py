"""Reconcile legacy delivery vocabulary and experiment foreign keys without revising measurements."""
import csv
import json
import re


def read(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        return reader.fieldnames,list(reader)


TEXT_TYPES={'text_results','text_discussion','text_methods_site_baseline','text_abstract'}
LEGACY_QUALITY={'ok','marginal_over_n_not_explicit','site_baseline_reported','missing_source_numeric',
                'timing_unreported','pooled_marginal_reported','range_only','unit_restored_from_ocr_loss'}


def align(dest,raw_dir,*,restore_tillage=True):
    changes=[]
    tables={}
    for name in ('papers','experiments','comparisons','treatment_arms','arm_observations','observation_evidence'):
        path=dest/(name+'.csv')
        if not path.exists():return []
        tables[name]=read(path)
    def setval(table,r,key,value,reason):
        if r[key]!=value:
            changes.append(dict(table=table,id=r[tables[table][0][0]],field=key,old=r[key],new=value,reason=reason))
            r[key]=value
    family={r['experiment_id']:r['experiment_family_id'] for r in tables['experiments'][1] if r['paper_id']==dest.name}
    arms_src={r['arm_id']:r for r in read(raw_dir/'treatment_arms.csv')[1]}
    roles={}
    for cmp in tables['comparisons'][1]:
        for col,role in [('treatment_arm_id','intervention'),('control_arm_id','comparator')]:
            roles.setdefault(cmp[col],set()).add(role)
    for table,(_,rows) in tables.items():
        for r in rows:
            def put(key,value,why):
                setval(table,r,key,value,why)
            if table=='papers':
                s=r['supplement_status'].casefold()
                if s=='none reported':put('supplement_status','none','legacy supplement declaration')
                elif 'hosted externally' in s and 'not present in this pdf' in s:
                    put('supplement_status','available_not_used','external appendices explicitly cited')
            if table=='experiments':
                s=r['measurement_context'].lower()
                if ('chamber' in s and 'soil sampling' in s and ('for soc' in s or 'doc and mbc' in s)):
                    put('measurement_context','mixed','field flux and analyses of sampled soil')
            if table=='treatment_arms':
                if r['is_default_control'] in ('yes','no'):
                    put('is_default_control',{'yes':'1','no':'0'}[r['is_default_control']],'binary vocabulary')
                if r['classification_confidence']=='high':
                    put('classification_confidence','provisional','model confidence alone does not confirm classification')
                if r['arm_role_default']=='marginal_mean' and roles.get(r['arm_id']):
                    roleset=roles[r['arm_id']]
                    put('arm_role_default',next(iter(roleset)) if len(roleset)==1 else 'either','role in declared comparisons; retain marginal status in audit')
                elif r['arm_role_default']=='marginal_mean' and 'pooled' in r['arm_label_reported'].lower():
                    put('arm_role_default','','pooled across arms with no declared role; unresolved required field')
                if restore_tillage and r['tillage_category'] in ('unclear',''):
                    a=arms_src.get(r['arm_id'],{})
                    k=a.get('tillage_category','').casefold()
                    alias={'conventional':'CT','reduced':'RT'}.get(k)
                    if alias and re.search(r'\b(?:'+alias+'|'+k+r')\b',a.get('tillage_name_reported','')+' '+a.get('arm_label_reported',''),re.I):
                        put('tillage_category',alias,'explicit raw treatment category corroborated by treatment label')
            if table=='arm_observations':
                if r['data_location_type'] in TEXT_TYPES:put('data_location_type','text','body section is text')
                if r['extraction_method']=='manual_text_extraction' and r['data_location_type']=='text':
                    put('extraction_method','direct_text','text source and method')
                if r['parse_status'] in ('ok','not_reported'):
                    put('parse_status','parsed_with_warning' if r['data_quality_code']!='ok' or not r['mean_value'] else 'parsed_ok','retain legacy qualifier in audit')
                if r['data_quality_code'] in LEGACY_QUALITY and r['data_location_type']=='text':
                    if r['mean_value'] or r['data_quality_code']=='range_only':
                        put('data_quality_code','Q3','text source form; reported range alone does not supply an arm mean')
                    elif r['data_quality_code']=='missing_source_numeric':
                        put('data_quality_code','','no numeric source to grade; retain required-field hold')
                if r['uncertainty_type']=='not_reported' and not r['uncertainty_value']:
                    put('uncertainty_type','none','no reported uncertainty in source record')
                if r['uncertainty_type']=='untyped':
                    note='Error magnitude retained; original error bar type untyped; SD/SE use pending.'
                    if note not in r['extraction_notes']:
                        put('extraction_notes',(r['extraction_notes']+' '+note).strip(),'preserve unknown error-bar semantics')
                    put('uncertainty_type','','unspecified type; preserve raw error and exclude variance use')
                if re.fullmatch(r'rate \((?:season|event-period) mean of daily flux\)',r['outcome_metric']):
                    put('outcome_metric','rate','averaging period in audit; unchanged underlying rate')
            if table=='observation_evidence':
                if r['source_kind'] in TEXT_TYPES:put('source_kind','text','body section is text')
                oid=r['arm_observation_id']
                # Only repair the known adapter substitution, never override a third family identifier.
                experiment=obs_exp.get(oid)
                if experiment and family.get(experiment) and r['study_family_id']==experiment and r['paper_id']==dest.name:
                    put('study_family_id',family[experiment],'join observation experiment to its declared study family')
        if table=='arm_observations':
            obs_exp={r['arm_observation_id']:r['experiment_id'] for r in rows}
    if changes:
        log=dest/'delivery_contract_alignment.json'
        prior=json.loads(log.read_bytes()) if log.is_file() else []
        for name in {entry['table'] for entry in changes}:
            cols,records=tables[name]
            with (dest/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=cols);writer.writeheader();writer.writerows(records)
        log.write_text(json.dumps(prior+changes,ensure_ascii=False,indent=2),encoding='utf8')
    return changes

