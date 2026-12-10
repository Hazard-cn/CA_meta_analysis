"""Deploy only the two audited Python modules. Do not start a worker, change budgets or read credentials."""
import base64
import json
from pathlib import Path
import subprocess
import sys
from meta50_adapter import H, OUT, save, sha
sys.path.insert(0,str(H))
from remote_probe import SSH

REMOTE="""
from pathlib import Path
import base64,hashlib,json,os,tempfile,ast
root=Path.home()/'CA_meta_analysis_mac/hybrid50_20261119'
assert (root/'mac_cc_worker.py').is_file() and not (root/'phase_b_control/approved.json').exists()
target=root/'phase_b_preflight'
assert not target.is_symlink()
target.mkdir(exist_ok=True)
receipt={}
for name,(b64,h) in bundle.items():
    assert name in ('fuse.py','mac_pilot.py')
    data=base64.b64decode(b64)
    assert hashlib.sha256(data).hexdigest()==h
    ast.parse(data)
    path=target/name
    assert not path.is_symlink()
    before=hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ''
    if before!=h:
        with tempfile.NamedTemporaryFile(dir=target,delete=False) as tmp:
            tmp.write(data);tmp.flush();os.fsync(tmp.fileno())
        os.replace(tmp.name,path)
    receipt[name]={'old_sha256':before,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    assert receipt[name]['sha256']==h
print(json.dumps({'remote_directory':str(target),'files':receipt,'approved_json_exists':(root/'phase_b_control/approved.json').exists(),'worker_started':False}))
"""
if __name__=='__main__':
    files=[H/'phase_b_preflight'/n for n in ('fuse.py','mac_pilot.py')]
    bundle={p.name:(base64.b64encode(p.read_bytes()).decode(),sha(p)) for p in files}
    result=subprocess.run([*SSH,'python3 -'],input='bundle='+repr(bundle)+'\n'+REMOTE,text=True,capture_output=True,timeout=35)
    if result.returncode:raise SystemExit(result.stderr[-400:])
    r=json.loads(result.stdout);save(OUT/'mac_config_sync.json',r);print(r)
