"""Bounded source-chunk retries; three papers from authorized data manifest only."""
import copy,json,time,collections
from concurrent.futures import ThreadPoolExecutor,as_completed
import jsonschema
from common import *
from contracts import *
from provenance import bind_provenance
from strata import infer_stratum
from bs4 import BeautifulSoup
from provenance import quote_match
from gate import numeric_located
import re
class ChunkSplitRequired(ValueError):pass

def header_only(text):
    selected=[]
    for tr in BeautifulSoup(text,'html.parser').find_all('tr'):
        cells=[c.get_text(' ',strip=True) for c in tr.find_all(['td','th'],recursive=False)]
        if not cells:continue
        label=cells[0].strip()
        numeric=sum(bool(re.match(r'^\s*\$?\s*[-+−]?\d',c)) for c in cells[1:])
        if label and numeric and not re.fullmatch(r'treatment|year|season|depth|date|crop|variable|parameter',label,re.I):break
        selected.append(str(tr))
        if len(selected)>=6:break
    return '<table>'+''.join(selected)+'</table>'

def validate_target_evidence(data,sources):
    for r in data.get('observations',[]):
        if r.get('mean_value') is None:continue
        bound=[]
        for e in r.get('provenance',[]):
            if any(quote_match(e['quote'],s['text'],'table' in s.get('kind',''))[0] for s in sources):bound.append({**e,'quote_match':True})
        if not numeric_located({**r,'provenance':bound,'data_location_type':'table'}):
            raise ValueError('Mean lacks a numeric quote in target_sources; never extract header-only or context-only values: '+r['arm_id'])

def shape(s):
    if 'enum' in s:return '<one of '+ '|'.join(str(x) for x in s['enum'])+'>'
    t=s['type']
    if t=='object':return {k:shape(v) for k,v in s['properties'].items()}
    if t=='array':return [shape(s['items'])]
    return '<'+('|'.join(t) if isinstance(t,list) else t)+'>'

def structured(client,pid,phase,prompt,payload,schema,check=None):
    errors=[]
    system=prompt+'\nReturn a JSON DATA INSTANCE, never a JSON Schema. All keys below are required. Angle-bracket descriptions are field instructions, not literal values. Unknown string="", unknown number/boolean=null, absent array=[]. Never output properties/required/additionalProperties/type as schema keywords.\nOutput data shape: '+packed(shape(schema))
    for attempt in range(2):
        try:
            r=ds_call(client,pid,phase+f'_try{attempt+1}',system,{**payload,'validation_feedback':errors[-1:]},24576)
            x=json.loads(r['content']);jsonschema.validate(x,schema)
            if check:check(x)
            save(OUT/'requests'/pid/(phase+f'_try{attempt+1}')/'validated.json',x);return x
        except BudgetStop:raise
        except (RuntimeError,ValueError,json.JSONDecodeError,jsonschema.ValidationError) as e:
            errors.append(str(e).split('\n')[0][:900])
            receipt=OUT/'requests'/pid/(phase+f'_try{attempt+1}')/'response.json'
            if phase.startswith('values_') and receipt.exists() and read(receipt).get('audit',{}).get('finish_reason')=='length':
                raise ChunkSplitRequired('Truncated data chunk must be split; do not repeat the same oversized request')
    raise ValueError('Bounded chunk validation failed: '+packed(errors))

def compact_sources(bundle):
    return [{k:s[k] for k in ('source_id','physical_page','kind','text')} for s in bundle['sources'] if s['kind'] not in ('archived_v190_table','archived_v190_table_row')]

def validate_references(x,arms,exps):
    armmap={a['arm_id']:a['experiment_id'] for a in arms}
    for r in x.get('observations',[]):
        if r['arm_id'] not in armmap:raise ValueError('Undefined arm_id '+r['arm_id'])
        if r['experiment_id']!=armmap[r['arm_id']] or r['experiment_id'] not in exps:raise ValueError('Arm/experiment reference mismatch')

def metadata(client,pid,bundle):
    extended=OUT/'papers'/pid/'inventory_raw_with_marginal_arms.json'
    if extended.exists():return read(extended),True
    current=OUT/'papers'/pid/'inventory_raw.json'
    if current.exists():return read(current),True
    old=BASE/'papers'/pid/'inventory_raw.json'
    if old.exists():
        x=read(old);jsonschema.validate(x,INVENTORY);return x,True
    body=compact_sources(bundle);common={'read_only_screening_hints':bundle['stage1_read_only_hints'],'sources':body}
    core=obj({k:INVENTORY['properties'][k] for k in ('paper','experiments','admission_confirmed','admission_reason','source_limitations')})
    inv=structured(client,pid,'metadata_core',BASE_PROMPT+'\nExtract only paper and experiments, including survey design and original per-arm n evidence. No asset list or treatment table in this call.',common,core)
    inv.update(treatment_arms=[],comparisons=[],assets=[])
    for i,exp in enumerate(inv['experiments']):
        arm_schema=obj({'treatment_arms':arr(copy.deepcopy(ARM))});arm_schema['properties']['treatment_arms']['items']['properties']['experiment_id']=enum(exp['experiment_id'])
        data=structured(client,pid,f'metadata_arms_{i}',BASE_PROMPT+'\nList every reported treatment arm for this one experiment only. IDs must be unique and stable; factorial cells and source-reported main-effect marginal means need distinct arms. Explicitly mark arm_estimand_type and marginal_over_factors. A marginal row must never be assigned to a factorial cell. Do not invent or multiply sample size.',{**common,'target_experiment':exp},arm_schema)
        inv['treatment_arms'].extend(data['treatment_arms'])
    armids=[a['arm_id'] for a in inv['treatment_arms']]
    if len(armids)!=len(set(armids)):raise ValueError('Duplicate treatment IDs')
    if armids:
        cs=copy.deepcopy(COMPARISON)
        for k in ('treatment_arm_id','control_arm_id'):cs['properties'][k]=enum(*armids)
        data=structured(client,pid,'metadata_comparisons',BASE_PROMPT+'\nConstruct only actual noninversion/no/reduced tillage versus inversion tillage contrasts from the declared arms. Preserve independent survey n and intervention balance.',{**common,'experiments':inv['experiments'],'known_arms':inv['treatment_arms']},obj({'comparisons':arr(cs)}));inv['comparisons']=data['comparisons']
    assets=bundle['assets']
    for start in range(0,len(assets),5):
        chunk=assets[start:start+5];ids={a['region_id'] for a in chunk}
        schema=obj({'assets':arr(ASSET)})
        def check(data):
            got=[a['region_id'] for a in data['assets']]
            if len(got)!=len(ids) or set(got)!=ids:raise ValueError('Each target region must appear exactly once')
        data=structured(client,pid,f'assets_{start}',INVENTORY_PROMPT,{**common,'target_regions':[{k:a.get(k) for k in ('region_id','kind','physical_page','native_region_text','source_id','validation_warnings')} for a in chunk],'declared_arms':[{k:a[k] for k in ('arm_id','experiment_id','arm_label_reported')} for a in inv['treatment_arms']]},schema,check)
        inv['assets'].extend(data['assets'])
    jsonschema.validate(inv,INVENTORY);return inv,False

BASE_PROMPT=BASE if isinstance(BASE,str) else ''
# contracts.BASE is a prompt, common.BASE is a path. Keep the names distinct.
from common import BASE as BASE_DIR
from contracts import BASE as BASE_PROMPT
BASE=BASE_DIR

def one(client,pid):
    folder=OUT/'papers'/pid;folder.mkdir(parents=True,exist_ok=True);start=time.monotonic()
    if (folder/'text_done.json').exists():
        previous=read(folder/'text_done.json')
        if previous['status']=='complete':return previous
        save(folder/'text_done_before_chunk_recovery.json',previous)
    bundle=read(BASE/'papers'/pid/'source_bundle.json');save(folder/'source_bundle.json',bundle)
    try:
        inv,reused=metadata(client,pid,bundle);save(folder/'inventory_raw.json',inv)
        for group in ('experiments','treatment_arms','comparisons','assets'):
            for r in inv[group]:bind_provenance(r,bundle)
        bind_provenance(inv['paper'],bundle);save(folder/'inventory.json',inv)
        if not inv['admission_confirmed']:raise ValueError('Entry not confirmed: '+inv['admission_reason'])
        schema=copy.deepcopy(OBSERVATIONS);props=schema['properties']['observations']['items']['properties']
        props['arm_id']=enum(*[a['arm_id'] for a in inv['treatment_arms']]);props['experiment_id']=enum(*[e['experiment_id'] for e in inv['experiments']])
        for k in ('site_name_reported','stratum_label_reported'):props[k]={'type':'string'}
        schema['properties']['observations']['items']['required']=list(props)
        context={'known_experiments':inv['experiments'],'known_arms':inv['treatment_arms']}
        # Relevant short definitions stay in metadata provenance; never resend whole body per table.
        plans=[];body=compact_sources(bundle)
        for i in range(0,len(body),3):plans.append(('body_'+str(i),'text',body[i:i+3],[]))
        for asset in inv['assets']:
            if asset['action']!='extract_table':continue
            sid='table_'+asset['region_id'];parent=next((s for s in bundle['sources'] if s['source_id']==sid),None)
            rows=[s for s in bundle['sources'] if s.get('parent_source_id')==sid]
            for i in range(0,len(rows),3):plans.append((asset['region_id']+'_'+str(i),'table',rows[i:i+3],[{'source_id':sid,'caption':asset['caption'],'header_context':header_only(parent['text']) if parent else ''}]))
        observations=[];errors=[]
        def part(plan,depth=0):
            name,kind,sources,header=plan
            payload={**context,'target_source':{'region_id':name,'kind':kind},'target_sources':sources,'table_header_reference_only':header}
            try:
                def validate(d):validate_references(d,inv['treatment_arms'],set(props['experiment_id']['enum']));validate_target_evidence(d,sources)
                data=structured(client,pid,'values_'+name,TEXT_PROMPT+'\nOnly target_sources rows may supply means. Header reference is not an extra extraction target. Explicitly output site_name_reported and stratum_label_reported. Undefined arms are forbidden; record unresolved_items without an observation when binding is not possible.',payload,schema,validate)
                for i,r in enumerate(data['observations']):
                    bind_provenance(r,bundle);infer_stratum(r,bundle);r.update(arm_observation_id=f'{pid}:{name}:{i}',paper_id=pid,data_location_type=kind,source_region_id=name,extractor='deepseek-flash-high-v2',extraction_method='archived_text_extraction')
                save(folder/'text_parts'/f'{name}.json',data);return data['observations'],[]
            except BudgetStop:raise
            except Exception as e:
                if depth<5 and len(sources)>1:
                    mid=len(sources)//2;a,ae=part((name+'_a',kind,sources[:mid],header),depth+1);b,be=part((name+'_b',kind,sources[mid:],header),depth+1);return a+b,ae+be
                if depth<5 and len(sources)==1 and len(sources[0].get('text',''))>3000:
                    source=sources[0];text=source['text'];mid=len(text)//2
                    # Keep provenance source_id and physical page unchanged. The full
                    # original source remains in the read-only bundle for quote binding.
                    breaks=[text.rfind('\n',0,mid),text.rfind('. ',0,mid),text.rfind(' ',0,mid)]
                    cut=next((i+1 for i in breaks if i>len(text)//3),mid)
                    a,ae=part((name+'_a',kind,[{**source,'text':text[:cut]}],header),depth+1);b,be=part((name+'_b',kind,[{**source,'text':text[cut:]}],header),depth+1);return a+b,ae+be
                return [],[{'chunk':name,'error':str(e)[:600]}]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for f in as_completed([pool.submit(part,p) for p in plans]):
                rows,err=f.result();observations.extend(rows);errors.extend(err)
        validate_references({'observations':observations},inv['treatment_arms'],{e['experiment_id'] for e in inv['experiments']})
        save(folder/'text_observations.json',observations)
        jobs=[{'paper_id':pid,'asset':next(a for a in bundle['assets'] if a['region_id']==p['region_id']),'plan':p,'known_arms':inv['treatment_arms'],'known_experiments':inv['experiments']} for p in inv['assets'] if p['action']=='read_figure'];save(folder/'figure_jobs.json',jobs)
        result={'paper_id':pid,'status':'complete' if not errors else 'partial','inventory_cache_reused':reused,'observations':len(observations),'orphan_observations':0,'chunks':len(plans),'errors':errors,'figures_filtered':len(jobs),'seconds':time.monotonic()-start}
    except Exception as e:result={'paper_id':pid,'status':'error','error':type(e).__name__+': '+str(e)[:900],'seconds':time.monotonic()-start}
    save(folder/'text_done.json',result);return result

def main():
    assert (OUT/'step1_offline/summary.json').exists()
    scope=read(OUT/'task_scope.json');pids=scope['text_retest_ids'];assert len(pids)==3 and scope['full_batch_frozen']
    client=ds_client(24576);start=time.monotonic();done=[]
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for f in as_completed([pool.submit(one,client,p) for p in pids]):
                done.append(f.result());save(OUT/'text_progress.json',{'papers':done,**Budget().totals()})
        from registry_repair import run_one
        repairs=[run_one(client,r['paper_id']) for r in done if r['status']=='complete']
        save(OUT/'registry_repair_summary.json',{'papers':repairs,**Budget().totals()})
    finally:client.close()
    save(OUT/'text_retest_summary.json',{'papers':done,'wall_seconds':time.monotonic()-start,**Budget().totals()});print(packed(done))
if __name__=='__main__':main()
