"""Read-only reuse of unchanged source-bound Terra receipts, no ID assumptions."""
import copy
from common import *
from semantics import compact,metric_key,normalize_unit
import re

def unique_map(old,new,idkey,signature):
    mapping={}
    for a in old:
        hits=[b for b in new if signature(a)==signature(b)]
        if len(hits)!=1:raise ValueError('Cache identity not uniquely confirmed: '+idkey)
        mapping[a[idkey]]=hits[0][idkey]
    return mapping

def factor_scope(arm):
    return {compact(re.sub(r'[_ -]regime$','',x,flags=re.I)) for x in arm.get('marginal_over_factors',[])}

def alias_labels(arm,assets):
    return {compact(arm['arm_label_reported'])}|{compact(g['reported_label']) for a in assets for g in a.get('reported_arm_groups',[]) if g['arm_id']==arm['arm_id']}

def map_arms(old,new,old_assets=(),new_assets=()):
    result={}
    for a in old:
        hits=[b for b in new if alias_labels(a,old_assets)&alias_labels(b,new_assets) and a['tillage_category']==b['tillage_category'] and a.get('arm_estimand_type')==b.get('arm_estimand_type') and factor_scope(a)==factor_scope(b)]
        if len(hits)>1:
            seq=lambda arm:tuple(compact(x) for x in arm['management'].get('crop_sequence',[]))
            hits=[b for b in hits if seq(a)==seq(b)]
        if len(hits)!=1:raise ValueError('Cache identity not uniquely confirmed: arm_id')
        result[a['arm_id']]=hits[0]['arm_id']
    if len(set(result.values()))!=len(result):raise ValueError('Cache arms must map one to one')
    return result

def metric_signature(metric):
    key,basis=metric_key(metric)
    text=' '.join(str(metric.get(k,'')) for k in ('outcome_metric','measurement_basis'))
    if metric['outcome_domain']=='SOC' and re.search(r'\bstock',text,re.I):
        key='soil_organic_carbon_stock'
        basis='equivalent_soil_mass' if re.search(r'equivalent.soil.mass|\bESM\b',text,re.I) else 'fixed_depth' if re.search(r'equivalent.soil.depth|fixed.depth',text,re.I) else basis
    return metric['outcome_domain'],compact(key),compact(basis),compact(normalize_unit(metric['unit_reported']))

def reuse(job,inv):
    policy=read(OUT/'run_policy.json');source=policy.get('vision_cache_source_run',policy.get('cache_source_run'))
    if not source:return None
    root=Path(source)/'papers'/job['paper_id']
    if not (root/'frozen_figure_slots.json').exists():return None
    bundle=read(root/'source_bundle.json')
    if bundle['pdf_sha256']!=job['source_pdf_sha256']:return None
    matches=[j for j in read(root/'frozen_figure_slots.json') if j['crop_sha256']==job['crop_sha256'] and compact(j['table_figure_id'])==compact(job['table_figure_id'])]
    if len(matches)!=1:return None
    old=read(root/'inventory.json');prior=matches[0]
    if any(x.get('slot_contract_version')!='point_depth_v2' for x in prior['items']):
        return {'rejected':'legacy_slot_contract_did_not_transmit_point_depth_time_context; requires_new_read'}
    try:
        used=lambda key:{x[key] for x in prior['items']}
        arms=map_arms([a for a in old['treatment_arms'] if a['arm_id'] in used('arm_id')],inv['treatment_arms'],old['assets'],inv['assets'])
        sites=unique_map([a for a in old['site_registry'] if a['site_id'] in used('site_id')],inv['site_registry'],'site_id',lambda a:compact(a['site_name']))
        strata=unique_map([a for a in old['stratum_registry'] if a['stratum_id'] in used('stratum_id')],inv['stratum_registry'],'stratum_id',lambda a:compact(a['stratum_label']))
        metrics=unique_map([m for m in old['metric_registry'] if m['metric_id'] in used('metric_id')],inv['metric_registry'],'metric_id',metric_signature)
    except ValueError as exc:return {'rejected':str(exc)}  # except-class: probe
    old_results=[r for r in read(root/'reading_results.json') if r['job_id']==prior['job_id'] and r['status']=='complete']
    if not old_results:return None
    newarms={a['arm_id']:a for a in inv['treatment_arms']};newmetrics={m['metric_id']:m for m in inv['metric_registry']}
    slots=copy.deepcopy(prior['items']);idmap={}
    for x in slots:
        oldid=x['item_id'];x['arm_id']=arms[x['arm_id']];x['experiment_id']=newarms[x['arm_id']]['experiment_id']
        x['site_id']=sites.get(x['site_id'],'');x['stratum_id']=strata.get(x['stratum_id'],'');x['metric_id']=metrics[x['metric_id']]
        metric=newmetrics[x['metric_id']];x.update(outcome_metric=metric['outcome_metric'],measurement_basis=metric['measurement_basis'],basis_rule_id='')
        x['item_id']='i_'+hashtext(packed([job['source_pdf_sha256'],job['crop_sha256'],oldid,x['arm_id'],x['metric_id']]))[:16];idmap[oldid]=x['item_id']
    receipts=[]
    for r in old_results:
        new=copy.deepcopy(r);new.update(job_id=job['job_id'],cost_usd=0,reused_original_receipt=str(root/'reading_results.json'),reused_receipt_sha256=sha256(root/'reading_results.json'),original_cost_usd=r.get('cost_usd'),cache_reuse=True)
        for x in new['data']['items']:x['item_id']=idmap[x['item_id']]
        receipts.append(new)
    return {'frozen':{**job,'items':slots,'planning_unresolved':prior.get('planning_unresolved',[]),'excluded_series':prior.get('excluded_series',[]),'slot_origin':'unchanged_source_verified_receipt_cache','planning_transport':'cached_Standard'},'receipts':receipts,'source':str(root),'source_sha256':sha256(root/'reading_results.json')}
