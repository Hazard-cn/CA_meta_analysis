"""Mechanical dependency identifiers and explicitly source-reviewed blank metadata.

No missing scientific value is imputed, and no comparison eligibility is approved.
Rules must be explicit about their scope; inconsistent pre-existing IDs fail closed.
"""
from collections import defaultdict
import hashlib
import json


def dependency_ids(rows):
    changes=[]
    by_experiment=defaultdict(list)
    for row in rows:
        by_experiment[(row['paper_id'],row['experiment_id'])].append(row)
    def fill(members,field,default):
        known={r.get(field) for r in members if r.get(field)}
        if len(known)>1:raise ValueError('Conflicting dependency identifiers: '+field)
        value=next(iter(known),default)
        for row in members:
            if not row.get(field):
                row[field]=value
                changes.append({'record_id':row['comparison_id'],'field':field,'old_value':'','new_value':value})
    for (pid,eid),members in by_experiment.items():
        controls=defaultdict(list);parent={}
        def root(a):
            parent.setdefault(a,a)
            while parent[a]!=a:
                parent[a]=parent[parent[a]];a=parent[a]
            return a
        for row in members:
            a,b=row['treatment_arm_id'],row['control_arm_id']
            if not a or not b or a==b:raise ValueError('Invalid comparison endpoints')
            controls[b].append(row);parent[root(a)]=root(b)
        for arm,same in controls.items():
            if len(same)>1:fill(same,'shared_control_id',eid+'_shared_'+arm)
        components=defaultdict(list)
        for row in members:components[root(row['treatment_arm_id'])].append(row)
        for component in components.values():
            if len(component)<2:continue
            arms=sorted({r[k] for r in component for k in ('treatment_arm_id','control_arm_id')})
            suffix=hashlib.sha256(json.dumps(arms).encode()).hexdigest()[:12]
            fill(component,'multiarm_set_id',eid+'_connected_'+suffix)
    return changes


def missing_metadata(rows,facts,rules,check_evidence,allowed_reasons,extra_fields=(),combine_existing_reasons=False):
    """Expand rules only onto blank fields and selected source facts.

    match supports outcome_keys, tables, record_kinds, or explicit all_observations.
    Selection is an authoring decision and is retained with every generated link.
    """
    permitted={'measurement_start_date','measurement_end_date','soil_depth_top_cm','soil_depth_bottom_cm','depth_basis'}
    if set(extra_fields)-permitted:raise ValueError('Unsupported optional blank metadata field')
    indexed={r['arm_observation_id']:r for r in rows}
    evidence=[];links=[];seen=set();generated_reasons=defaultdict(set)
    for index,rule in enumerate(rules):
        field=rule.get('field');match=rule.get('match',{})
        if field not in ('measurement_year','years_since_adoption',*extra_fields):
            raise ValueError('Blank metadata rule supports timing fields only')
        if not match or set(match)-{'outcome_keys','tables','record_kinds','all_observations'}:
            raise ValueError('Missing metadata scope must be explicit')
        if 'all_observations' in match and (match['all_observations'] is not True or len(match)!=1):
            raise ValueError('all_observations must be an exclusive explicit scope')
        reason=rule.get('reason_code')
        if reason not in allowed_reasons or not rule.get('explanation'):
            raise ValueError('Missing metadata needs a legal reason and source explanation')
        source=rule['evidence'];page=check_evidence(source)
        for fact in facts:
            row=indexed[fact['observation_id']]
            if row.get(field):continue
            tests={'outcome_keys':fact['outcome'],'tables':row['table_figure_id'],'record_kinds':row['data_location_type']}
            if any(tests[k] not in v for k,v in match.items() if k!='all_observations'):continue
            key=(row['arm_observation_id'],field)
            if key in seen:raise ValueError('Overlapping missing metadata rules: '+str(key))
            seen.add(key)
            if row.get('missing_reason') and not generated_reasons[key[0]] and row['missing_reason']!=reason:
                if not combine_existing_reasons:raise ValueError('Different missing reason policies need source adjudication')
                generated_reasons[key[0]].add(row['missing_reason'])
            generated_reasons[key[0]].add(reason)
            row['missing_reason']=reason if len(generated_reasons[key[0]])==1 else 'unclear'
            evidence.append({'table':'arm_observations','record_id':key[0],'field':field,
                             'reported_value':source['quote'],'normalized_value':'',
                             'definition':rule['explanation'],'source_pdf_page':str(page),
                             'source_locator':source['locator'],'evidence_image':f'source/pages/page_{page:04d}.png',
                             'review_status':'reviewed','reviewer':'codex_model_semantic_review'})
            links.append({'record_id':key[0],'field':field,'rule_index':index,'match':match,
                          'value_remains_blank':True,'reason_code':reason,
                          **({'retained_reason_codes':sorted(generated_reasons[key[0]])} if combine_existing_reasons else {})})
    return evidence,links
