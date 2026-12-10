"""Read-only process observations and quiescent output snapshots for the MCP owner."""
from pathlib import Path
import argparse,hashlib,json,os,time,uuid,zipfile
import psutil
from guard_core import read,sha,atomic_json

EXCLUDED={'ocr_v190_env','ocr_v190_models','ocr_v190_freeze_snapshots'}
QUIESCENT={'complete','boundary_paused','worker_failed','session_time_bound'}

def owned_processes(exclude_pids=()):
    result=[]
    for p in psutil.process_iter(['pid','create_time','cmdline']):
        try:
            if p.pid in set(exclude_pids)|{os.getpid()}:continue
            args=p.info['cmdline'] or []
            scripts=[x for x in args if x.startswith('/content/ocr_v190') and x.endswith('.py')]
            if scripts:result.append({'pid':p.pid,'created_unix':p.info['create_time'],'script':scripts[0]})
        except (psutil.NoSuchProcess,psutil.AccessDenied):continue
    return result

def observe(root,runtime):
    st=read(root/'status.json') if (root/'status.json').exists() else {}
    requests=[]
    for p in sorted((root/'recovery_guard/mcp_requests').glob('*.json')):
        requests.append(read(p))
    procs=owned_processes();workers=[p for p in procs if 'runtime_lease_watchdog.py' not in p['script']]
    ready=[]
    for p in sorted((root/'outbox').glob('*.ready.json')):
        r=read(p);ready.append({k:r.get(k) for k in ['batch','status','archive_sha256','archive_bytes']})
    return {'runtime':runtime,'observed_unix':time.time(),'status':{k:st.get(k) for k in ['status','batch','elapsed_seconds','computed_pending_archive','detail']},
        'completed_batches':len(st.get('completed',[])),'owned_processes':procs,'active_workers':len(workers),
        'ready_archives':ready,'requests':requests,'checkpoint_count':len(list((root/'checkpoints').glob('*.zip')))}

def output_roots(content):
    return sorted(p for p in content.iterdir() if p.name.startswith('ocr_v190') and p.name not in EXCLUDED)

def require_quiescent(root):
    st=read(root/'status.json');assert st['status'] in QUIESCENT,'dispatch is not at a safe boundary'
    active=owned_processes();assert not active,'owned workload or watchdog process still exists'
    return st

def source_inventory(content):
    result={}
    for root in output_roots(content):
        files=[root] if root.is_file() else sorted(p for p in root.rglob('*') if p.is_file())
        for p in files:
            assert not p.is_symlink() and p.resolve().is_relative_to(content.resolve()),'unsafe output path'
            result[p.relative_to(content).as_posix()]=sha(p)
    return result

def freeze(root,runtime,content):
    require_quiescent(root)
    owner=read(root/'recovery_guard/ownership.json');assert owner['runtime']==runtime and owner['owned_by_this_task']
    nonce=uuid.uuid4().hex;dest=content/'ocr_v190_freeze_snapshots'/nonce;dest.mkdir(parents=True,exist_ok=False)
    inventory=source_inventory(content);artifacts=[]
    for item in output_roots(content):
        selected={n:h for n,h in inventory.items() if n==item.name or n.startswith(item.name+'/')}
        if not selected:continue
        archive=dest/(item.name+'.zip')
        with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=1,allowZip64=True) as z:
            for n in selected:z.write(content/n,n)
            z.writestr('SNAPSHOT_SOURCE_SHA256SUMS.json',json.dumps(selected,sort_keys=True))
        artifacts.append({'id':'cloud:'+item.name,'sha256':sha(archive),'remote_path':str(archive),'kind':'snapshot_bundle','source_file_count':len(selected)})
    plan=read(root/'code/mcp_plan.json');byid={b['id']:b for b in plan['batches']}
    for p in sorted((root/'acks').glob('*.json')):
        a=read(p)
        if a.get('status')!='complete':continue
        assert a['batch'] in byid and a['source_sha256']==byid[a['batch']]['source_sha256'] and a['local_archive_verified']
        artifacts.append({'id':'completed:'+a['batch'],'sha256':a['archive_sha256'],'batch':a['batch'],'kind':'completed_local_archive'})
    require_quiescent(root);assert source_inventory(content)==inventory,'outputs changed during snapshot'
    snapshot={'runtime':runtime,'owned_by_task':True,'dispatch_paused':True,'active_workers':0,'complete_inventory':True,
        'nonce':nonce,'captured_unix':time.time(),'artifacts':artifacts,'source_inventory':inventory,
        'excluded_roots':sorted(EXCLUDED),'exclusion_reason':'environment, original model archives, and snapshot artifacts; model hashes retained in execution identity'}
    atomic_json(dest/'snapshot.json',snapshot);return snapshot

def recheck(root,runtime,content,nonce,refresh=False):
    assert len(nonce)==32 and all(c in '0123456789abcdef' for c in nonce)
    path=content/'ocr_v190_freeze_snapshots'/nonce/'snapshot.json';snapshot=read(path)
    assert snapshot['runtime']==runtime
    require_quiescent(root);assert source_inventory(content)==snapshot['source_inventory'],'frozen outputs changed'
    for a in snapshot['artifacts']:
        if a['kind']=='snapshot_bundle':assert sha(Path(a['remote_path']))==a['sha256']
    if refresh:snapshot['captured_unix']=time.time();atomic_json(path,snapshot)
    return {'quiescent':True,'unchanged':True,'snapshot':snapshot if refresh else None,
        'nonce':nonce,'snapshot_sha256':hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest()}

def main():
    ap=argparse.ArgumentParser();ap.add_argument('action',choices=['observe','freeze','recheck','refresh-snapshot'])
    ap.add_argument('--root',type=Path,required=True);ap.add_argument('--runtime',required=True);ap.add_argument('--nonce')
    ap.add_argument('--content',type=Path,default=Path('/content'));a=ap.parse_args()
    if a.action=='observe':result=observe(a.root,a.runtime)
    elif a.action=='freeze':result=freeze(a.root,a.runtime,a.content)
    else:result=recheck(a.root,a.runtime,a.content,a.nonce,a.action=='refresh-snapshot')
    if a.action=='freeze':
        result={k:result[k] for k in ['runtime','nonce','captured_unix']}|{'snapshot_path':str(a.content/'ocr_v190_freeze_snapshots'/result['nonce']/'snapshot.json')}
    elif a.action=='refresh-snapshot':
        result={k:v for k,v in result.items() if k!='snapshot'}|{'snapshot_path':str(a.content/'ocr_v190_freeze_snapshots'/a.nonce/'snapshot.json')}
    print(json.dumps(result))

if __name__=='__main__':main()
