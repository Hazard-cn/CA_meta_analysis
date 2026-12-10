"""MCP-invoked lifecycle; never terminates an active OCR batch or deletes a runtime."""
from pathlib import Path
import argparse,json,os,subprocess,time,zipfile,sys
import psutil
from guard_core import read,sha,atomic_json
from runtime_control import owned_processes,QUIESCENT
ROOT=Path('/content/ocr_v190_mcp');HERE=Path(__file__).resolve().parent


def verify_identity():
    identity=read(HERE/'execution_identity.json')
    for name,h in identity['model_archive_sha256'].items():
        if sha(Path('/content/ocr_v190_models')/name)!=h:raise ValueError('model archive changed')
    code="import importlib.metadata as m,json;print(json.dumps({n:m.version(n) for n in "+repr(list(identity['package_versions']))+"}))"
    versions=json.loads(subprocess.check_output(['/content/ocr_v190_env/bin/python','-c',code],text=True))
    if versions!=identity['package_versions']:raise ValueError('installed versions changed')
    return identity


def start(runtime):
    processes=owned_processes()
    workload=[p for p in processes if 'runtime_lease_watchdog.py' not in p['script']]
    if workload:raise RuntimeError('owned dispatcher or workers already running')
    if processes:stop_watchdog()
    st=read(ROOT/'status.json') if (ROOT/'status.json').exists() else {}
    if st and st.get('status') not in QUIESCENT:raise RuntimeError('not at a verified batch boundary')
    if st.get('computed_pending_archive'):raise RuntimeError('unarchived pending output remains')
    if st.get('status')=='worker_failed':raise RuntimeError('failed output needs preserved recovery before queue restart')
    identity=verify_identity()
    (ROOT/'checkpoints').mkdir(exist_ok=True)
    (ROOT/'stop_after_batch').unlink(missing_ok=True)
    atomic_json(ROOT/'recovery_guard/ownership.json',{'runtime':runtime,'owned_by_this_task':True})
    env={**os.environ,'CUDA_MODULE_LOADING':'EAGER','CUDA_MODULE_DATA_LOADING':'EAGER',
         'OCR_RECOVERY_EXECUTION_IDENTITY':json.dumps(identity),'OCR_CHECKPOINT_ROOT':str(ROOT/'checkpoints')}
    commands={
      'dispatcher':['/content/ocr_v190_env/bin/python','-u',str(HERE/'guarded_cloud_worker.py'),'--root',str(ROOT),
        '--python','/content/ocr_v190_env/bin/python','--orchestration',str(HERE),'--max-seconds','7200','--table-workers','3','--ack-timeout','600','--max-pending-archives','2'],
      'watchdog':['/content/ocr_v190_env/bin/python','-u',str(HERE/'runtime_lease_watchdog.py'),'--root',str(ROOT),'--runtime',runtime]}
    out={}
    for role,cmd in commands.items():
        path=ROOT/('guard_'+role+'_'+str(time.time_ns())+'.log')
        with path.open('wb') as log:p=subprocess.Popen(cmd,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        out[role]={'pid':p.pid,'created_unix':psutil.Process(p.pid).create_time(),'log':str(path)}
    atomic_json(ROOT/'recovery_guard/owned_cloud_processes.json',out)
    return {'started':out,'table_workers':3,'cuda_module_loading':'EAGER','cuda_module_data_loading':'EAGER'}


def stop_watchdog():
    for row in owned_processes():
        if Path(row['script']).name!='runtime_lease_watchdog.py':continue
        p=psutil.Process(row['pid'])
        if abs(p.create_time()-row['created_unix'])>.01:raise RuntimeError('watchdog identity changed')
        p.terminate()
        try:p.wait(timeout=8)
        except psutil.TimeoutExpired:p.kill();p.wait(timeout=8)


def main():
    ap=argparse.ArgumentParser();ap.add_argument('action',choices=['pause','start','stop-watchdog','identity'])
    ap.add_argument('--runtime',required=True);a=ap.parse_args()
    if a.action=='start':out=start(a.runtime)
    elif a.action=='identity':out=verify_identity()
    elif a.action=='stop-watchdog':stop_watchdog();out={'watchdog_stopped':True}
    else:(ROOT/'stop_after_batch').write_text('MCP requested safe batch boundary');out={'boundary_pause_requested':True}
    print(json.dumps(out))

if __name__=='__main__':main()
