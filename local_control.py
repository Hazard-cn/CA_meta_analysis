"""Owned local bridge/mirror lifecycle and durable MCP recovery audit."""
from pathlib import Path
import argparse,base64,json,os,subprocess,sys,time,uuid,zipfile
import psutil
from guard_core import read,sha,atomic_json,verify_checkpoint,cache_key
sys.path.insert(0,str(Path(__file__).resolve().parent/'baseline'))
from prefetch_bridge import RefreshSafeTransport
from mcp_file_bridge import verify_archive

HERE=Path(__file__).resolve().parent


def alive(row):
    try:
        p=psutil.Process(row['pid'])
        return abs(p.create_time()-row['created_unix'])<.01 and not p.status()==psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:return False


def process_status(control):
    ledger=control/'owned_local_processes.json';data=read(ledger) if ledger.exists() else {}
    return {k:{**v,'alive':alive(v)} for k,v in data.items()}


def ensure(c,control):
    current=process_status(control)
    retry_path=control/'local_supervisor_retry_budget.json'
    budgets=read(retry_path) if retry_path.exists() else {}
    archive_progress=sum(1 for p in (Path(c['results'])/'batches').glob('*/verified.json') if read(p).get('status')=='complete')
    checkpoint_progress=len(list((control/'checkpoints').glob('*.zip')))
    commands={
      'bridge':[sys.executable,'-u',str(HERE/'bridge_supervisor.py'),'--runtime',c['runtime'],'--connection',c['connection'],
        '--bundle-root',c['cloud'],'--output',c['results'],'--remote-root',c['remote_root'].lstrip('/')],
      'mirror':[sys.executable,'-u',str(HERE/'checkpoint_mirror.py'),'--connection',c['connection'],
        '--remote-root',c['remote_root'].lstrip('/'),'--output',str(control/'checkpoints')]}
    for role,cmd in commands.items():
        if current.get(role,{}).get('alive'):continue
        progress=archive_progress if role=='bridge' else checkpoint_progress
        budget=budgets.get(role,{'attempts':0,'progress':progress,'runtime':c['runtime']})
        if progress>budget['progress'] or budget['runtime']!=c['runtime']:
            budget={'attempts':0,'progress':progress,'runtime':c['runtime']}
        if budget['attempts']>=3:raise RuntimeError('owned '+role+' supervisor restart budget exhausted; preserve outputs')
        budget['attempts']+=1;budgets[role]=budget;atomic_json(retry_path,budgets)
        logfile=control/(role+'_'+str(time.time_ns())+'.log')
        with logfile.open('wb') as f:
            p=subprocess.Popen(cmd,stdout=f,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        current[role]={'pid':p.pid,'created_unix':psutil.Process(p.pid).create_time(),'script':str(HERE/(role+'_supervisor.py' if role=='bridge' else 'checkpoint_mirror.py')),'log':str(logfile)}
    atomic_json(control/'owned_local_processes.json',current)
    return process_status(control)


def stop(control):
    rows=process_status(control)
    for row in rows.values():
        if not row['alive']:continue
        p=psutil.Process(row['pid']);children=p.children(recursive=True)
        for child in reversed(children):
            try:child.terminate()
            except psutil.NoSuchProcess:pass
        p.terminate();_,pending=psutil.wait_procs(children+[p],timeout=8)
        for x in pending:
            try:x.kill()
            except psutil.NoSuchProcess:pass
        _,pending=psutil.wait_procs(pending,timeout=8)
        if pending:raise RuntimeError('owned local process did not exit; preserve runtime')
    return process_status(control)


def seed_archive(c,control):
    plan=read(Path(c['cloud'])/'code/mcp_plan.json');payload={};completed=0
    for b in plan['batches']:
        folder=Path(c['results'])/'batches'/b['id'];v=folder/'verified.json'
        if not v.exists():continue
        ack=read(v);checked=verify_archive(folder/'results.zip',read(folder/'remote_receipt.json'),b)
        if ack['status']!='complete' or ack['archive_sha256']!=checked['archive_sha256']:raise ValueError('invalid completed archive for restore')
        payload['acks/'+b['id']+'.json']=v;completed+=1
    checkpoints=0;identity=c['execution_identity']
    for p in sorted((control/'checkpoints').glob('*.zip')):
        m=verify_checkpoint(p)
        if m['identity'].get('execution_identity')!=identity:continue
        if cache_key(m['identity'])+'.zip'!=p.name:raise ValueError('checkpoint identity filename differs')
        payload['checkpoints/'+p.name]=p;checkpoints+=1
    dest=control/('resume_'+str(time.time_ns())+'.zip')
    with zipfile.ZipFile(dest,'w',zipfile.ZIP_STORED) as z:
        for n,p in payload.items():z.write(p,n)
        z.writestr('RESUME_SHA256SUMS.json',json.dumps({n:sha(p) for n,p in payload.items()},sort_keys=True))
    return {'path':str(dest),'sha256':sha(dest),'completed_batches':completed,'checkpoints':checkpoints}


def main():
    ap=argparse.ArgumentParser();ap.add_argument('action',choices=['status','ensure','stop','record','budget','set-runtime','upload','seed-upload'])
    ap.add_argument('--config',type=Path,required=True);ap.add_argument('--data-b64',default='e30=');ap.add_argument('--data-json');a=ap.parse_args()
    c=read(a.config);control=Path(c['control']);control.mkdir(parents=True,exist_ok=True)
    data=json.loads(a.data_json) if a.data_json is not None else json.loads(base64.b64decode(a.data_b64));result={}
    if a.action=='status':
        done=control/'actions.json';result={'processes':process_status(control),'actions':read(done) if done.exists() else {},'runtime':c['runtime']}
        req=Path(c['results'])/'recovery_guard/mcp_requests';result['requests']=[read(p) for p in sorted(req.glob('*.json'))]
        att=Path(c['results'])/'recovery_guard/bridge_attention.json';result['bridge_attention']=read(att) if att.exists() else None
    elif a.action=='ensure':result=ensure(c,control)
    elif a.action=='stop':result=stop(control)
    elif a.action=='record':
        p=control/'actions.json';rows=read(p) if p.exists() else {};rows[data['id']]={**data,'unix':time.time()};atomic_json(p,rows);result={'recorded':data['id']}
    elif a.action=='budget':
        p=control/'runtime_recovery_budget.json'
        if not p.exists():raise ValueError('persistent recovery history must be initialized explicitly')
        b=read(p)
        if data['incident'] in b.get('reservations',{}):result={'reserved':True,**b}
        elif b['used']>=data.get('limit',2):result={'reserved':False,**b}
        else:
            b['used']+=1;b.setdefault('reservations',{})[data['incident']]={'unix':time.time(),'request_id':str(uuid.uuid4())};atomic_json(p,b);result={'reserved':True,**b}
    elif a.action=='set-runtime':
        if not data['runtime'].startswith('runtimes/ocr-v190-remaining2463-'):raise ValueError('unexpected runtime identity')
        c['runtime']=data['runtime'];c['session']=data['runtime']+'/sessions/ocr-v190-main'
        if data['runtime'] not in c['owned_runtime_names']:c['owned_runtime_names'].append(data['runtime'])
        atomic_json(a.config,c);result={'runtime':c['runtime'],'session':c['session']}
    elif a.action=='upload':
        t=RefreshSafeTransport(c['connection']);source=Path(data['local'])
        if sha(source)!=data['sha256']:raise ValueError('upload source hash differs')
        remote=data['remote'].lstrip('/')
        if not remote.startswith('content/ocr_v190'):raise ValueError('unexpected remote upload target')
        t.put_file(remote,source);result={'uploaded':remote,'sha256':data['sha256']}
    elif a.action=='seed-upload':
        result=seed_archive(c,control);t=RefreshSafeTransport(c['connection'])
        remote='content/ocr_v190_resume.zip';t.put_file(remote,Path(result['path']));result['remote_path']='/'+remote
    print(json.dumps(result))

if __name__=='__main__':main()
