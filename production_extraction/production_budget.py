"""Per-provider atomic wave/full reservation ledger; unresolved charges persist."""
import json,math,os,sqlite3
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime,timezone

ROOT=Path(__file__).resolve().parents[2]
class BudgetStop(RuntimeError):pass
def utc():return datetime.now(timezone.utc).isoformat()
class Budget:
    def __init__(self,run_dir=None,ledger_dir=None,policy=None):
        self.run=Path(run_dir or os.environ.get('CA_PRODUCTION_RUN',ROOT/'reports/production_wave01_20261124'))
        self.policy=policy or json.loads((self.run/'run_policy.json').read_text(encoding='utf8'))
        self.wave=self.policy['wave_id'];self.folder=Path(ledger_dir or ROOT/'data/curated/production_1874_20261124/ledgers');self.folder.mkdir(parents=True,exist_ok=True)
        for provider in ('deepseek','openai'):
            with self.connect(provider) as c:
                c.execute('PRAGMA journal_mode=WAL')
                c.execute('CREATE TABLE IF NOT EXISTS calls (key TEXT PRIMARY KEY,provider TEXT,paper TEXT,phase TEXT,wave TEXT,state TEXT,reserved REAL,cost REAL,started TEXT,ended TEXT,audit TEXT)')
    @contextmanager
    def connect(self,provider):
        c=sqlite3.connect(self.folder/(provider+'.sqlite'),timeout=60);c.row_factory=sqlite3.Row
        try:yield c;c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
    def records(self,all_waves=False):
        rows=[]
        for provider in ('deepseek','openai'):
            with self.connect(provider) as c:
                query='SELECT * FROM calls'+('' if all_waves else ' WHERE wave=?')
                rows.extend(dict(r) for r in c.execute(query,() if all_waves else (self.wave,)))
        return sorted(rows,key=lambda r:r['started'])
    def reserve_many(self,items):
        if not items:return
        if len({i['provider'] for i in items})!=1:raise ValueError('One provider per atomic transaction')
        provider=items[0]['provider'];policy=self.policy
        if provider not in ('deepseek','openai'):raise ValueError('Unknown provider')
        if self.wave not in policy['authorized_wave_ids']:raise BudgetStop('Wave not authorized')
        if (self.run/'STOP_NEW_REQUESTS').exists():raise BudgetStop('Wave stopped')
        if any(not math.isfinite(i['reserved']) or i['reserved']<0 for i in items):raise ValueError('Invalid reservation')
        if len({i['key'] for i in items})!=len(items):raise ValueError('Duplicate reservation key')
        if policy.get('require_manifest',True):
            allowed={r['paper_id'] for r in json.loads((self.run/'wave_manifest.json').read_text(encoding='utf8'))['papers']}
            if any(i['paper'] not in allowed for i in items):raise BudgetStop('Paper outside authorized wave')
        with self.connect(provider) as c:
            c.execute('BEGIN IMMEDIATE');rows=[dict(r) for r in c.execute('SELECT * FROM calls')]
            if any(i['key'] in {r['key'] for r in rows} for i in items):raise BudgetStop('Request already reserved; recover without repeat payment')
            amount=lambda r:r['cost'] if r['state']=='settled' else r['reserved']
            new=sum(i['reserved'] for i in items);full=sum(amount(r) for r in rows);wave=sum(amount(r) for r in rows if r['wave']==self.wave)
            soft,hard=(800,1000) if provider=='deepseek' else (90,100)
            cap=policy['wave_deepseek_cap_cny'] if provider=='deepseek' else policy['wave_openai_cap_usd']
            if full+new>hard+1e-9:raise BudgetStop(provider+' full hard stop')
            if full+new>soft+1e-9:raise BudgetStop(provider+' full soft stop; no routine dispatch')
            if wave+new>cap+1e-9:raise BudgetStop(provider+' wave hard cap')
            if provider=='deepseek':
                for pid in {i['paper'] for i in items}:
                    old=[r for r in rows if r['paper']==pid];adding=[i for i in items if i['paper']==pid]
                    if len(old)+len(adding)>policy['deepseek_per_paper_max_calls']:raise BudgetStop('Per-paper request cap')
                    if sum(amount(r) for r in old)+sum(i['reserved'] for i in adding)>policy['deepseek_per_paper_cap_cny']+1e-9:raise BudgetStop('Per-paper cost cap')
            c.executemany('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?)',[(i['key'],provider,i['paper'],i['phase'],self.wave,'reserved',i['reserved'],None,utc(),None,None) for i in items])
    def settle(self,key,cost,audit):
        if cost is not None and (not math.isfinite(cost) or cost<0):raise ValueError('Invalid settlement')
        for provider in ('deepseek','openai'):
            with self.connect(provider) as c:
                c.execute('BEGIN IMMEDIATE');row=c.execute('SELECT * FROM calls WHERE key=?',(key,)).fetchone()
                if not row:continue
                if row['state']=='settled':return
                if cost is not None and cost>row['reserved']+1e-9:raise RuntimeError('Reservation exceeded')
                c.execute('UPDATE calls SET state=?,cost=?,ended=?,audit=? WHERE key=?',('settled' if cost is not None else 'unknown',cost,utc(),json.dumps(audit,ensure_ascii=False),key));return
        raise KeyError(key)
    def totals(self):
        rows=self.records();allrows=self.records(True);out={}
        for provider,label in (('deepseek','deepseek_cny'),('openai','openai_usd')):
            rr=[r for r in rows if r['provider']==provider];aa=[r for r in allrows if r['provider']==provider]
            upper=lambda rs:sum(r['cost'] if r['state']=='settled' else r['reserved'] for r in rs)
            out[label]=sum(r['cost'] or 0 for r in rr);out[label+'_maximum']=upper(rr);out['full_'+label+'_maximum']=upper(aa)
        out.update(calls=len(rows),unsettled=sum(r['state']!='settled' for r in rows),wave_id=self.wave)
        return out
