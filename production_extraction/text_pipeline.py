"""12-worker blind text extraction and figure filtering. No vision or OCR calls."""
from concurrent.futures import ThreadPoolExecutor,as_completed
from collections import Counter
from pathlib import Path
import copy,json,re,time,unicodedata
import jsonschema
from bs4 import BeautifulSoup
from common import *
from contracts import INVENTORY,OBSERVATIONS,INVENTORY_PROMPT,TEXT_PROMPT
from sources import prepare_one

def canonical(text):
    text=BeautifulSoup(text,'html.parser').get_text(' ') if '<td' in text or '<table' in text else text
    text=unicodedata.normalize('NFKC',text).replace('\u00ad','')
    text=re.sub(r'(?<=\w)-\s*\n\s*(?=\w)','',text)
    text=re.sub(r'(?<=[^\W\d_])[-‐‑–](?=[^\W\d_])','',text)
    return re.sub(r'\s+','',text).casefold()
def bind_provenance(row,bundle):
    sources={x['source_id']:x for x in bundle['sources']};bound=[]
    for e in row.get('provenance',[]):
        src=sources.get(e['source_id']);quote=canonical(e['quote'])
        matched=bool(src and len(quote)>=4 and quote in canonical(src['text']))
        if not matched and len(quote)>=12:
            hits=[s for s in sources.values() if quote in canonical(s['text'])]
            if len(hits)==1:src=hits[0];e['model_source_id']=e['source_id'];e['source_id']=src['source_id'];matched=True
        bound.append({**e,'physical_page':src['physical_page'] if src else None,'source_pdf_sha256':bundle['pdf_sha256'],'quote_match':matched,'source_artifact':src.get('artifact_path') if src else None})
    row['provenance']=bound;row['source_pdf_sha256']=bundle['pdf_sha256'];row['source_accuracy_verified']=False
    row['source_evidence_located']=bool(bound) and all(x['quote_match'] for x in bound)
    return row
def structured(client,pid,phase,prompt,payload,schema,validator=None):
    failures=[]
    for attempt in range(2):
        system=prompt+'\n完整JSON Schema（字段全部必需，null需明确填写）：'+packed(schema)
        data=payload if attempt==0 else {**payload,'prior_structure_failure_NOT_EVIDENCE':failures[-1]}
        response=ds_call(client,pid,phase+f'_attempt{attempt+1}',system,data,32768)
        try:
            result=json.loads(response['content']);metadata={}
            if set(result)-set(schema['properties'])=={'type'} and result['type'] in ('object','json_object'):metadata={'type':result.pop('type')}
            jsonschema.validate(result,schema)
            if validator:validator(result)
            save(OUT/'requests'/pid/(phase+f'_attempt{attempt+1}')/'validated.json',{'result':result,'format_metadata_removed':metadata,'strict_schema_passed':True})
            return result
        except (json.JSONDecodeError,jsonschema.ValidationError,ValueError) as e:
            failures.append(str(e).split('\n')[0][:1500])
    raise ValueError('Strict schema/coverage failed after uniform retry: '+str(failures))
def inventory_input(bundle):
    return {'read_only_screening_hints':bundle['stage1_read_only_hints'],'sources':bundle['sources'],'assets':[{k:a.get(k) for k in ['region_id','kind','physical_page','native_region_text','source_id','validation_warnings','archive_flags']} for a in bundle['assets']],'source_limitations':bundle['source_gaps']}
def one(r,client):
    pid=r['paper_id'];folder=OUT/'papers'/pid;folder.mkdir(parents=True,exist_ok=True)
    if (folder/'text_done.json').exists():return read(folder/'text_done.json')
    begin=time.monotonic();save(folder/'blind_start.json',{'utc':utc(),'paper_id':pid,'no_human_intervention':True})
    try:
        bundle=prepare_one(r);expected={a['region_id'] for a in bundle['assets']}
        def check_inventory(x):
            got=[a['region_id'] for a in x['assets']]
            if set(got)!=expected or len(got)!=len(set(got)):raise ValueError('Every input region must be classified exactly once, with no invented region IDs')
            arms=[a['arm_id'] for a in x['treatment_arms']];exps=[e['experiment_id'] for e in x['experiments']]
            if len(arms)!=len(set(arms)) or len(exps)!=len(set(exps)):raise ValueError('Duplicate local arm or experiment IDs')
            if any(a['experiment_id'] not in exps for a in x['treatment_arms']):raise ValueError('Unknown experiment reference')
            if any(c['treatment_arm_id'] not in arms or c['control_arm_id'] not in arms for c in x['comparisons']):raise ValueError('Unknown comparison arm')
        inv=structured(client,pid,'inventory',INVENTORY_PROMPT,inventory_input(bundle),INVENTORY,check_inventory)
        save(folder/'inventory_raw.json',inv)
        if not inv['admission_confirmed']:
            result={'status':'admission_unresolved_or_rejected','reason':inv['admission_reason'],'seconds':time.monotonic()-begin};save(folder/'text_done.json',result);return result
        for group in ['experiments','treatment_arms','comparisons','assets']:
            for row in inv[group]:bind_provenance(row,bundle)
        bind_provenance(inv['paper'],bundle);save(folder/'inventory.json',inv)
        text_sources=[s for s in bundle['sources'] if s['kind'] not in ('archived_v190_table','archived_v190_table_row')]
        context={'known_experiments':inv['experiments'],'known_arms':inv['treatment_arms'],'sources':text_sources}
        plans=[{'source_id':'body','region_id':'body','table_figure_id':'text','kind':'text'}]
        plans.extend({'source_id':'table_'+a['region_id'],**a} for a in inv['assets'] if a['action']=='extract_table')
        observations=[];errors=[]
        for plan in plans:
            source_id=plan['source_id'];target=[s for s in bundle['sources'] if s['source_id']==source_id or s.get('parent_source_id')==source_id]
            payload={**context,'target_source':plan,'target_table_sources':target}
            try:
                data=structured(client,pid,'values_'+plan['region_id'],TEXT_PROMPT,payload,OBSERVATIONS)
                for n,row in enumerate(data['observations'],1):
                    row=bind_provenance(row,bundle);row.update(arm_observation_id=f"{pid}:{plan['region_id']}:{n}",paper_id=pid,data_location_type=plan['kind'],source_region_id=plan['region_id'],extractor='deepseek-flash-high',extraction_method='archived_text_extraction')
                    observations.append(row)
                save(folder/'text_parts'/f"{plan['region_id']}.json",data)
            except Exception as e:errors.append({'region':plan['region_id'],'error':type(e).__name__+': '+str(e)[:300]})
        save(folder/'text_observations.json',observations)
        jobs=[];lookup={a['region_id']:a for a in bundle['assets']}
        for plan in inv['assets']:
            if plan['action']=='read_figure':jobs.append({'paper_id':pid,'asset':lookup[plan['region_id']],'plan':plan,'known_experiments':inv['experiments'],'known_arms':inv['treatment_arms']})
        save(folder/'figure_jobs.json',jobs)
        result={'paper_id':pid,'status':'complete' if not errors else 'partial','text_observations':len(observations),'figures_before_filter':sum(a['kind']=='figure' for a in bundle['assets']),'target_figures_after_filter':len(jobs),'table_targets':len(plans)-1,'errors':errors,'seconds':time.monotonic()-begin,'source_accuracy_verified':False};save(folder/'text_done.json',result);return result
    except Exception as e:
        result={'paper_id':pid,'status':'error','error':type(e).__name__+': '+str(e)[:1000],'seconds':time.monotonic()-begin};save(folder/'text_done.json',result);return result
def main():
    manifest=read(OUT/'blind25_manifest.json');rows=manifest['papers'];assert len(rows)==25 and manifest['old50_pdf_overlap']==0 and not manifest['full_batch_authorized']
    save(OUT/'production_code_freeze.json',{'utc':utc(),'code_hashes':{p.name:sha256(p) for p in Path(__file__).parent.glob('*.py')},'manifest_sha256':sha256(OUT/'blind25_manifest.json'),'sample_size':25,'manual_paper_edits_allowed':False})
    client=ds_client(32768);done=[];start=time.monotonic();Budget()
    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            for f in as_completed([pool.submit(one,r,client) for r in rows]):
                done.append(f.result());save(OUT/'text_progress.json',{'done':len(done),'total':25,'statuses':dict(Counter(x['status'] for x in done)),**Budget().totals()})
    finally:client.close()
    jobs=[]
    for r in rows:
        p=OUT/'papers'/r['paper_id']/'figure_jobs.json'
        if p.exists():jobs.extend(read(p))
    save(OUT/'filtered_figure_jobs.json',jobs);save(OUT/'text_run_summary.json',{'started_to_finished_seconds':time.monotonic()-start,'papers':done,'figure_jobs':len(jobs),'ocr_rerun':False,**Budget().totals()})
    print(packed({'papers':len(done),'statuses':dict(Counter(x['status'] for x in done)),'figure_jobs':len(jobs),**Budget().totals()}))
if __name__=='__main__':main()
