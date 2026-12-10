"""Shared direct transport and atomic trial budget. No vision model fallback."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
from contextlib import contextmanager
import hashlib,json,math,os,sqlite3,sys,time,uuid,threading
ROOT=Path(__file__).resolve().parents[2];OUT=Path(os.environ.get('CA_PRODUCTION_RUN',str(ROOT/'reports/production_risk_fix3_20261125'))).resolve();PRODUCTION=OUT/'isolated_store'; WAVE=ROOT/'reports/production_wave01_20261124';PILOT=ROOT/'reports/production_batch10_20261124'
BASE=ROOT/'reports/production_blind25_20261124';REPAIR=ROOT/'reports/production_repair25_20261124'
STAGE1=ROOT/'reports/unified_screening_2789_20261123';ARCHIVE=Path('D:/CA_meta_analysis/reports/OCR完整结果_2758篇_20261114')
UP=STAGE1/'upstream_v2_3_2';sys.path.insert(0,str(UP))
from transport_deepseek import DeepSeekClient
from credentials import read_key
sys.path.remove(str(UP))
FX_ACTUAL=6.6825;FX_BUDGET=8;MODEL='gpt-6.1-terra'
OPENAI_PRICES={MODEL:(1,.05,1.25,5)}
def utc():return datetime.now(timezone.utc).isoformat()
def read(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def packed(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def save(p,x):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp');tmp.write_text(json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    for attempt in range(40):
        try:os.replace(tmp,p);return
        except PermissionError:
            if attempt==39:raise
            time.sleep(min(.05*(attempt+1),.5))
def hashtext(x):return hashlib.sha256(x.encode()).hexdigest()
def sha256(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def peak(t):
    t=t.astimezone(timezone(timedelta(hours=8)));return t.weekday()<5 and (9<=t.hour<12 or 14<=t.hour<18)
def offpeak_window(t=None):
    t=t or datetime.now(timezone.utc)
    for n in range(24*60+1):
        d=t+timedelta(minutes=n)
        if not peak(d) and not peak(d+timedelta(minutes=25)):return d.isoformat()
def ds_cost(a,multiplier=None):
    u=a.get('usage',{})
    if not all(isinstance(u.get(k),int) for k in ('prompt_tokens','completion_tokens')):return None
    st=datetime.fromisoformat(a['request_started_utc']);en=datetime.fromisoformat(a['request_completed_utc']);rate=multiplier or (2 if any(peak(st+timedelta(minutes=i)) for i in range(int((en-st).total_seconds()/60)+2)) else 1)
    hits=u.get('prompt_cache_hit_tokens',0);return rate*((u['prompt_tokens']-hits)+hits*.02+u['completion_tokens']*4)/1e6
def openai_cost(usage,batch=True):
    d=usage.get('input_tokens_details') or {};hit=d.get('cached_tokens',0) or 0;write=d.get('cache_write_tokens',usage.get('cache_write_input_tokens',0)) or 0
    return ((usage['input_tokens']-hit-write)+hit*.05+write*1.25+usage['output_tokens']*5)/1e6*(.5 if batch else 1)
from production_budget import Budget, BudgetStop,deepseek_paper_cap

def ds_client(max_tokens=32768):
    conf=read(STAGE1/'run_manifest.json')['config'];conf['provider'].update(max_tokens=max_tokens,timeout_seconds=900,cache_partition='ca_production_v5_source_context',reasoning_effort='high')
    return DeepSeekClient(conf,api_key=read_key(ROOT/'scripts/CA_meta_screening_v2_1/.local/deepseek_key.dpapi'))
def ds_call(client,pid,phase,system,payload,max_tokens=32768,scope='production',request_options=None):
    options={'max_tokens':max_tokens,**(request_options or {})};max_tokens=options['max_tokens']
    if phase.startswith('inventory'):
        options.setdefault('thinking',{'type':'enabled'})
        options['reasoning_effort']='low'
    policy=read(OUT/'run_policy.json')
    now=datetime.now(timezone.utc)
    while policy['prefer_offpeak'] and peak(now):
        if (OUT/'STOP_NEW_REQUESTS').exists():raise BudgetStop('Stopped while waiting for offpeak')
        save(OUT/'offpeak_schedule.json',dict(state='waiting_for_offpeak',next_start_utc=offpeak_window(now),utc=utc()))
        time.sleep(30);now=datetime.now(timezone.utc)
    sig=hashtext(system+packed(payload)+packed(options));folder=OUT/'requests'/pid/(phase+'_'+sig[:12]);file=folder/'response.json'
    if file.exists():return read(file)
    # Preserve cached calls above. For a NEW request, shrink its maximum output
    # reservation to the remaining per-paper cap; never raise the spending cap.
    budget=Budget();input_upper=(len(system.encode())+len(packed(payload).encode())+8192)*2/1e6
    used=sum(r['cost'] if r['state']=='settled' else r['reserved'] for r in budget.records() if r['provider']=='deepseek' and r['paper']==pid)
    cap=deepseek_paper_cap(policy,now)
    if math.isfinite(cap):
        affordable=int((cap-used-input_upper)*1e6/8)
        if affordable<4096:raise BudgetStop('Remaining per-paper budget cannot reserve a useful output')
        if affordable<max_tokens:
            options['max_tokens']=max_tokens=affordable
            sig=hashtext(system+packed(payload)+packed(options));folder=OUT/'requests'/pid/(phase+'_'+sig[:12]);file=folder/'response.json'
            if file.exists():return read(file)
    key=f"{policy['wave_id']}/{pid}/{phase}/{sig[:16]}"
    if any(r['key']==key for r in budget.records()):raise BudgetStop('Unknown prior request retained; no duplicate paid dispatch')
    maximum=((len(system.encode())+len(packed(payload).encode())+8192)*2+max_tokens*8)/1e6
    budget.reserve_many([dict(key=key,paper=pid,phase=phase,provider='deepseek',reserved=maximum)])
    save(folder/'request.json',dict(system=system,payload=payload,request_options=options,max_output_tokens=max_tokens,input_hash=sig,utc=utc(),reserved_cny=maximum,scope=scope))
    start=time.monotonic();audit={}
    try:
        value,audit=client.complete(system,packed(payload),request_options=options,receipt_callback=lambda raw:save(folder/'provider_receipt.json',raw));cost=ds_cost(audit);budget.settle(key,cost,audit);result=dict(status='complete',content=value,audit=audit,cost_cny=cost,seconds=time.monotonic()-start)
    except Exception as exc:
        audit=getattr(exc,'audit',audit);cost=ds_cost(audit);budget.settle(key,cost,audit);result=dict(status='error',content=getattr(exc,'content',None),error_type=type(exc).__name__,audit=audit,cost_cny=cost,seconds=time.monotonic()-start)
    save(file,result);return result
