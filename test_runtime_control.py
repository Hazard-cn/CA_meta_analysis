from pathlib import Path
import json,time,zipfile
import pytest
import runtime_control as rc
from guard_core import atomic_json,sha,release_certificate
from snapshot_mirror import verify_snapshot,verify_bundle
from bridge_supervisor import classify
from guarded_batch import ManagedWorker


def cloud(tmp_path,monkeypatch):
    content=tmp_path/'content';root=content/'ocr_v190_mcp';root.mkdir(parents=True)
    monkeypatch.setattr(rc,'owned_processes',lambda:[])
    atomic_json(root/'status.json',{'status':'boundary_paused'})
    atomic_json(root/'recovery_guard/ownership.json',{'runtime':'runtimes/test','owned_by_this_task':True})
    atomic_json(root/'code/mcp_plan.json',{'batches':[]})
    (root/'partial_raw.html').write_text('12.5')
    attempt=content/'ocr_v190_prior_failed';attempt.mkdir();(attempt/'raw.json').write_text('{}')
    env=content/'ocr_v190_env';env.mkdir();(env/'binary').write_text('exclude dependency')
    return content,root


def test_freeze_covers_partial_and_prior_attempts_and_rejects_changes(tmp_path,monkeypatch):
    content,root=cloud(tmp_path,monkeypatch);s=rc.freeze(root,'runtimes/test',content)
    assert 'ocr_v190_prior_failed/raw.json' in s['source_inventory']
    assert 'ocr_v190_mcp/partial_raw.html' in s['source_inventory']
    assert all(not n.startswith('ocr_v190_env/') for n in s['source_inventory'])
    local={a['id']:{'path':a['remote_path']} for a in s['artifacts']}
    assert verify_snapshot(s,local)==len(s['source_inventory'])
    cert=release_certificate(s,local,s['runtime'],time.time())
    check=rc.recheck(root,s['runtime'],content,s['nonce'])
    assert check['snapshot_sha256']==cert['snapshot_sha256']
    (root/'partial_raw.html').write_text('13.5')
    with pytest.raises(AssertionError,match='changed'):rc.recheck(root,s['runtime'],content,s['nonce'])


def test_freeze_refuses_live_worker(tmp_path,monkeypatch):
    content,root=cloud(tmp_path,monkeypatch)
    monkeypatch.setattr(rc,'owned_processes',lambda:[{'pid':1}])
    with pytest.raises(AssertionError,match='still exists'):rc.freeze(root,'runtimes/test',content)


def test_incomplete_source_coverage_does_not_get_certificate(tmp_path,monkeypatch):
    content,root=cloud(tmp_path,monkeypatch);s=rc.freeze(root,'runtimes/test',content)
    local={a['id']:{'path':a['remote_path']} for a in s['artifacts']}
    s['source_inventory']['missing/raw.html']='0'*64
    with pytest.raises(ValueError,match='omits'):verify_snapshot(s,local)


@pytest.mark.parametrize('message',['expected remote archive missing','runtime plan endpoint unavailable'])
def test_file_404_requests_connection_refresh_not_recreation(message):
    assert classify(message)=='connection'


def test_bounded_force_kill_does_not_recurse(monkeypatch):
    import guarded_batch as gb
    class Resistant:
        pid=987654321
        kills=0
        terms=0
        def poll(self):return None
        def terminate(self):self.terms+=1
        def kill(self):self.kills+=1
        def wait(self,timeout):raise gb.REAL.TimeoutExpired('test',timeout)
    w=object.__new__(ManagedWorker);w.proc=Resistant()
    monkeypatch.setattr(gb.os,'name','nt')
    with pytest.raises(RuntimeError,match='bounded TERM/KILL'):w._stop_owned()
    assert w.proc.kills==1 and w.proc.terms==1


def test_gate_wait_is_not_inference_stall(tmp_path,monkeypatch):
    import guarded_batch as gb
    class Running:
        pid=42
        def poll(self):return None
    class Store:
        def harvest(self,*a):return []
    w=object.__new__(ManagedWorker);w.proc=Running();w.closed=False;w.last_check=-1e9
    w.policy=gb.Policy(no_progress_seconds=.01,idle_seconds=0,hard_no_progress_seconds=.02)
    w.tracker=gb.StallTracker(w.policy,0);w.store=Store();w.work=tmp_path;w.expected={}
    w.gate=(tmp_path/'ready.json',tmp_path/'go.json');atomic_json(w.gate[0],{'pid':42})
    w.gpu=lambda:0
    w._retry=lambda reason:pytest.fail('healthy gate waiter was retried')
    assert w.poll() is None
    assert w.tracker.last_progress>0


def test_local_supervisor_restarts_have_persistent_limit(tmp_path,monkeypatch):
    import local_control as lc
    control=tmp_path/'control';control.mkdir()
    atomic_json(control/'local_supervisor_retry_budget.json',{'bridge':{'attempts':3,'progress':0,'runtime':'runtimes/ours'}})
    monkeypatch.setattr(lc,'process_status',lambda p:{})
    monkeypatch.setattr(lc.subprocess,'Popen',lambda *a,**k:pytest.fail('exhausted supervisor was restarted'))
    config={'runtime':'runtimes/ours','connection':'temporary','cloud':str(tmp_path),'results':str(tmp_path/'results'),'remote_root':'/content/ocr_v190_mcp'}
    with pytest.raises(RuntimeError,match='restart budget exhausted'):lc.ensure(config,control)
