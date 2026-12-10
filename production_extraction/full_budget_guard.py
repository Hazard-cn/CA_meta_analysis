"""Independent persistent full-pool ledgers; full extraction remains unauthorized."""
from common import *
class FullBudget:
    def __init__(self,path,provider,authorized=False,scope='full'):
        if provider not in ('deepseek','openai'):raise ValueError(provider)
        self.path=Path(path);self.provider=provider;self.authorized=authorized
        self.soft,self.hard=(800,1000) if provider=='deepseek' else (90,100)
        if scope=='rehearsal':self.soft=self.hard=8 if provider=='deepseek' else .8
        elif scope!='full':raise ValueError('Unknown budget scope')
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as c:c.execute('PRAGMA journal_mode=WAL');c.execute('CREATE TABLE IF NOT EXISTS reservations (key TEXT PRIMARY KEY,amount REAL,cost REAL,state TEXT,utc TEXT,audit TEXT)')
    @contextmanager
    def connect(self):
        c=sqlite3.connect(self.path,timeout=60)
        try:yield c;c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
    def reserve(self,key,maximum,recovery=False,paper=None,paper_call_cap=None,paper_cost_cap=None):
        if not math.isfinite(maximum) or maximum<0:raise ValueError('Invalid maximum')
        if not self.authorized:raise BudgetStop('Full 1874-paper extraction frozen')
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE');used=c.execute("SELECT coalesce(sum(CASE WHEN state='settled' THEN cost ELSE amount END),0) FROM reservations").fetchone()[0]
            if paper is not None:
                if not key.startswith(paper+'/'):raise ValueError('Paper budget requires namespaced request key')
                rr=c.execute('SELECT amount,cost,state FROM reservations WHERE substr(key,1,?)=?',(len(paper)+1,paper+'/')).fetchall()
                if paper_call_cap is not None and len(rr)+1>paper_call_cap:raise BudgetStop('Per-paper maximum request count')
                if paper_cost_cap is not None and sum(r[1] if r[2]=='settled' else r[0] for r in rr)+maximum>paper_cost_cap:raise BudgetStop('Per-paper maximum cost')
            if used+maximum>(self.hard if recovery else self.soft)+1e-10:raise BudgetStop(self.provider+' full-pool circuit breaker')
            c.execute('INSERT INTO reservations VALUES (?,?,?,?,?,?)',(key,maximum,None,'reserved',utc(),None))
    def settle(self,key,cost,audit):
        if cost is not None and (not math.isfinite(cost) or cost<0):raise ValueError('Invalid settlement amount')
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE');row=c.execute('SELECT amount,state FROM reservations WHERE key=?',(key,)).fetchone();assert row
            if row[1]=='settled':return
            if cost is not None and cost>row[0]+1e-9:raise RuntimeError('Reservation overflow')
            c.execute('UPDATE reservations SET cost=?,state=?,audit=? WHERE key=?',(cost,'settled' if cost is not None else 'unknown',packed(audit),key))
class FullBatchBudget(FullBudget):
    def __init__(self,path,authorized=False,scope='full'):super().__init__(path,'openai',authorized,scope)
class FullDeepSeekBudget(FullBudget):
    def __init__(self,path,authorized=False,scope='full'):super().__init__(path,'deepseek',authorized,scope)

def full_dispatch_budget(provider):
    """Shared factory for future authorized production, never enabled by trial."""
    policy=read(OUT/'run_policy.json');cls=FullDeepSeekBudget if provider=='deepseek' else FullBatchBudget
    return cls(OUT/'full_pool_ledgers'/('deepseek_cny.sqlite' if provider=='deepseek' else 'openai_usd.sqlite'),policy['full_batch_authorized'])
