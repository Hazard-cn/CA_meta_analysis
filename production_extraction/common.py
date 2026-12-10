"""Shared direct transport and atomic trial budget. No vision model fallback."""
from pathlib import Path
from datetime import datetime,timezone,timedelta
from contextlib import contextmanager
import hashlib,json,math,os,sqlite3,sys,time,uuid,threading
ROOT=Path(__file__).resolve().parents[2];OUT=ROOT/'reports/production_batch10_20261124'
BASE=ROOT/'reports/production_blind25_20261124';REPAIR=ROOT/'reports/production_repair25_20261124'
STAGE1=ROOT/'reports/unified_screening_2789_20261123';ARCHIVE=Path('D:/CA_meta_analysis/reports/OCR完整结果_2758篇_20261114')
UP=STAGE1/'upstream_v2_3_2';sys.path.insert(0,str(UP))
from deepseek_client import DeepSeekClient
from credentials import read_key
sys.path.remove(str(UP))
FX_ACTUAL=6.6825;FX_BUDGET=8;MODEL='gpt-6.1-terra'
OPENAI_PRICES={MODEL:(1,.05,1.25,5)}
def utc():return datetime.now(timezone.utc).isoformat()
def read(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def packed(x):return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def save(p,x):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp');tmp.write_text(json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8');os.replace(tmp,p)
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
class BudgetStop(RuntimeError):pass
_lock=threading.Lock()
class Budget:
    def __init__(self,path=None,policy=None):
        self.path=Path(path or OUT/'trial_budget.sqlite');self.policy=policy or read(OUT/'run_policy.json');self.path.parent.mkdir(parents=True,exist_ok=True)
        with _lock,self.connect() as c:
            c.execute('PRAGMA journal_mode=WAL');c.execute('CREATE TABLE IF NOT EXISTS calls (key TEXT PRIMARY KEY,provider TEXT,paper TEXT,phase TEXT,state TEXT,reserved REAL,cost REAL,started TEXT,ended TEXT,audit TEXT)')
    @contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=60);c.row_factory=sqlite3.Row
        try:yield c;c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
    def records(self):
        with self.connect() as c:return [dict(r) for r in c.execute('SELECT * FROM calls ORDER BY started')]
    def reserve_many(self,items):
        if any(not math.isfinite(i['reserved']) or i['reserved']<0 for i in items):raise ValueError('Invalid maximum reservation')
        if len({i['key'] for i in items})!=len(items):raise ValueError('Duplicate request key in reservation')
        if (OUT/'STOP_NEW_REQUESTS').exists():raise BudgetStop('Trial stopped')
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE');old=[dict(r) for r in c.execute('SELECT * FROM calls')];keys={r['key'] for r in old}
            if any(i['key'] in keys for i in items):raise ValueError('Duplicate charge key; use receipt recovery')
            combined=old+[dict(i,state='reserved',cost=None) for i in items]
            charge=lambda r:r['cost'] if r['state']=='settled' else r['reserved']
            ds=sum(charge(r) for r in combined if r['provider']=='deepseek');oa=sum(charge(r) for r in combined if r['provider']=='openai')
            if ds>self.policy['deepseek_cap_cny']+1e-10:raise BudgetStop('DeepSeek 8 CNY cap')
            if oa>self.policy['openai_cap_usd']+1e-10:raise BudgetStop('OpenAI 0.80 USD cap')
            if ds+oa*FX_BUDGET>self.policy['trial_cap_cny']+1e-10:raise BudgetStop('Total 15 CNY cap with conservative FX')
            for pid in {i['paper'] for i in items if i['provider']=='deepseek'}:
                rr=[r for r in combined if r['provider']=='deepseek' and r['paper']==pid]
                if len(rr)>self.policy['deepseek_per_paper_max_calls'] or sum(charge(r) for r in rr)>self.policy['deepseek_per_paper_cap_cny']+1e-10:raise BudgetStop('Per-paper DeepSeek call/cost cap')
            c.executemany('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)',[(r['key'],r['provider'],r['paper'],r['phase'],'reserved',r['reserved'],None,utc(),None,None) for r in items])
    def settle(self,key,cost,audit):
        if cost is not None and (not math.isfinite(cost) or cost<0):raise ValueError('Invalid settlement amount')
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE');r=c.execute('SELECT * FROM calls WHERE key=?',(key,)).fetchone();assert r
            if r['state']=='settled':return
            if cost is not None and cost>r['reserved']+1e-9:raise RuntimeError('Maximum reservation exceeded')
            c.execute('UPDATE calls SET state=?,cost=?,ended=?,audit=? WHERE key=?',('settled' if cost is not None else 'unknown',cost,utc(),packed(audit),key))
    def totals(self):
        rr=self.records();cost=lambda r:r['cost'] if r['state']=='settled' else r['reserved']
        ds=sum((r['cost'] or 0) for r in rr if r['provider']=='deepseek');oa=sum((r['cost'] or 0) for r in rr if r['provider']=='openai')
        return {'calls':len(rr),'deepseek_cny':ds,'openai_usd':oa,'actual_cny_reference':ds+oa*FX_ACTUAL,'maximum_cny':sum(cost(r)*(FX_BUDGET if r['provider']=='openai' else 1) for r in rr),'deepseek_maximum_cny':sum(cost(r) for r in rr if r['provider']=='deepseek'),'openai_maximum_usd':sum(cost(r) for r in rr if r['provider']=='openai'),'unsettled':sum(r['state']!='settled' for r in rr),'caps':{'cny':15,'deepseek_cny':8,'openai_usd':.8}}

def ds_client(max_tokens=32768):
    conf=read(STAGE1/'run_manifest.json')['config'];conf['provider'].update(max_tokens=max_tokens,timeout_seconds=900,cache_partition='ca_production_v3_whole_source')
    return DeepSeekClient(conf,api_key=read_key(ROOT/'scripts/CA_meta_screening_v2_1/.local/deepseek_key.dpapi'))
def ds_call(client,pid,phase,system,payload,max_tokens=32768,scope='rehearsal'):
    policy=read(OUT/'run_policy.json')
    if scope=='rehearsal':assert pid in {r['paper_id'] for r in read(OUT/'blind10_manifest.json')['papers']}
    elif scope=='full':
        if not policy['full_batch_authorized']:raise BudgetStop('Full 1874-paper extraction frozen')
    else:raise ValueError('Unknown execution scope')
    now=datetime.now(timezone.utc)
    if read(OUT/'run_policy.json')['prefer_offpeak'] and peak(now):raise BudgetStop('Prefer offpeak; next safe window '+offpeak_window(now))
    sig=hashtext(system+packed(payload));folder=OUT/'requests'/pid/(phase+'_'+sig[:12]);file=folder/'response.json'
    if file.exists():return read(file)
    key=f'{pid}/{phase}/{sig[:12]}'
    maximum=((len(system.encode())+len(packed(payload).encode())+8192)*2+max_tokens*8)/1e6
    if scope=='full':
        from full_budget_guard import full_dispatch_budget
        budget=full_dispatch_budget('deepseek');budget.reserve(key,maximum,paper=pid,paper_call_cap=policy['deepseek_per_paper_max_calls'],paper_cost_cap=policy['deepseek_per_paper_cap_cny'])
    else:
        budget=Budget();budget.reserve_many([{'key':key,'paper':pid,'phase':phase,'provider':'deepseek','reserved':maximum}])
    save(folder/'request.json',{'system':system,'payload':payload,'max_output_tokens':max_tokens,'input_hash':sig,'utc':utc(),'offpeak_requested':True,'reserved_cny':maximum,'scope':scope})
    start=time.monotonic();audit={}
    try:
        text,audit=client.complete(system,packed(payload));cost=ds_cost(audit);budget.settle(key,cost,audit);r={'status':'complete','content':text,'audit':audit,'cost_cny':cost,'seconds':time.monotonic()-start}
    except Exception as e:
        audit=getattr(e,'audit',audit);cost=ds_cost(audit);budget.settle(key,cost,audit);r={'status':'error','error_type':type(e).__name__,'audit':audit,'cost_cny':cost,'seconds':time.monotonic()-start}
    save(file,r);return r
