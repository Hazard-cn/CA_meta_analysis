"""Generic cached-registry coverage repair for source-reported marginal arms."""
import copy,time
from concurrent.futures import ThreadPoolExecutor,as_completed
from common import *
from contracts import ARM,COMPARISON,OBSERVATIONS,obj,arr,enum,S,SS,BASE as PROMPT,TEXT_PROMPT
from text_retest import structured,validate_references,validate_target_evidence,header_only
from provenance import bind_provenance
from strata import infer_stratum

def run_one(client,pid):
    folder=OUT/'papers'/pid;dest=folder/'registry_repair_summary.json'
    if dest.exists():return read(dest)
    original=BASE/'papers'/pid
    if not (original/'inventory.json').exists() or not (original/'text_observations.json').exists():return {'paper_id':pid,'status':'not_required'}
    oldinv=read(original/'inventory.json');oldobs=read(original/'text_observations.json');oldarms={a['arm_id'] for a in oldinv['treatment_arms']}
    orphans=[r for r in oldobs if r['arm_id'] not in oldarms]
    if not orphans:return {'paper_id':pid,'status':'not_required'}
    start=time.monotonic();inv=read(folder/'inventory_raw.json');bundle=read(folder/'source_bundle.json');regions={r['source_region_id'] for r in orphans};sources=[s for s in bundle['sources'] if s['source_id'] in {'table_'+r for r in regions} or s['kind'] not in ('archived_v190_table','archived_v190_table_row')]
    arm_schema=copy.deepcopy(ARM);arm_schema['properties'].update(arm_estimand_type=enum('factorial_cell','marginal_mean'),marginal_over_factors=SS);arm_schema['required']=list(arm_schema['properties'])
    schema=obj({'additional_arms':arr(arm_schema),'additional_comparisons':arr(COMPARISON),'unresolved_registry_items':SS})
    payload={'sources':sources,'existing_experiments':inv['experiments'],'existing_arms':inv['treatment_arms'],'source_labels_missing_registry':[{'row_context':r['row_context'],'column_context':r['column_context'],'is_marginal_mean':r['is_marginal_mean'],'provenance':r['provenance']} for r in orphans]}
    def check(d):
        previous={a['arm_id'] for a in inv['treatment_arms']};new=[a['arm_id'] for a in d['additional_arms']];allarms=previous|set(new);exps={e['experiment_id'] for e in inv['experiments']}
        if len(new)!=len(set(new)) or previous&set(new):raise ValueError('Additional arm IDs must be new and unique')
        if any(a['experiment_id'] not in exps for a in d['additional_arms']):raise ValueError('Unknown experiment')
        if any(c['treatment_arm_id'] not in allarms or c['control_arm_id'] not in allarms for c in d['additional_comparisons']):raise ValueError('Comparison references unknown arm')
    data=structured(client,pid,'registry_coverage',PROMPT+'\nExtend the declared registry ONLY for source-reported treatment estimands missing from it. In factorial experiments, a main-effect mean is a distinct marginal-mean arm, never a factorial cell. Add marginal-over-factors explicitly. Fertilizer marginal arms spanning several tillage systems have unknown/mixed tillage, not NT or CT. Tillage marginal arms averaged over fertilizer may form actual tillage contrasts if the source supports them. Do not copy sample size from full cells into marginal arms or multiply n. Preserve common source evidence for the marginalization. Do not rewrite or duplicate existing arms. No hand assignment or invented treatment means.',payload,schema,check)
    save(folder/'inventory_before_registry_repair.json',inv)
    inv['treatment_arms']+=data['additional_arms'];inv['comparisons']+=data['additional_comparisons']
    # Cache a dedicated extended raw inventory; base schema remains compatible with
    # historical records while the extra estimand fields are locally validated above.
    save(folder/'inventory_raw_with_marginal_arms.json',inv)
    for group in ('experiments','treatment_arms','comparisons','assets'):
        for r in inv[group]:bind_provenance(r,bundle)
    bind_provenance(inv['paper'],bundle)
    schema=copy.deepcopy(OBSERVATIONS);props=schema['properties']['observations']['items']['properties'];props['arm_id']=enum(*[a['arm_id'] for a in inv['treatment_arms']]);props['experiment_id']=enum(*[e['experiment_id'] for e in inv['experiments']]);props.update(site_name_reported=S,stratum_label_reported=S);schema['properties']['observations']['items']['required']=list(props)
    requests=[]
    for region in sorted(regions):
        sid='table_'+region;rows=[s for s in bundle['sources'] if s.get('parent_source_id')==sid];parent=next(s for s in bundle['sources'] if s['source_id']==sid)
        for index in range(0,len(rows),3):requests.append((region,index,rows[index:index+3],header_only(parent['text'])))
    newrows=[];unresolved=[];errors=[]
    def part(job):
        region,index,sources,header=job;name=f'{region}_{index}'
        def validate(d):validate_references(d,inv['treatment_arms'],set(props['experiment_id']['enum']));validate_target_evidence(d,sources)
        d=structured(client,pid,'registry_values_'+name,TEXT_PROMPT+'\nA marginal main-effect row MUST bind to the explicitly defined marginal arm and set is_marginal_mean=true. Never attach it to a factorial cell. Source headers are context only; extract only supplied target rows. Preserve site/stratum labels.',{'known_experiments':inv['experiments'],'known_arms':inv['treatment_arms'],'target_source':{'kind':'table','region_id':region},'target_sources':sources,'table_header_reference_only':header},schema,validate)
        for i,r in enumerate(d['observations']):
            bind_provenance(r,bundle);infer_stratum(r,bundle);r.update(arm_observation_id=f'{pid}:registry:{name}:{i}',paper_id=pid,data_location_type='table',source_region_id=region,extractor='deepseek-flash-high-v2',extraction_method='archived_text_extraction')
        save(folder/'registry_text_parts'/f'{name}.json',d);return d
    with ThreadPoolExecutor(max_workers=12) as pool:
        for f in as_completed([pool.submit(part,j) for j in requests]):
            try:d=f.result();newrows.extend(d['observations']);unresolved.extend(d['unresolved_items'])
            except Exception as e:errors.append(type(e).__name__+': '+str(e)[:300])
    existing=read(folder/'text_observations.json');save(folder/'text_observations_before_registry_repair.json',existing)
    retained=[r for r in existing if not any(r['source_region_id']==region or r['source_region_id'].startswith(region+'_') for region in regions)]
    combined=retained+newrows;validate_references({'observations':combined},inv['treatment_arms'],set(props['experiment_id']['enum']))
    save(folder/'inventory.json',inv);save(folder/'text_observations.json',combined)
    result={'paper_id':pid,'status':'complete' if not errors else 'partial','old_orphans':len(orphans),'added_marginal_arms':len(data['additional_arms']),'added_comparisons':len(data['additional_comparisons']),'affected_table_regions':sorted(regions),'reextracted_table_observations':len(newrows),'marginal_observations':sum(r['is_marginal_mean'] is True for r in newrows),'unbound_observations':0,'total_text_observations':len(combined),'errors':errors,'unresolved_items':unresolved,'seconds':time.monotonic()-start};save(dest,result);return result

def main():
    client=ds_client(24576);start=time.monotonic();results=[]
    try:
        for pid in read(OUT/'task_scope.json')['text_retest_ids']:results.append(run_one(client,pid))
    finally:client.close()
    save(OUT/'registry_repair_summary.json',{'papers':results,'wall_seconds':time.monotonic()-start,**Budget().totals()});print(packed([{k:v for k,v in r.items() if k!='unresolved_items'} for r in results]))
if __name__=='__main__':main()
