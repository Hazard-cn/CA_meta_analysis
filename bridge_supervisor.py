"""Restart only this supervisor's own archive bridge, with finite retry budgets.

Must REPLACE the old bridge at a verified batch boundary, not run beside it.
MCP-level refresh/release requests are consumed by mcp_action_adapter.js.
"""
from pathlib import Path
import argparse,os,subprocess,sys,time,json,hashlib
from guard_core import atomic_json,sha,read
from coordinator import request


def classify(text):
    text=text.lower()
    if any(x in text for x in ['hash mismatch','identity mismatch','existing result differs','unsafe ','cannot be reused','runtime plan differs']):return 'integrity'
    if any(x in text for x in ['permissionerror','winerror 5','winerror 32']):return 'file_lock'
    if any(x in text for x in ['connection failed','transport unavailable','authentication/transport','runtime status disappeared','runtime status unavailable','timeout','temporary connection','expected remote archive missing','runtime plan endpoint unavailable']):return 'connection'
    return 'unknown'


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--runtime',required=True);ap.add_argument('--connection',required=True)
    ap.add_argument('--bundle-root',required=True);ap.add_argument('--output',type=Path,required=True)
    ap.add_argument('--remote-root',default='content/ocr_v190_mcp');a=ap.parse_args()
    here=Path(__file__).resolve().parent
    for n,h in read(here/'BASELINE_SHA256.json').items():
        if sha(here/'baseline'/n)!=h:raise ValueError('baseline changed')
    for n,h in read(here/'ADAPTED_SHA256.json').items():
        if sha(here/n)!=h:raise ValueError('adapted control file changed')
    control=a.output/'recovery_guard';control.mkdir(parents=True,exist_ok=True)
    # OS lock is released on crash. The file is an audit marker, not a stale PID lock.
    lock=(control/'bridge_supervisor.lock').open('a+b');lock.seek(0);lock.write(b'1');lock.flush();lock.seek(0)
    if os.name=='nt':
        import msvcrt
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    else:
        import fcntl
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    ledger=control/'bridge_retry_ledger.json';state=read(ledger) if ledger.exists() else {'attempts':0,'last_verified':0}
    proc=None
    try:
        while True:
            completed=sum(1 for p in (a.output/'batches').glob('*/verified.json') if read(p).get('status')=='complete')
            if completed>state['last_verified']:state={'attempts':0,'last_verified':completed}
            if state['attempts']>=3:
                request(control/'mcp_requests',a.runtime,str(completed),'pause_dispatch_preserve_unmirrored_outputs')
                return 2
            state['attempts']+=1;atomic_json(ledger,state)
            logpath=control/f'bridge_{int(time.time())}_{state["attempts"]}.log'
            command=[sys.executable,'-u',str(here/'adapted_prefetch_bridge.py'),'--connection',a.connection,
                '--bundle-root',a.bundle_root,'--output',str(a.output),'--remote-root',a.remote_root]
            with logpath.open('wb') as log:
                proc=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                while proc.poll() is None:time.sleep(3)
            rc=proc.returncode;proc=None
            if rc==0:return 0
            kind=classify(logpath.read_text(errors='replace')[-12000:])
            atomic_json(control/'bridge_attention.json',{'kind':kind,'attempt':state['attempts'],'log':str(logpath),'unix':time.time()})
            if kind in ('integrity','unknown'):
                request(control/'mcp_requests',a.runtime,str(completed),'stop_for_integrity_review',{'kind':kind});return 3
            request(control/'mcp_requests',a.runtime,str(completed)+':attempt:'+str(state['attempts']),
                'refresh_connection_and_recover_archives' if kind=='connection' else 'restart_owned_bridge',{'attempt':state['attempts']})
            time.sleep(15)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:proc.wait(timeout=8)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        lock.close()


if __name__=='__main__':sys.exit(main())
