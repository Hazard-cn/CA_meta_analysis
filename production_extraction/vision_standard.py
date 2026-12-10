"""Production Terra Standard only, six global paper workers, immutable receipts."""
import copy,time,json
import jsonschema
from openai import APIStatusError
from common import *
from vision_batch import arguments,freeze_slots,groups_for,response_text,validate_reads,expand_plan
from figure_binding import mismatch_reported,rebound_job
from evidence_rules import error_definitions

COUNT_KEYS={'input','instructions','model','reasoning','text','tools','truncation'}
def request(client,job,phase,items=None,index=0):
    args,schema=arguments(job,phase,items);args.update(service_tier='default',prompt_cache_key='ca_production_standard_v4_'+phase)
    digest=hashtext(packed(args));cid=phase+'_'+job['job_id']+'_'+str(index)+'_'+digest[:12]
    folder=OUT/'standard_requests'/job['paper_id']/cid;resultfile=folder/'result.json'
    budget=Budget();key=read(OUT/'run_policy.json')['wave_id']+'/'+job['paper_id']+'/'+cid
    if resultfile.exists():return read(resultfile)
    existing=next((r for r in budget.records() if r['key']==key),None)
    receiptfile=folder/'provider_receipt.json'
    # A crash after receipt persistence is replayable without a second request.
    if existing and not receiptfile.exists():raise BudgetStop('Prior request outcome unknown; reservation retained, no repeat payment')
    metadata=dict(custom_id=cid,paper_id=job['paper_id'],job_id=job['job_id'],phase=phase,body_sha256=digest,transport='OpenAI_Standard_Responses',model=MODEL,items=items)
    start=time.monotonic();started=utc();receipt={};trace={'events':{}}
    result={**metadata,'status':'error','cost_usd':None,'started_utc':started}
    if not existing:
        count=client.responses.input_tokens.count(**{k:v for k,v in args.items() if k in COUNT_KEYS}).input_tokens
        if count+args['max_output_tokens']>272000:raise BudgetStop('Higher-price long context forbidden')
        maximum=((count+512)*1.25+args['max_output_tokens']*5)/1e6
        metadata.update(input_tokens_count=count,maximum_usd=maximum)
        save(folder/'request.json',{**metadata,'schema':schema,'max_output_tokens':args['max_output_tokens'],'crop_sha256':job['crop_sha256']})
        budget.reserve_many([dict(key=key,provider='openai',paper=job['paper_id'],phase=phase,reserved=maximum)])
    try:
        if receiptfile.exists():receipt=read(receiptfile)
        else:
            terminal=None
            with client.responses.stream(**args) as stream:
                for event in stream:
                    trace['events'][event.type]=trace['events'].get(event.type,0)+1
                    if event.type=='response.created':trace['response_id']=event.response.id;save(folder/'stream_trace.json',trace)
                    if event.type in ('response.completed','response.incomplete','response.failed'):
                        terminal=event.response;receipt=terminal.model_dump(mode='json');save(receiptfile,receipt)
                if terminal is None:receipt=stream.get_final_response().model_dump(mode='json');save(receiptfile,receipt)
        usage=receipt.get('usage');cost=openai_cost(usage,batch=False) if usage else None
        budget.settle(key,cost,dict(usage=usage,response_id=receipt.get('id'),request_started_utc=started,request_completed_utc=utc(),transport='Standard',pricing='documented_standard_usage',account_invoice_verified=False))
        result.update(cost_usd=cost,usage=usage,response_id=receipt.get('id'),incomplete_details=receipt.get('incomplete_details'))
        if receipt.get('status')!='completed':raise ValueError('Incomplete response: '+str(receipt.get('incomplete_details')))
        data=json.loads(response_text(receipt));jsonschema.validate(data,schema)
        if phase=='read':
            validate_reads(data,items)
            if job.get('declared_error_types') and any(r['error'] is not None and r['error_type']=='unknown' for r in data['items']):raise ValueError('declared_uncertainty_not_inherited')
        result.update(status='complete',data=data)
    except Exception as exc:  # except-class: technical
        row=next(r for r in budget.records() if r['key']==key)
        if row['state']=='reserved':
            usage=receipt.get('usage');cost=openai_cost(usage,batch=False) if usage else None
            if not usage and isinstance(exc,APIStatusError) and exc.status_code in (400,401,403,404,422,429):cost=0
            budget.settle(key,cost,dict(error_type=type(exc).__name__,http_status=getattr(exc,'status_code',None),usage=usage,response_id=trace.get('response_id'),transport='Standard',request_started_utc=started,request_completed_utc=utc()))
            result.update(cost_usd=cost,usage=usage)
        result.update(error_type=type(exc).__name__,error=str(exc)[:350] if isinstance(exc,(ValueError,KeyError)) else type(exc).__name__)
    result.update(seconds=time.monotonic()-start,finished_utc=utc());save(folder/'stream_trace.json',trace);save(resultfile,result);return result

def plan_with_fallback(client,job,receipts,persist=lambda:None,start_index=0,request_fn=None):
    req=request_fn or request
    def send(j,phase,index):
        r=req(client,j,phase,index=index);receipts.append(r);persist();return r
    first=send(job,'plan',start_index)
    if first['status']=='complete':
        try:freeze_slots(job,first['data']);return first
        except ValueError as exc:  # except-class: technical
            corrected=send({**job,'planning_validation_error':str(exc)},'plan',1000+start_index)
            if corrected['status']=='complete':
                try:freeze_slots(job,corrected['data'])
                except ValueError as again:return {**corrected,'status':'error','error':'planning_identity_invalid_after_one_retry: '+str(again)}  # except-class: technical
            return corrected
    if (first.get('incomplete_details') or {}).get('reason')!='max_output_tokens':return first
    mapping=send(job,'plan_map',100+start_index)
    if mapping['status']!='complete':return mapping
    merged={'panels':[],'points':[],'unresolved':mapping['data']['unresolved'][:],'excluded_series':[]}
    scopes=mapping['data']['scopes']
    if not scopes or len(scopes)>32:return {**first,'error':'panel_fallback_map_empty_or_excessive'}
    for n,scope in enumerate(scopes):
        sub={**job,'planning_scope':scope['locator']}
        r=send(sub,'plan',200+start_index*100+n)
        parts=[r]
        if r['status']!='complete' and (r.get('incomplete_details') or {}).get('reason')=='max_output_tokens':
            parts=[send({**sub,'arms':[arm],'planning_scope':scope['locator']+'; ONLY arm '+arm['arm_id']},'plan',500+n*100+i) for i,arm in enumerate(job['arms'])]
        for i,part in enumerate(parts):
            if part['status']!='complete':merged['unresolved'].append('Panel/series planning failed: '+scope['locator']);continue
            data=expand_plan(part['data']);prefix='scope'+str(n)+'series'+str(i)+'_'
            for panel in data['panels']:panel['panel_id']=prefix+panel['panel_id']
            for point in data['points']:point['panel_id']=prefix+point['panel_id']
            for k in merged:merged[k].extend(data[k])
    return dict(status='complete',data=merged,fallback='panel_then_series_after_real_output_truncation',paid_receipts_separate=True)

def one(client,paper):
    pid=paper['paper_id'];folder=OUT/'papers'/pid;dest=folder/'vision_done.json';start=time.monotonic()
    if dest.exists() and not read(OUT/'run_policy.json').get('resume_vision_only'):return read(dest)
    jobs=[];plans=[];frozen=[];results=[];errors=[]
    def persist():
        for name,rows in [('figure_jobs',jobs),('planning_results',plans),('frozen_figure_slots',frozen),('reading_results',results),('vision_errors',errors)]:save(folder/(name+'.json'),rows)
    try:
        b=read(folder/'source_bundle.json');inv=read(folder/'inventory.json')
        jobs=groups_for(pid,b,inv) if inv['admission_confirmed'] else [];persist()
        for number,job in enumerate(jobs):
            try:
                from vision_cache import reuse
                cached=reuse(job,inv)
                if cached and 'rejected' not in cached:
                    frozen.append(cached['frozen']);results.extend(cached['receipts']);persist();continue
                if cached:save(folder/'cache_audit'/(job['job_id']+'.json'),cached)
                plan=plan_with_fallback(client,job,plans,persist)
                if plan['status']!='complete':errors.append(dict(job_id=job['job_id'],stage='planning',error=plan.get('error','incomplete')));continue
                if mismatch_reported(plan['data']):
                    rebound,audit=rebound_job(job,b);save(folder/'figure_context'/(job['job_id']+'_rebind_audit.json'),audit)
                    if rebound:
                        job=rebound;jobs[number]=job;persist()
                        plan=plan_with_fallback(client,job,plans,persist,start_index=1)
                    if not rebound or plan['status']!='complete' or mismatch_reported(plan.get('data',{})):
                        errors.append(dict(job_id=job['job_id'],stage='rebind',error='caption_image_mismatch_unresolved_after_at_most_one_rebind'));continue
                items=freeze_slots(job,plan['data'])
                frozen.append({**job,'items':items,'planning_unresolved':plan['data']['unresolved'],'excluded_series':plan['data']['excluded_series'],'slot_origin':'automatic_Terra_original_image','planning_transport':'Standard'})
                persist()
                if plan['data']['unresolved']:errors.append(dict(job_id=job['job_id'],stage='planning_coverage',error=plan['data']['unresolved']))
                chunk=32
                for offset in range(0,len(items),chunk):
                    result=request(client,job,'read',items[offset:offset+chunk],offset//chunk);results.append(result);persist()
                    if result.get('error')=='declared_uncertainty_not_inherited':
                        result=request(client,job,'read',items[offset:offset+chunk],10000+offset//chunk);results.append(result);persist()
                    if result['status']!='complete':errors.append(dict(job_id=job['job_id'],stage='reading',error=result.get('error','incomplete')))
                    elif result['data']['unresolved']:errors.append(dict(job_id=job['job_id'],stage='reading_coverage',error=result['data']['unresolved']))
            except Exception as exc:  # except-class: technical
                errors.append(dict(job_id=job['job_id'],stage='dispatch',error=type(exc).__name__+': '+str(exc)[:250]));persist()
                if isinstance(exc,BudgetStop):break
    except Exception as exc:errors.append(dict(stage='preparation',error=type(exc).__name__+': '+str(exc)[:300]))  # except-class: technical
    persist();done=dict(paper_id=pid,status='partial' if errors else 'complete',figures=len(jobs),slots=sum(len(x['items']) for x in frozen),read_points=sum(x['status']=='read' for r in results if r['status']=='complete' for x in r['data']['items']),errors=errors,seconds=time.monotonic()-start,utc=utc());save(dest,done);return done
