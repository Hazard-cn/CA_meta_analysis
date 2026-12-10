"""Shared source I/O, direct DeepSeek transport, and inter-process hard budget."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
import hashlib,json,math,os,sqlite3,sys,time,uuid,threading
from contextlib import contextmanager
ROOT=Path(__file__).resolve().parents[2]
BASE=ROOT/'reports/production_blind25_20261124'
OUT=ROOT/'reports/production_repair25_20261124'
STAGE1=ROOT/'reports/unified_screening_2789_20261123'
ARCHIVE=Path('D:/CA_meta_analysis/reports/OCR完整结果_2758篇_20261114')
UP=STAGE1/'upstream_v2_3_2'
sys.path.insert(0,str(UP))
from deepseek_client import DeepSeekClient,ProviderError
from credentials import read_key
sys.path.remove(str(UP))
DS_KEY=ROOT/'scripts/CA_meta_screening_v2_1/.local/deepseek_key.dpapi'
FX_ACTUAL=6.6825
FX_BUDGET=8.0
OPENAI_PRICES={'gpt-6.1-terra':(1,.05,1.25,5),'gpt-6-luna':(.1,.01,.125,.5)}
def utc():return datetime.now(timezone.utc).isoformat()
def read(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def packed(v):return json.dumps(v,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def save(p,v):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp')
    with tmp.open('w',encoding='utf8') as f:f.write(json.dumps(v,ensure_ascii=False,indent=2,allow_nan=False));f.flush();os.fsync(f.fileno())
    for n in range(50):
        try:os.replace(tmp,p);return
        except PermissionError:
            if n==49:raise
            time.sleep(.1)
def sha256(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
def hashtext(t):return hashlib.sha256(t.encode('utf8')).hexdigest()
class BudgetStop(RuntimeError):pass
_budget_init_lock=threading.Lock()
_budget_initialized=set()
class Budget:
    def __init__(self,path=None,cap=15,usd_cap=1):
        self.path=Path(path or OUT/'api_budget.sqlite');self.path.parent.mkdir(parents=True,exist_ok=True);self.cap=round(cap*1e6);self.usd_cap=usd_cap
        if path is None:assert cap<=15 and usd_cap<=1
        with _budget_init_lock:
            if str(self.path) not in _budget_initialized:
                with self.connect() as c:
                    c.execute('PRAGMA journal_mode=WAL')
                    c.execute('CREATE TABLE IF NOT EXISTS requests (request_key TEXT PRIMARY KEY, provider TEXT, phase TEXT, paper_id TEXT, state TEXT, reserved INTEGER, cost INTEGER, actual_cny REAL, usd REAL, started TEXT, ended TEXT, audit TEXT)')
                _budget_initialized.add(str(self.path))
    @contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=60)
        try:yield c;c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
    def reserve(self,key,amount,provider,phase,paper):
        if (OUT/'STOP_NEW_REQUESTS').exists():raise BudgetStop('Stopped by control file')
        amount=math.ceil(amount*1e6)
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            total=c.execute("SELECT coalesce(sum(CASE WHEN state='settled' THEN cost ELSE reserved END),0) FROM requests").fetchone()[0]
            if total+amount>self.cap:raise BudgetStop('15 CNY hard cap including reservations and unknown charges')
            if provider=='openai':
                usd=c.execute("SELECT coalesce(sum(CASE WHEN state='settled' THEN usd ELSE reserved/8000000.0 END),0) FROM requests WHERE provider='openai'").fetchone()[0]
                if usd+amount/1e6/FX_BUDGET>self.usd_cap:raise BudgetStop('1 USD OpenAI hard cap including reservations and unknown charges')
            c.execute('INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',(key,provider,phase,paper,'reserved',amount,None,None,None,utc(),None,None))
    def settle(self,key,audit,actual_cny=None,usd=None):
        charge=(usd*FX_BUDGET if usd is not None else actual_cny)
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE');row=c.execute('SELECT reserved,state FROM requests WHERE request_key=?',(key,)).fetchone()
            assert row and row[1]=='reserved'
            if charge is not None and math.ceil(charge*1e6)>row[0]:raise RuntimeError('Reservation exceeded; stop and audit')
            c.execute('UPDATE requests SET state=?,cost=?,actual_cny=?,usd=?,ended=?,audit=? WHERE request_key=?',('settled' if charge is not None else 'unknown',math.ceil(charge*1e6) if charge is not None else None,actual_cny,usd,utc(),packed(audit),key))
    def records(self):
        with self.connect() as c:c.row_factory=sqlite3.Row;return [dict(x) for x in c.execute('SELECT * FROM requests ORDER BY started')]
    def totals(self):
        rows=self.records()
        return {'requests':len(rows),'actual_cny':sum(x['actual_cny'] or 0 for x in rows),'openai_usd':sum(x['usd'] or 0 for x in rows),'openai_usd_upper':sum(x['usd'] if x['state']=='settled' else x['reserved']/1e6/FX_BUDGET for x in rows if x['provider']=='openai'),'budget_charge_cny':sum(x['cost'] or 0 for x in rows)/1e6,'reserved_cny':sum(x['reserved'] for x in rows if x['state']!='settled')/1e6,'unknown_requests':sum(x['state']=='unknown' for x in rows),'inflight':sum(x['state']=='reserved' for x in rows),'hard_cap_cny':self.cap/1e6,'openai_hard_cap_usd':self.usd_cap}
def peak(t):
    t=t.astimezone(timezone(timedelta(hours=8)));return t.weekday()<5 and (9<=t.hour<12 or 14<=t.hour<18)
def ds_cost(a):
    u=a.get('usage',{})
    if not all(isinstance(u.get(k),int) for k in ['prompt_tokens','completion_tokens']):return None
    st=datetime.fromisoformat(a['request_started_utc']);en=datetime.fromisoformat(a['request_completed_utc'])
    rate=2 if any(peak(st+timedelta(minutes=i)) for i in range(int((en-st).total_seconds()/60)+2)) else 1
    hits=u.get('prompt_cache_hit_tokens',0)
    return rate*((u['prompt_tokens']-hits)+hits*.02+u['completion_tokens']*4)/1e6
def openai_cost(model,u):
    p,h,w,o=OPENAI_PRICES[model];d=u.get('input_tokens_details') or {};hits=d.get('cached_tokens',0) or 0;writes=d.get('cache_write_tokens',u.get('cache_write_input_tokens',0)) or 0
    assert 0<=hits+writes<=u['input_tokens']<272000
    return ((u['input_tokens']-hits-writes)*p+hits*h+writes*w+u['output_tokens']*o)/1e6
def ds_client(max_tokens=32768):
    conf=read(STAGE1/'run_manifest.json')['config'];conf['provider'].update(max_tokens=max_tokens,timeout_seconds=1200,cache_partition='ca_production_extraction_stage2_v1')
    return DeepSeekClient(conf,api_key=read_key(DS_KEY))
def ds_call(client,paper,phase,system,content,max_tokens=32768):
    assert paper in read(OUT/'task_scope.json')['text_retest_ids'],'Only the three authorized text papers may incur DeepSeek cost'
    body=packed(content);sig=hashtext(system+'\n'+body);folder=OUT/'requests'/paper/phase;folder.mkdir(parents=True,exist_ok=True)
    result=folder/'response.json'
    if result.exists():
        old=read(result);assert old['input_hash']==sig
        if old['status']=='complete':return old
        raise RuntimeError('Prior failed request requires explicit generic recovery stage')
    key=paper+'/'+phase+'/'+sig[:16];budget=Budget()
    reserve=((len(system.encode())+len(body.encode())+8192)*2+max_tokens*8)/1e6
    budget.reserve(key,reserve,'deepseek',phase,paper);save(folder/'request.json',{'system':system,'content':content,'input_hash':sig,'utc':utc(),'max_tokens':max_tokens})
    audit={};start=time.monotonic()
    try:
        raw,audit=client.complete(system,body);cost=ds_cost(audit);budget.settle(key,audit,cost)
        res={'status':'complete','content':raw,'audit':audit,'cost_cny':cost,'input_hash':sig,'seconds':time.monotonic()-start}
    except Exception as e:
        audit=getattr(e,'audit',audit)
        rec=next(x for x in budget.records() if x['request_key']==key)
        if rec['state']=='reserved':budget.settle(key,audit,ds_cost(audit))
        res={'status':'error','error_type':type(e).__name__,'audit':audit,'input_hash':sig,'seconds':time.monotonic()-start}
    save(result,res)
    if res['status']!='complete':raise RuntimeError('Provider request failed; receipt persisted')
    return res
