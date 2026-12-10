import json,shutil
from pathlib import Path
import pytest
from coordinator import decide,request
from bridge_supervisor import classify
from checkpoint_mirror import mirror_once
from guard_core import CheckpointStore,read
from test_guard import fixture,raw


def test_network_disconnect_does_not_recreate_runtime():
    assert decide({'connection_available':False})=='refresh_connection_and_recover_archives'


def test_confirmed_runtime_loss_has_finite_recreation_budget():
    assert decide({'runtime_confirmed_missing':True,'runtime_recreations':0})=='recreate_runtime_and_restore_checkpoints'
    assert decide({'runtime_confirmed_missing':True,'runtime_recreations':2})=='stop_and_report_budget_exhausted'


def test_ready_cloud_archive_is_recovered_before_idle_release():
    assert decide({'connection_available':True,'archive_ready_unverified':2,'active_workers':0,'idle_seconds':1000})=='recover_existing_archives_first'


def test_unknown_process_state_never_permits_release():
    assert decide({'connection_available':True,'idle_seconds':1000})=='continue'


def test_active_worker_never_permits_idle_release():
    assert decide({'connection_available':True,'active_workers':1,'idle_seconds':1000,'phase':'running'})=='continue'


def test_idle_release_requests_verification_instead_of_direct_delete():
    assert decide({'connection_available':True,'active_workers':0,'idle_seconds':600})=='freeze_archive_verify_then_release'


def test_action_request_is_idempotent(tmp_path):
    a=request(tmp_path,'runtimes/test','incident1','restart_owned_bridge')
    b=request(tmp_path,'runtimes/test','incident1','restart_owned_bridge')
    assert a==b and len(list(tmp_path.glob('*.json')))==1


def test_integrity_error_is_not_treated_as_retryable_transport():
    assert classify('ValueError: downloaded archive SHA hash mismatch')=='integrity'
    assert classify('PermissionError [WinError 5]')=='file_lock'
    assert classify('RuntimeError: runtime file transport connection failed')=='connection'
    assert classify('Runtime status unavailable; verify MCP runtime before resuming')=='connection'


class FakeTransport:
    def __init__(self,archive):self.archive=archive;self.downloads=0
    def path(self,p):return p
    def request(self,*args,**kw):
        archive=self.archive
        class Result:
            def json(self):return {'type':'directory','content':[{'type':'file','name':archive.name}]}
        return Result()
    def download(self,remote,target):self.downloads+=1;shutil.copyfile(self.archive,target)


def test_mirror_recovers_without_reinference_and_skips_existing_checkpoint(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));source=CheckpointStore(tmp_path/'remote').publish(raw(work,e),e)
    t=FakeTransport(source);dest=tmp_path/'local'
    assert mirror_once(t,'content/run/checkpoints',dest)['new']==1
    assert mirror_once(t,'content/run/checkpoints',dest)['new']==0
    assert t.downloads==1 and read(dest/'mirror_inventory.json')['artifacts'][0]['sha256']


def test_corrupted_download_is_not_acknowledged(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));source=CheckpointStore(tmp_path/'remote').publish(raw(work,e),e)
    source.write_bytes(b'not a ZIP');dest=tmp_path/'local'
    import zipfile
    with pytest.raises(zipfile.BadZipFile):mirror_once(FakeTransport(source),'content/run/checkpoints',dest)
    assert not (dest/source.name).exists() and not (dest/'mirror_inventory.json').exists()


def test_missing_checkpoint_endpoint_never_renews_a_healthy_lease(tmp_path):
    class Missing:
        def path(self,p):return p
        def request(self,*a,**kw):return None
    with pytest.raises(RuntimeError,match='refresh MCP connection'):
        mirror_once(Missing(),'content/run/checkpoints',tmp_path/'local')
    assert not (tmp_path/'local/mirror_inventory.json').exists()
