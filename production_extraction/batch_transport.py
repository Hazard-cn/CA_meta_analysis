"""Restart-safe genuine /v1/batches transport with provider-native escrow."""
from common import *
from full_budget_guard import FullBatchBudget,full_dispatch_budget
from vision_batch import response_text
from openai import APIStatusError,APIConnectionError,APITimeoutError
import jsonschema

TERMINAL={'completed','failed','expired','cancelled'}
COUNT_KEYS={'input','instructions','model','reasoning','text','tools','truncation'}

def confirmed_zero_execution(receipt):
    usage=receipt.get('usage') or {};counts=receipt.get('request_counts') or {}
    return receipt.get('status') in ('cancelled','expired') and all(usage.get(k)==0 for k in ('input_tokens','output_tokens','total_tokens')) and counts.get('completed')==0 and counts.get('failed')==0 and not receipt.get('output_file_id') and not receipt.get('error_file_id')

def safe_read(fn,*args,**kwargs):
    """GET/count retries cannot submit another billable Batch."""
    started=time.monotonic();attempt=0
    while True:
        try:return fn(*args,**kwargs)
        except (APIConnectionError,APITimeoutError) as e:
            if time.monotonic()-started>26*3600:raise
            attempt+=1;save(OUT/'batch_connection_status.json',{'utc':utc(),'action':'read_or_token_count_retry','attempt':attempt,'error_type':type(e).__name__,'duplicate_batch_submission':False});time.sleep(min(60,10*attempt))
        except APIStatusError as e:
            if e.status_code not in (408,429,500,502,503,504):raise
            if time.monotonic()-started>26*3600:raise
            attempt+=1;save(OUT/'batch_connection_status.json',{'utc':utc(),'action':'read_or_token_count_retry','attempt':attempt,'http_status':e.status_code,'duplicate_batch_submission':False});time.sleep(min(60,10*attempt))

def ledger(scope='rehearsal'):
    if scope=='full':return full_dispatch_budget('openai')
    if scope!='rehearsal':raise ValueError('Unknown scope')
    return FullBatchBudget(OUT/'rehearsal_provider_ledgers/openai_usd.sqlite',True,'rehearsal')

def recover_submit(client,state,file):
    if state.get('batch_id'):return state
    if state['state']=='submitting':
        for batch in client.batches.list(limit=100):
            if (batch.metadata or {}).get('ca_scope_key')==state['scope_key']:
                state.update(batch_id=batch.id,state='submitted',recovered_by_metadata=True);save(file,state);return state
        raise RuntimeError('Submission outcome unknown; no duplicate submission allowed')
    state['state']='submitting';state['submit_started_utc']=utc();save(file,state)
    try:
        batch=client.batches.create(input_file_id=state['input_file_id'],endpoint='/v1/responses',completion_window='24h',metadata={'ca_scope_key':state['scope_key'],'scope':'blind10_only','phase':state['phase']})
    except APIStatusError as e:
        state.update(submit_http_status=e.status_code)
        if e.status_code in (400,401,403,404,422):state['state']='submission_rejected'
        save(file,state);raise
    state.update(batch_id=batch.id,state='submitted',submitted_utc=utc());save(file,state);return state

def execute_wave(client,name,specs,scope='rehearsal'):
    if scope=='full' and not read(OUT/'run_policy.json')['full_batch_authorized']:raise BudgetStop('Full 1874-paper extraction frozen')
    folder=OUT/'batches'/name;folder.mkdir(parents=True,exist_ok=True);statefile=folder/'state.json'
    if statefile.exists():
        state=read(statefile)
        if state.get('scope','rehearsal')!=scope:raise ValueError('Cannot mix trial and full Batch scopes')
        if sha256(folder/'input.jsonl')!=state['input_sha256']:raise ValueError('Frozen Batch JSONL changed')
        if state['state']=='settled':return read(folder/'results.json')
        if state['state']=='submission_rejected':raise RuntimeError('Batch submission rejected; inspect receipt before retry')
    else:
        inputs=[];manifest=[];scopekey=hashtext(packed([s['custom_id'] for s in specs]))[:24]
        for s in specs:
            args=s['body'];assert args['model']==MODEL
            inputs.append({'custom_id':s['custom_id'],'method':'POST','url':'/v1/responses','body':args})
            manifest.append({k:v for k,v in s.items() if k!='body'})
        text='\n'.join(packed(x) for x in inputs)+'\n'
        if len(text.encode())>=190_000_000:raise ValueError('Batch file exceeds bounded size')
        inputfile=folder/'input.jsonl';inputfile.write_text(text,encoding='utf8');save(folder/'manifest.json',manifest)
        state={'state':'prepared','scope_key':scopekey,'scope':scope,'phase':name,'count':len(specs),'prepared_utc':utc(),'input_sha256':sha256(inputfile),'maximum_usd':sum(s['maximum_usd'] for s in specs)};save(statefile,state)
        if scope=='rehearsal':Budget().reserve_many([dict(key=s['custom_id'],provider='openai',paper=s['paper_id'],phase=s['phase'],reserved=s['maximum_usd']) for s in specs])
        for s in specs:ledger(scope).reserve(s['custom_id'],s['maximum_usd'])
        state['state']='reserved';save(statefile,state)
    if state['state']=='prepared':raise RuntimeError('Interrupted reserve transaction; inspect ledgers before any dispatch')
    if not state.get('input_file_id'):
        with (folder/'input.jsonl').open('rb') as f:uploaded=client.files.create(file=f,purpose='batch')
        state.update(input_file_id=uploaded.id,state='uploaded');save(statefile,state)
    state=recover_submit(client,state,statefile)
    while True:
        batch=safe_read(client.batches.retrieve,state['batch_id']);receipt=batch.model_dump(mode='json');save(folder/'batch_receipt.json',receipt)
        state.update(state='polling',provider_status=batch.status,last_poll_utc=utc(),request_counts=receipt.get('request_counts'));save(statefile,state)
        save(OUT/'batch_progress.json',{'phase':name,'batch_id':batch.id,'status':batch.status,'counts':receipt.get('request_counts'),**Budget().totals(),'utc':utc()})
        if batch.status in TERMINAL:break
        time.sleep(25)
    rows=[]
    for field in ('output_file_id','error_file_id'):
        fid=receipt.get(field)
        if fid:
            data=safe_read(client.files.content,fid).content;(folder/(field+'.jsonl')).write_bytes(data)
            rows.extend(json.loads(line) for line in data.decode('utf8').splitlines() if line.strip())
    byid={r['custom_id']:r for r in rows};manifest=read(folder/'manifest.json');expected={s['custom_id'] for s in manifest}
    if len(byid)!=len(rows) or set(byid)-expected:raise ValueError('Batch response ID collision/unexpected ID')
    results=[]
    for s in manifest:
        row=byid.get(s['custom_id']);body=(row.get('response') or {}).get('body') or {} if row else {};usage=body.get('usage');error=(row or {}).get('error') or {}
        cost=openai_cost(usage,True) if usage else None
        # Only explicit unexecuted errors / failed validation are released.
        if not usage and (error.get('code') in ('batch_expired','batch_cancelled','invalid_request','invalid_json_line') or receipt['status']=='failed'):cost=0
        if not usage and confirmed_zero_execution(receipt):cost=0
        audit={'batch_id':batch.id,'response_id':body.get('id'),'provider_status':body.get('status'),'usage':usage,'error':error,'pricing':'documented_Terra_Batch_50_percent','account_invoice_verified':False}
        if scope=='rehearsal':Budget().settle(s['custom_id'],cost,audit)
        ledger(scope).settle(s['custom_id'],cost,audit)
        result={**s,'cost_usd':cost,'usage':usage,'batch_id':batch.id,'status':'error','response_id':body.get('id')}
        try:
            if body.get('status')!='completed':raise ValueError('Response '+str(body.get('status',error.get('code','missing'))))
            data=json.loads(response_text(body));jsonschema.validate(data,s['schema']);result.update(status='complete',data=data)
        except Exception as e:result.update(error=type(e).__name__+': '+str(e).split('\n')[0][:200])
        results.append(result)
    save(folder/'results.json',results);state.update(state='settled',terminal_status=batch.status,settled_utc=utc(),cost_usd=sum(r['cost_usd'] or 0 for r in results),unsettled=sum(r['cost_usd'] is None for r in results));save(statefile,state);return results

def reconcile_confirmed_zero_batches():
    """Offline receipt reconciliation; never assume that a pending job is free."""
    reconciled=[]
    for path in (OUT/'batches').glob('*/batch_receipt.json'):
        receipt=read(path);folder=path.parent
        if not confirmed_zero_execution(receipt) or not (folder/'results.json').exists():continue
        state=read(folder/'state.json')
        if state['state']!='settled':continue
        rows=read(folder/'results.json');changed=[]
        for row in rows:
            if row['cost_usd'] is not None:continue
            audit={'batch_id':receipt['id'],'basis':'terminal_cancelled_or_expired_batch_reports_zero_all_token_usage_zero_executions_and_no_output_files','provider_batch_usage':receipt['usage'],'request_counts':receipt['request_counts'],'utc':utc()}
            Budget().settle(row['custom_id'],0,audit);ledger().settle(row['custom_id'],0,audit)
            row.update(cost_status_before_reconciliation='unknown',cost_usd=0,cost_reconciliation=audit);changed.append(row['custom_id'])
        if changed:
            save(folder/'cost_reconciliation.json',{'batch_id':receipt['id'],'requests':changed,'evidence_sha256':sha256(path),'utc':utc()});save(folder/'results.json',rows)
            state.update(unsettled=sum(r['cost_usd'] is None for r in rows),zero_usage_reconciled=True);save(folder/'state.json',state);reconciled.append({'batch_id':receipt['id'],'requests':len(changed)})
    return reconciled

def counted_spec(client,custom_id,job,phase,args,schema,items=None):
    count=safe_read(client.responses.input_tokens.count,**{k:v for k,v in args.items() if k in COUNT_KEYS}).model_dump(mode='json')
    if count['input_tokens']>272000:raise BudgetStop('Long-context pricing forbidden by this budget contract')
    # 25% input cache-write surcharge and 512 tokens headroom, output maximum.
    maximum=((count['input_tokens']+512)*1.25+args['max_output_tokens']*5)/1e6*.5
    return {'custom_id':custom_id,'paper_id':job['paper_id'],'job_id':job['job_id'],'phase':phase,'diagnostic':job['diagnostic'],'body':args,'body_sha256':hashtext(packed(args)),'schema':schema,'items':items,'input_count':count,'maximum_usd':maximum}

def execute_phase(client,phase,specs):
    results=[];wave=0;cursor=0
    # Completed waves are recovered before new pre-reservation, retaining IDs.
    while cursor<len(specs):
        folder=OUT/'batches'/f'{phase}_{wave:02d}'
        if (folder/'manifest.json').exists():
            m=read(folder/'manifest.json');selected=specs[cursor:cursor+len(m)]
            if [s['custom_id'] for s in selected]!=[s['custom_id'] for s in m]:raise ValueError('Frozen Batch specification changed')
        else:
            remaining=.8-Budget().totals()['openai_maximum_usd'];maximum=min(.35,remaining);selected=[];held=0
            for s in specs[cursor:]:
                if held+s['maximum_usd']>maximum+1e-10:break
                selected.append(s);held+=s['maximum_usd']
            if not selected:raise BudgetStop('No remaining escrow for next Batch request; no partial hidden dispatch')
        results+=execute_wave(client,f'{phase}_{wave:02d}',selected);cursor+=len(selected);wave+=1
    return results
