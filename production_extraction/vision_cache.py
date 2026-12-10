"""Read-only reuse of unchanged source-bound Terra receipts, no ID assumptions."""
import copy
from common import *
from semantics import compact,metric_key

def unique_map(old,new,idkey,signature):
    mapping={}
    for a in old:
        hits=[b for b in new if signature(a)==signature(b)]
        if len(hits)!=1:raise ValueError('Cache identity not uniquely confirmed: '+idkey)
        mapping[a[idkey]]=hits[0][idkey]
    return mapping

def map_arms(old,new):
    result={}
    for a in old:
        hits=[b for b in new if (compact(a['arm_label_reported']),a['tillage_category'])==(compact(b['arm_label_reported']),b['tillage_category'])]
        if len(hits)>1:
            seq=lambda arm:tuple(compact(x) for x in arm['management'].get('crop_sequence',[]))
            hits=[b for b in hits if seq(a)==seq(b)]
        if len(hits)!=1:raise ValueError('Cache identity not uniquely confirmed: arm_id')
        result[a['arm_id']]=hits[0]['arm_id']
    if len(set(result.values()))!=len(result):raise ValueError('Cache arms must map one to one')
    return result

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
        arms=map_arms(old['treatment_arms'],inv['treatment_arms'])
        sites=unique_map(old['site_registry'],inv['site_registry'],'site_id',lambda a:compact(a['site_name']))
        strata=unique_map(old['stratum_registry'],inv['stratum_registry'],'stratum_id',lambda a:compact(a['stratum_label']))
        metrics=unique_map([m for m in old['metric_registry'] if m['metric_id'] in {x['metric_id'] for x in prior['items']}],inv['metric_registry'],'metric_id',lambda a:(a['outcome_domain'],compact(a['outcome_metric']),compact(metric_key(a)[0]),compact(a['unit_reported'])))
    except ValueError as exc:return {'rejected':str(exc)}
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
