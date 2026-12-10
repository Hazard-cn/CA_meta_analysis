"""Filtered crops only; independent direct Terra and predeclared Luna escalation."""
import base64,copy,json,random,time
from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor,as_completed
import httpx,jsonschema
from openai import OpenAI,APIStatusError
from common import *
from contracts import OBSERVATIONS,VISION_PROMPT
from sources import figure_image
from text_pipeline import bind_provenance

LUNA='gpt-6-luna';TERRA='gpt-6.1-terra';MAX_OUTPUT=24576
POLICY={'seed':20261124,'comparison_papers':9,'workers':4,'initial_model':LUNA,'escalation_model':TERRA,'reasoning':'medium','max_output_tokens':MAX_OUTPUT,'escalate_if':['no_observations','unresolved_items','uncertain_mean','uncertain_error','quality_flags','invalid_arm','unlocated_evidence','missing_reading_interval'],'comparison_is_not_ground_truth':True}

def request(client,job,model):
    pid=job['paper_id'];rid=job['asset']['region_id'];folder=OUT/'vision_requests'/pid/rid/model
    response_file=folder/'response.json'
    if response_file.exists():return read(response_file)
    start=time.monotonic();bundle=read(OUT/'papers'/pid/'source_bundle.json');crop,method=figure_image(bundle,job['asset']);digest=sha256(crop)
    pages={job['asset']['physical_page']};context=[s for s in bundle['sources'] if s['kind'] not in ('archived_v190_table','archived_v190_table_row') and (s['physical_page'] in pages or any(w in s['text'].lower() for w in ['standard error','standard deviation','replicat','随机','重复']))]
    payload={'target':job['plan'],'known_arms':job['known_arms'],'known_experiments':job['known_experiments'],'sources':context,'source_pdf_sha256':bundle['pdf_sha256']}
    body=[{'role':'user','content':[{'type':'input_text','text':packed(payload)},{'type':'input_image','image_url':'data:image/png;base64,'+base64.b64encode(crop.read_bytes()).decode(),'detail':'high'}]}]
    args={'model':model,'instructions':VISION_PROMPT,'input':body,'reasoning':{'effort':'medium'},'text':{'format':{'type':'json_schema','name':'target_figure_observations','schema':OBSERVATIONS,'strict':True}},'tools':[],'truncation':'disabled'}
    counted=client.responses.input_tokens.count(**args).model_dump(mode='json');tokens=counted['input_tokens'];assert tokens+4096<272000
    sig=hashtext(model+packed(payload)+digest+VISION_PROMPT+packed(OBSERVATIONS));key=pid+'/vision/'+rid+'/'+model+'/'+sig[:16]
    reserved=((tokens+4096)*OPENAI_PRICES[model][2]+MAX_OUTPUT*OPENAI_PRICES[model][3])*FX_BUDGET/1e6
    budget=Budget();budget.reserve(key,reserved,'openai','vision_'+model,pid)
    save(folder/'request.json',{'model':model,'input_hash':sig,'payload':payload,'crop_path':str(crop),'crop_sha256':digest,'crop_method':method,'input_count':counted,'max_output_tokens':MAX_OUTPUT,'reserved_cny':reserved,'started_utc':utc(),'reasoning_effort':'medium'})
    receipt={};response=None
    try:
        response=client.responses.create(**args,max_output_tokens=MAX_OUTPUT,store=False,service_tier='default',prompt_cache_key='ca_blind25_figure_v1')
        receipt=response.model_dump(mode='json');usage=receipt.get('usage');usd=openai_cost(model,usage) if usage else None
        budget.settle(key,{'response_id':receipt.get('id'),'usage':usage,'status':receipt.get('status'),'service_tier':receipt.get('service_tier')},usd*FX_ACTUAL if usd is not None else None,usd)
        save(folder/'provider_receipt.json',receipt)
        if response.status!='completed':raise ValueError('Incomplete model output')
        data=json.loads(response.output_text);jsonschema.validate(data,OBSERVATIONS)
        for i,row in enumerate(data['observations'],1):
            bind_provenance(row,bundle)
            row.update(arm_observation_id=f'{pid}:{rid}:{model}:{i}',paper_id=pid,data_location_type='figure',source_region_id=rid,extractor=model,extraction_method='visual_digitization',crop_path=str(crop),crop_sha256=digest)
        result={'status':'complete','data':data,'usd':usd,'cny':usd*FX_ACTUAL,'seconds':time.monotonic()-start,'crop_path':str(crop),'crop_sha256':digest,'model':model}
    except Exception as exc:
        state=next(r['state'] for r in budget.records() if r['request_key']==key)
        if state=='reserved':
            rejected=isinstance(exc,APIStatusError) and exc.status_code in (400,401,403,404,422,429)
            budget.settle(key,{'error_type':type(exc).__name__,'http_status':getattr(exc,'status_code',None)},0 if rejected else None,0 if rejected else None)
        result={'status':'error','error_type':type(exc).__name__,'seconds':time.monotonic()-start,'model':model,'provider_status':receipt.get('status')}
    save(response_file,result);return result

def escalation_reason(result,job):
    if result['status']!='complete':return ['initial_call_failed']
    data=result['data'];rows=data['observations'];reasons=[];arms={a['arm_id'] for a in job['known_arms']}
    if not rows:reasons.append('no_observations')
    if data['unresolved_items']:reasons.append('unresolved_items')
    for r in rows:
        if r['mean_status']!='read':reasons.append('uncertain_mean')
        if r['error_status'] in ('ambiguous','unreadable') or (r['uncertainty_value'] is not None and r['uncertainty_type']=='unknown'):reasons.append('uncertain_error')
        if r['quality_flags']:reasons.append('quality_flags')
        if r['arm_id'] not in arms:reasons.append('invalid_arm')
        if not r['source_evidence_located']:reasons.append('unlocated_evidence')
        if r['mean_status']=='read' and (r['reading_interval_low'] is None or r['reading_interval_high'] is None):reasons.append('missing_reading_interval')
    return sorted(set(reasons))

def semantic_key(r):
    return tuple(str(r.get(k,'')).strip().casefold() for k in ['arm_id','experiment_id','outcome_domain','outcome_metric','crop_name','measurement_year','season_label','timepoint_within_year','soil_depth_top_cm','soil_depth_bottom_cm','measurement_basis','unit_reported'])

def compare(luna,terra):
    if any(x.get('status')!='complete' for x in (luna,terra)):return {'comparable':False}
    left=defaultdict(list);right=defaultdict(list)
    for r in luna['data']['observations']:left[semantic_key(r)].append(r)
    for r in terra['data']['observations']:right[semantic_key(r)].append(r)
    matched=[]
    for k in left.keys()&right.keys():
        if len(left[k])!=1 or len(right[k])!=1:continue
        a,b=left[k][0],right[k][0]
        if a['mean_value'] is None or b['mean_value'] is None:continue
        interval=all(x is not None for x in [a['reading_interval_low'],a['reading_interval_high'],b['reading_interval_low'],b['reading_interval_high']])
        matched.append({'key':k,'luna':a['mean_value'],'terra':b['mean_value'],'absolute_difference':abs(a['mean_value']-b['mean_value']),'intervals_overlap':max(a['reading_interval_low'],b['reading_interval_low'])<=min(a['reading_interval_high'],b['reading_interval_high']) if interval else None})
    return {'comparable':True,'luna_rows':sum(map(len,left.values())),'terra_rows':sum(map(len,right.values())),'matched_rows':matched,'source_accuracy_verified':False}

def run_queue(key,out):
    assert Path(out)==OUT
    jobs=read(OUT/'filtered_figure_jobs.json');manifest=read(OUT/'blind25_manifest.json');assert len(manifest['papers'])==25 and not manifest['full_batch_authorized']
    rng=random.Random(POLICY['seed']);pids=sorted({j['paper_id'] for j in jobs});comparison=set(rng.sample(pids,min(len(pids),POLICY['comparison_papers'])))
    save(OUT/'vision_route_plan.json',{**POLICY,'comparison_paper_ids':sorted(comparison),'target_jobs':len(jobs),'frozen_before_vision':utc()})
    client=OpenAI(api_key=key,base_url='https://api.openai.com/v1',http_client=httpx.Client(trust_env=False,timeout=1500),max_retries=0);Budget();start=time.monotonic();done=[]
    def one(job):
        pid=job['paper_id'];rid=job['asset']['region_id']
        try:
            luna=request(client,job,LUNA);reasons=escalation_reason(luna,job);terra=request(client,job,TERRA) if reasons or pid in comparison else None
            chosen=terra if reasons and terra and terra['status']=='complete' else luna
            result={'paper_id':pid,'region_id':rid,'comparison_paper':pid in comparison,'escalation_reasons':reasons,'selected_model':chosen['model'],'status':chosen['status'],'luna_seconds':luna['seconds'],'terra_seconds':terra['seconds'] if terra else 0,'luna_usd':luna.get('usd',0),'terra_usd':terra.get('usd',0) if terra else 0,'route_usd':luna.get('usd',0)+(terra.get('usd',0) if reasons and terra else 0),'comparison_extra_usd':terra.get('usd',0) if terra and not reasons else 0,'comparison':compare(luna,terra) if terra else None,'observations':chosen.get('data',{}).get('observations',[]),'unresolved_items':chosen.get('data',{}).get('unresolved_items',[])}
        except Exception as exc:result={'paper_id':pid,'region_id':rid,'status':'error','error_type':type(exc).__name__,'observations':[]}
        save(OUT/'papers'/pid/'vision_results'/f'{rid}.json',result);return result
    try:
        with ThreadPoolExecutor(max_workers=POLICY['workers']) as pool:
            for f in as_completed([pool.submit(one,j) for j in jobs]):
                done.append(f.result());save(OUT/'vision_progress.json',{'done':len(done),'total':len(jobs),'statuses':dict(Counter(x['status'] for x in done)),**Budget().totals()})
    finally:client.close()
    for r in manifest['papers']:
        rows=[o for d in done if d['paper_id']==r['paper_id'] for o in d['observations']];save(OUT/'papers'/r['paper_id']/'figure_observations.json',rows)
    save(OUT/'vision_run_summary.json',{'wall_seconds':time.monotonic()-start,'jobs':[{k:v for k,v in d.items() if k!='observations'} for d in done],**Budget().totals()})
