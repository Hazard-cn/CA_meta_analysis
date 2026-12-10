"""Audit target-row boundaries; retry only chunks that leaked reference values."""
import copy,time
from concurrent.futures import ThreadPoolExecutor,as_completed
from common import *
from contracts import OBSERVATIONS,enum,S,TEXT_PROMPT
from text_retest import structured,validate_references,validate_target_evidence,header_only
from provenance import bind_provenance
from strata import infer_stratum

def active_parts(pid):
    folder=OUT/'papers'/pid;summary=read(folder/'registry_repair_summary.json') if (folder/'registry_repair_summary.json').exists() else {};regions=summary.get('affected_table_regions',[])
    files=[p for p in (folder/'text_parts').glob('*.json') if not any(p.stem.startswith(r+'_') for r in regions)]
    files+=list((folder/'registry_text_parts').glob('*.json'))
    return [p for p in files if not any(q!=p and q.parent==p.parent and q.stem.startswith(p.stem+'_') for q in files)]

def payload_for(pid,p):
    phase=('registry_values_' if p.parent.name=='registry_text_parts' else 'values_')+p.stem
    folder=OUT/'requests'/pid
    for name in (phase+'_try2',phase+'_try1'):
        if (folder/name/'validated.json').exists():return read(folder/name/'request.json')['content']
    raise ValueError('No validated request for part '+phase)

def audit():
    result=[]
    for pid in read(OUT/'task_scope.json')['text_retest_ids']:
        for p in active_parts(pid):
            data=read(p);payload=payload_for(pid,p)
            try:validate_target_evidence(data,payload['target_sources']);status='pass';reason=''
            except ValueError as e:status='retry_needed';reason=str(e)
            result.append({'paper_id':pid,'part_path':str(p),'status':status,'reason':reason,'observations':len(data['observations'])})
    save(OUT/'target_scope_audit_before.json',result);return result

def main():
    start=time.monotonic();checks=audit();bad=[r for r in checks if r['status']!='pass'];client=ds_client(24576);results=[]
    def fix(rec):
        pid=rec['paper_id'];p=Path(rec['part_path']);payload=payload_for(pid,p);folder=OUT/'papers'/pid;inv=read(folder/'inventory.json');bundle=read(folder/'source_bundle.json')
        header=payload.get('table_header_reference_only')
        if isinstance(header,str):payload['table_header_reference_only']=header_only(header)
        elif isinstance(header,list):
            for h in header:
                if 'header_context' in h:h['header_context']=header_only(h['header_context'])
        payload['known_arms']=inv['treatment_arms'];payload['known_experiments']=inv['experiments'];payload.pop('validation_feedback',None)
        schema=copy.deepcopy(OBSERVATIONS);props=schema['properties']['observations']['items']['properties'];props['arm_id']=enum(*[a['arm_id'] for a in inv['treatment_arms']]);props['experiment_id']=enum(*[e['experiment_id'] for e in inv['experiments']]);props.update(site_name_reported=S,stratum_label_reported=S);schema['properties']['observations']['items']['required']=list(props)
        def validate(d):validate_references(d,inv['treatment_arms'],set(props['experiment_id']['enum']));validate_target_evidence(d,payload['target_sources'])
        data=structured(client,pid,'values_targetscope_'+p.parent.name+'_'+p.stem,TEXT_PROMPT+'\nOnly target_sources provide extractable means. All source quotes carrying a mean must match the supplied target rows. Header/context means must not be copied. Empty result is required for header-only or ANOVA-only target rows. Use declared marginal arms for main-effect means, with is_marginal_mean=true.',payload,schema,validate)
        registry=p.parent.name=='registry_text_parts';kind='table' if registry or not p.stem.startswith('body_') else 'text';region=payload['target_source']['region_id']
        for i,r in enumerate(data['observations']):
            bind_provenance(r,bundle);infer_stratum(r,bundle);r.update(arm_observation_id=f'{pid}:targetscope:{p.stem}:{i}',paper_id=pid,data_location_type=kind,source_region_id=region,extractor='deepseek-flash-high-v2',extraction_method='archived_text_extraction')
        save(folder/'before_target_scope_repair'/p.parent.name/p.name,read(p));save(p,data)
        return {**rec,'status':'repaired','new_observations':len(data['observations'])}
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for f in as_completed([pool.submit(fix,r) for r in bad]):results.append(f.result())
    finally:client.close()
    for pid in read(OUT/'task_scope.json')['text_retest_ids']:
        folder=OUT/'papers'/pid;rows=[]
        for p in active_parts(pid):
            data=read(p);payload=payload_for(pid,p);validate_target_evidence(data,payload['target_sources']);rows+=data['observations']
        save(folder/'text_observations_before_target_scope_repair.json',read(folder/'text_observations.json'));save(folder/'text_observations.json',rows)
    save(OUT/'target_scope_repair_summary.json',{'checked_chunks':len(checks),'repaired_chunks':len(bad),'results':results,'wall_seconds':time.monotonic()-start,**Budget().totals()});print(packed({'checked':len(checks),'repaired':len(bad),**Budget().totals()}))
if __name__=='__main__':
    import sys
    if '--audit-only' in sys.argv:print(packed([r for r in audit() if r['status']!='pass']))
    else:main()
