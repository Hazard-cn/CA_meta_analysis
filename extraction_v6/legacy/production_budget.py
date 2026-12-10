"""Isolated three-paper repair ledger with one atomic CNY/USD combined cap."""
import sqlite3,json,math,os
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime,timezone,timedelta
ROOT=Path(__file__).resolve().parents[1]
class BudgetStop(RuntimeError):pass
def utc():return datetime.now(timezone.utc).isoformat()
def deepseek_paper_cap(policy,at=None):
    """Only the paper allocation changes with tariff; the combined cap never does."""
    at=(at or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=8)))
    peak=at.weekday()<5 and (9<=at.hour<12 or 14<=at.hour<18)
    cap=policy.get('deepseek_per_paper_peak_cap_cny' if peak else 'deepseek_per_paper_offpeak_cap_cny',policy.get('deepseek_per_paper_cap_cny',float('inf')))
    # A continuation carries already-paid peak charges. Preserve its originally
    # allocated peak allowance, never increase above the configured peak cap.
    carry=cap if policy.get('request_start_tariff_ceiling') else policy.get('deepseek_per_paper_peak_cost_carryover_cap_cny',cap)
    return min(max(cap,carry),policy.get('deepseek_per_paper_peak_cap_cny',max(cap,carry)))
class Budget:
    def __init__(self,run_dir=None,ledger_dir=None,policy=None):
        self.run=Path(run_dir or os.environ.get('CA_PRODUCTION_RUN',ROOT/'reports/production_risk_fix3_20261125'))
        self.policy=policy or json.loads((self.run/'run_policy.json').read_text(encoding='utf8'));self.wave=self.policy['wave_id'];self.folder=Path(ledger_dir or self.run/'ledgers');self.folder.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:db.execute('CREATE TABLE IF NOT EXISTS calls (key TEXT PRIMARY KEY,provider TEXT,paper TEXT,phase TEXT,wave TEXT,state TEXT,reserved REAL,cost REAL,started TEXT,ended TEXT,audit TEXT)')
    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.folder/'combined_budget.sqlite',timeout=60);db.row_factory=sqlite3.Row
        try:yield db;db.commit()
        except Exception:db.rollback();raise  # except-class: reraise
        finally:db.close()
    def records(self,all_waves=False):
        with self.connect() as db:return [dict(r) for r in db.execute('SELECT * FROM calls ORDER BY started')]
    def check_totals(self,rows,items,at):
        p=self.policy
        upper=lambda r:r['cost'] if r.get('state')=='settled' else r['reserved']
        usd=sum(upper(r) for r in rows+items if r['provider']=='openai');cny=sum(upper(r) for r in rows+items if r['provider']=='deepseek')
        if usd>p['wave_openai_cap_usd']+1e-10:raise BudgetStop('OpenAI repair hard cap')
        ceiling=p['combined_cap_cny']
        if p.get('request_start_tariff_ceiling'):
            from .common import peak
            ceiling=p['combined_peak_cap_cny'] if peak(at) else p['combined_offpeak_cap_cny']
        if cny+usd*p['usd_cny_budget_rate']>ceiling+1e-10:raise BudgetStop('Combined request-start CNY hard cap')  # raise-class: budget
        for pid in {i['paper'] for i in items}:
            rr=[r for r in rows+items if r['paper']==pid and r['provider']=='deepseek']
            if len(rr)>p['deepseek_per_paper_max_calls']:raise BudgetStop('Per-paper request cap')
            if sum(upper(r) for r in rr)>deepseek_paper_cap(p,at)+1e-10:raise BudgetStop('Per-paper cost cap')

    def reserve_many(self,items,dispatch_at=None):
        p=self.policy
        if (self.run/'STOP_NEW_REQUESTS').exists():raise BudgetStop('Repair stopped')
        allowed=set(p['allowed_paper_ids'])
        if any(i['paper'] not in allowed for i in items):raise BudgetStop('Paper outside exactly-three repair scope')
        if any(i['provider'] not in ('deepseek','openai') or not math.isfinite(i['reserved']) or i['reserved']<0 for i in items):raise ValueError('Invalid reservation')
        if p.get('allowed_providers') and any(i['provider'] not in p['allowed_providers'] for i in items):raise BudgetStop('Provider outside policy')  # raise-class: budget
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE');rows=[dict(r) for r in db.execute('SELECT * FROM calls')]
            if set(i['key'] for i in items)&{r['key'] for r in rows}:raise BudgetStop('Reserved request cannot be dispatched twice')
            at=dispatch_at() if callable(dispatch_at) else dispatch_at or datetime.now(timezone.utc)
            self.check_totals(rows,items,at)
            db.executemany('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?)',[(i['key'],i['provider'],i['paper'],i['phase'],self.wave,'reserved',i['reserved'],None,at.isoformat(),None,None) for i in items])
        return at

    def authorize_dispatch(self,key,dispatch_at=None):
        """Recheck after local persistence; delayed calls cannot use a prior tariff."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE');rows=[dict(r) for r in db.execute('SELECT * FROM calls')]
            target=next((r for r in rows if r['key']==key),None)
            if target is None or target['state']!='reserved':raise BudgetStop('Request is not reserved for dispatch')  # raise-class: budget
            at=dispatch_at() if callable(dispatch_at) else dispatch_at or datetime.now(timezone.utc)
            self.check_totals([r for r in rows if r['key']!=key],[target],at)
            db.execute('UPDATE calls SET started=? WHERE key=?',(at.isoformat(),key))
        return at
    def settle(self,key,cost,audit):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE');r=db.execute('SELECT * FROM calls WHERE key=?',(key,)).fetchone()
            if not r:raise KeyError(key)
            if r['state']=='settled':return
            if cost is not None and (not math.isfinite(cost) or cost<0 or cost>r['reserved']+1e-9):raise ValueError('Invalid or excess settlement')
            db.execute('UPDATE calls SET state=?,cost=?,ended=?,audit=? WHERE key=?',('settled' if cost is not None else 'unknown',cost,utc(),json.dumps(audit,ensure_ascii=False),key))
    def totals(self):
        rows=self.records();d={}
        for provider,label in [('deepseek','deepseek_cny'),('openai','openai_usd')]:
            rr=[r for r in rows if r['provider']==provider];d[label]=sum(r['cost'] or 0 for r in rr);d[label+'_maximum']=sum(r['cost'] if r['state']=='settled' else r['reserved'] for r in rr)
        d.update(combined_cny_maximum=d['deepseek_cny_maximum']+d['openai_usd_maximum']*self.policy['usd_cny_budget_rate'],combined_cny_at_budget_fx=d['deepseek_cny']+d['openai_usd']*self.policy['usd_cny_budget_rate'],usd_cny_budget_rate=self.policy['usd_cny_budget_rate'],calls=len(rows),unsettled=sum(r['state']!='settled' for r in rows),wave_id=self.wave)
        return d
