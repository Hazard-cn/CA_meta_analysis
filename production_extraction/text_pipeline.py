"""Whole-body and whole-table direct extraction; split only after real failure."""
import copy,json,re,time,collections
from concurrent.futures import ThreadPoolExecutor,as_completed
from bs4 import BeautifulSoup
import jsonschema
from common import *
from contracts import INVENTORY,OBSERVATIONS,obj,arr,enum,S,SS,PROV,OUTCOMES,BASE as PROMPT,INVENTORY_PROMPT,TEXT_PROMPT
from semantics import validate_locations,normalize_row,normalize_unit,compact,arm_aliases,location_has_armcode
from provenance import bind_provenance,quote_match
from gate import numeric_located

SITE=obj({'site_id':S,'site_name':S,'arm_ids':SS,'provenance':PROV})
STRATUM=obj({'stratum_id':S,'stratum_label':S,'provenance':PROV})
METRIC=obj({'metric_id':S,'outcome_domain':OUTCOMES,'outcome_metric':S,'measurement_basis':S,'unit_reported':S,'provenance':PROV})
INV=copy.deepcopy(INVENTORY);INV['properties'].update(site_registry=arr(SITE),stratum_registry=arr(STRATUM),metric_registry=arr(METRIC));INV['required']=list(INV['properties'])
def shape(s):
    if 'enum' in s:return '<one of '+ '|'.join(str(x) for x in s['enum'])+'>'
    if s['type']=='object':return {k:shape(v) for k,v in s['properties'].items()}
    if s['type']=='array':return [shape(s['items'])]
    return '<'+('|'.join(s['type']) if isinstance(s['type'],list) else s['type'])+'>'
class InvalidOutput(ValueError):pass
class TransportFailure(RuntimeError):pass
def call(client,pid,phase,prompt,payload,schema,check=None):
    system=prompt+'\nOutput a JSON DATA INSTANCE, never a schema. All shown keys required. Unknown strings="", unknown numbers/booleans=null, empty arrays=[]. Angle brackets describe fields; do not echo them.\n'+packed(shape(schema))
    r=ds_call(client,pid,phase,system,payload)
    if r['status']!='complete':
        reason=r.get('audit',{}).get('finish_reason')
        if reason in ('length','max_tokens','max_output_tokens'):raise InvalidOutput('Provider output truncated: '+reason)
        raise TransportFailure('Provider request failed; do not split source for a transport failure')
    try:
        d=json.loads(r['content']);jsonschema.validate(d,schema)
        if check:check(d)
        return d
    except (ValueError,jsonschema.ValidationError) as e:raise InvalidOutput(str(e).split('\n')[0][:600])
def compact_sources(b):return [{k:s[k] for k in ('source_id','physical_page','kind','text')} for s in b['sources'] if s['kind'] not in ('archived_v190_table','archived_v190_table_row')]
def inv_check(d,b):
    arms={a['arm_id']:a for a in d['treatment_arms']};exps={e['experiment_id'] for e in d['experiments']};regions=[a['region_id'] for a in d['assets']]
    if len(arms)!=len(d['treatment_arms']) or any(a['experiment_id'] not in exps for a in arms.values()):raise ValueError('Arm/experiment registry mismatch')
    if set(regions)!={a['region_id'] for a in b['assets']} or len(regions)!=len(set(regions)):raise ValueError('Every input region needs one classification')
    for c in d['comparisons']:
        if c['treatment_arm_id'] not in arms or c['control_arm_id'] not in arms:raise ValueError('Undefined comparison arm')
    aliases=arm_aliases(d)
    for s in d['site_registry']:
        if location_has_armcode(s['site_name'],d):raise ValueError('Treatment labels are not geographic sites')
        if any(a not in arms for a in s['arm_ids']):raise ValueError('Unknown site arm reference')
    for s in d['stratum_registry']:
        if location_has_armcode(s['stratum_label'],d):raise ValueError('Treatment labels are not independent strata')
    for key,idkey in (('site_registry','site_id'),('stratum_registry','stratum_id'),('metric_registry','metric_id')):
        ids=[r[idkey] for r in d[key]]
        if len(ids)!=len(set(ids)) or '' in ids:raise ValueError('Registry IDs must be unique and nonempty')
def inventory(client,pid,b):
    payload={'read_only_screening_hints':b['stage1_read_only_hints'],'sources':compact_sources(b),'assets':[{k:a.get(k) for k in ('region_id','kind','physical_page','native_region_text','validation_warnings')} for a in b['assets']]}
    prompt=INVENTORY_PROMPT+'''\nCreate source-grounded, paper-wide registries before extracting values. site_registry is geographic location or a documented matched site pair, shared by treatment and control. Never put a treatment code into site_name or stratum_label. Keep separate site IDs for real districts. stratum_registry is for soil/rotation/real subgroup strata, not treatment labels. Empty/unknown location may use empty site_id in observations; do not invent a place. metric_registry fixes exactly one canonical outcome_metric, measurement_basis and source unit per scientifically distinct outcome/basis. Do not split the same SOC concentration into soil concentration versus surface soil wording; keep stock, concentration, change, volumetric water, gravimetric water, WFPS, laboratory conditioning and equivalent yield scientifically distinct. Include source-reported marginal-mean treatment arms separately from full factorial cells. For paired fields give explicit common site membership for both arms. Classify panels from one printed figure with the same table_figure_id and full caption. Modelled lines do not replace observed experimental points.'''
    try:return call(client,pid,'inventory',prompt,payload,INV,lambda d:inv_check(d,b))
    except InvalidOutput as e:
        save(OUT/'papers'/pid/'inventory_first_failure.json',{'error':str(e)})
        return call(client,pid,'inventory_validation_recovery',prompt,{**payload,'prior_error':str(e)},INV,lambda d:inv_check(d,b))
def observation_schema(inv):
    schema=copy.deepcopy(OBSERVATIONS);props=schema['properties']['observations']['items']['properties']
    for k in ('outcome_metric','measurement_basis'):props.pop(k)
    props.update(metric_id=enum(*[r['metric_id'] for r in inv['metric_registry']]),site_id=enum('',*[r['site_id'] for r in inv['site_registry']]),stratum_id=enum('',*[r['stratum_id'] for r in inv['stratum_registry']]))
    props['arm_id']=enum(*[r['arm_id'] for r in inv['treatment_arms']]);props['experiment_id']=enum(*[r['experiment_id'] for r in inv['experiments']]);schema['properties']['observations']['items']['required']=list(props)
    return schema
def validate_obs(d,inv,sources):
    arms={r['arm_id']:r for r in inv['treatment_arms']};metrics={r['metric_id']:r for r in inv['metric_registry']};sites={r['site_id']:r for r in inv['site_registry']}
    for r in d['observations']:
        if r['arm_id'] not in arms or r['experiment_id']!=arms[r['arm_id']]['experiment_id']:raise ValueError('Unknown/mismatched arm')
        if r['outcome_domain']!=metrics[r['metric_id']]['outcome_domain']:raise ValueError('Metric-domain mismatch')
        if r['site_id'] and sites[r['site_id']]['arm_ids'] and r['arm_id'] not in sites[r['site_id']]['arm_ids']:raise ValueError('Arm not assigned to this site')
        if r['mean_value'] is not None:
            matched=[{**e,'quote_match':True} for e in r['provenance'] if any(quote_match(e['quote'],s['text'],'table' in s['kind'])[0] for s in sources)]
            if not numeric_located({**r,'provenance':matched,'data_location_type':'table'}):raise ValueError('Mean not quoted within current target source; no reference-only numbers')
def hydrate(row,inv,b,region,kind,index):
    row=copy.deepcopy(row);site=next((s for s in inv['site_registry'] if s['site_id']==row.get('site_id')),None);st=next((s for s in inv['stratum_registry'] if s['stratum_id']==row.get('stratum_id')),None)
    row.update(site_name_reported=site['site_name'] if site else '',stratum_label_reported=st['stratum_label'] if st else '')
    row=normalize_row(row,inv);validate_locations([row],inv);bind_provenance(row,b)
    row.update(arm_observation_id=f"{b['paper_id']}:{region}:{index}",paper_id=b['paper_id'],data_location_type=kind,source_region_id=region,extractor='deepseek-flash-high-v3',extraction_method='archived_text_extraction');return row
def values(client,pid,inv,b):
    schema=observation_schema(inv);folder=OUT/'papers'/pid
    context={'arms':[{k:a.get(k) for k in ('arm_id','experiment_id','arm_label_reported','tillage_category','independent_n','n_unit','arm_estimand_type','marginal_over_factors')} for a in inv['treatment_arms']],'experiments':inv['experiments'],'site_registry':inv['site_registry'],'stratum_registry':inv['stratum_registry'],'metric_registry':inv['metric_registry']}
    plans=[('body','text',compact_sources(b))]
    for a in inv['assets']:
        if a['action']=='extract_table':plans.append((a['region_id'],'table',[s for s in b['sources'] if s['source_id']=='table_'+a['region_id']]))
    splits=[];errors=[];allrows=[]
    def extract(name,kind,sources,depth=0,header=''):
        payload={**context,'target_source':{'region_id':name,'kind':kind},'target_sources':sources,'column_header_only':header}
        try:
            d=call(client,pid,'values_'+name,TEXT_PROMPT+'\nUse the frozen metric/site/stratum registry IDs. Do not restate outcome_metric or measurement_basis. Printed site codes that are treatment names remain arm labels. Body extraction is all supplied body sources as one block; exclude values appearing only inside printed tables or figures. For table targets the entire supplied table is the extraction target. Preserve canonical metric and basis via metric_id across all chunks. No source outside target_sources may supply a mean.',payload,schema,lambda d:validate_obs(d,inv,sources))
            d['observations']=[hydrate(r,inv,b,name,kind,i) for i,r in enumerate(d['observations'])];save(folder/'text_parts'/f'{name}.json',d);return d['observations']
        except BudgetStop:raise
        except InvalidOutput as e:
            if depth>=4:errors.append({'source':name,'error':str(e),'depth':depth});return []
            units=sources;newheader=header
            if kind=='table' and len(sources)==1 and sources[0]['kind']=='archived_v190_table':
                parent=sources[0];units=[s for s in b['sources'] if s.get('parent_source_id')==parent['source_id']]
                from bs4 import BeautifulSoup
                trs=BeautifulSoup(parent['text'],'html.parser').find_all('tr');newheader=' | '.join(trs[0].stripped_strings) if trs else ''
            if len(units)>1:
                mid=len(units)//2;parts=[units[:mid],units[mid:]]
            elif units and len(units[0]['text'])>2500:
                text=units[0]['text'];mid=len(text)//2;cut=text.rfind('\n',0,mid);cut=cut if cut>len(text)//3 else mid;parts=[[{**units[0],'text':text[:cut]}],[{**units[0],'text':text[cut:]}]]
            else:errors.append({'source':name,'error':str(e),'depth':depth});return []
            splits.append({'source':name,'reason':str(e),'depth':depth,'split_after_real_failure':True})
            return extract(name+'_a',kind,parts[0],depth+1,newheader)+extract(name+'_b',kind,parts[1],depth+1,newheader)
    for name,kind,sources in plans:
        try:allrows+=extract(name,kind,sources)
        except BudgetStop as e:errors.append({'source':name,'error':str(e)});break
    # A successful left half survives when the right half hits its budget cap.
    # The completed leaf receipts are authoritative, even after stack unwinding.
    allrows=[r for p in sorted((folder/'text_parts').glob('*.json')) for r in read(p)['observations']]
    save(folder/'text_observations.json',allrows);save(folder/'split_audit.json',splits);return allrows,errors,splits
def one(client,paper):
    pid=paper['paper_id'];folder=OUT/'papers'/pid;start=time.monotonic()
    if (folder/'text_done.json').exists():return read(folder/'text_done.json')
    b=read(folder/'source_bundle.json')
    try:
        inv=inventory(client,pid,b);save(folder/'inventory_raw.json',inv)
        for group in ('experiments','treatment_arms','comparisons','assets','site_registry','stratum_registry','metric_registry'):
            for r in inv[group]:bind_provenance(r,b)
        bind_provenance(inv['paper'],b);save(folder/'inventory.json',inv)
        if inv['admission_confirmed'] and inv['treatment_arms'] and inv['metric_registry']:rows,errors,splits=values(client,pid,inv,b)
        else:rows=[];errors=[];splits=[];save(folder/'text_observations.json',[])
        result={'paper_id':pid,'status':'complete' if not errors else 'partial','observations':len(rows),'errors':errors,'actual_failure_splits':len(splits),'admission_confirmed':inv['admission_confirmed'],'admission_reason':inv['admission_reason'],'seconds':time.monotonic()-start,'original_figure_regions':sum(a['kind']=='figure' for a in b['assets']),'target_regions':sum(a['action']=='read_figure' for a in inv['assets'])}
    except Exception as e:result={'paper_id':pid,'status':'error','error':type(e).__name__+': '+str(e)[:600],'seconds':time.monotonic()-start}
    save(folder/'text_done.json',result);return result
def main():
    rows=read(OUT/'blind10_manifest.json')['papers'];assert len(rows)==10;client=ds_client();start=time.monotonic();done=[]
    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            for f in as_completed([pool.submit(one,client,r) for r in rows]):done.append(f.result());save(OUT/'text_progress.json',{'done':len(done),'total':10,'papers':done,**Budget().totals()})
    finally:client.close()
    save(OUT/'text_summary.json',{'papers':done,'wall_seconds':time.monotonic()-start,**Budget().totals()});print(packed({'statuses':dict(collections.Counter(r['status'] for r in done)),**Budget().totals()}))
if __name__=='__main__':main()
