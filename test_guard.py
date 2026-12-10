from pathlib import Path
import hashlib,json,os,subprocess,sys,time,zipfile
import pytest
from guard_core import (Policy,StallTracker,CheckpointStore,expected_regions,fingerprint,
                        verify_checkpoint,release_certificate,atomic_json,sha,read)
from guarded_batch import ManagedWorker,SubprocessProxy


def fixture(tmp_path,worker_code='pass\n'):
    work=tmp_path/'worker';inp=work/'input';out=work/'results';inp.mkdir(parents=True);out.mkdir()
    pdf=inp/'paper.pdf';pdf.write_bytes(b'PDF fixture');image=tmp_path/'crop.png';image.write_bytes(b'crop fixture')
    (inp/'run_local.py').write_text(worker_code,encoding='utf-8')
    atomic_json(inp/'sample_manifest.json',{'selected':[{'code':'S1','pdf':'paper.pdf','sha256':sha(pdf)}]})
    atomic_json(out/'S1/targets.json',{'source_sha256':sha(pdf),'targets':[
        {'id':f'p01_table_0{i}','pdf_page':1,'source_bbox_points':[0,0,10,10],'crop_file':str(image)} for i in [1,2]]})
    env={**os.environ,'OCR_WORKDIR':str(work),'OCR_MODEL_ROOT':'models','OCR_MAX_PIXELS':'786432','OCR_MAX_TOKENS':'4096'}
    expected=expected_regions(work,env)
    return work,env,expected


def raw(work,e,text='12.5'):
    base=work/'results'/e['paper']/e['region']/'baseline';base.mkdir(parents=True,exist_ok=True)
    (base/'raw_table.html').write_text(text,encoding='utf-8')
    atomic_json(base/'call.json',{'input_sha256':e['input_sha256'],'code_fingerprint':e['code_fingerprint'],'output_sha256':sha(base/'raw_table.html'),'predict_seconds':1})
    atomic_json(base/'raw_result.json',{'parsing_res_list':[{'block_content':text}]})
    return base.parent


def test_busy_gpu_is_not_mistaken_for_idle_stall():
    s=StallTracker(Policy(),0)
    for n in range(0,1200,10):assert s.observe(n,0,95) is None


def test_missing_gpu_measurement_does_not_trigger_idle_restart():
    s=StallTracker(Policy(),0)
    assert s.observe(700,0,None) is None


def test_logs_and_heartbeats_cannot_hide_no_committed_progress():
    s=StallTracker(Policy(),0)
    for n in range(0,600,10):assert s.observe(n,0,0) is None
    assert s.observe(600,0,0)=='no_progress_and_gpu_idle'


def test_progress_resets_idle_stall_clock():
    s=StallTracker(Policy(),0);s.observe(0,0,0)
    assert s.observe(590,1,0) is None
    assert s.observe(650,1,0) is None


def test_busy_process_has_explicit_hard_limit():
    s=StallTracker(Policy(),0)
    assert s.observe(1800,0,99)=='hard_no_progress_timeout'


def test_unfinished_raw_without_commit_is_not_reused(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));p=work/'results/S1/p01_table_01/baseline'
    p.mkdir(parents=True);(p/'raw_table.html').write_text('partial')
    assert CheckpointStore(tmp_path/'cp').harvest(work,ex)==[]


def test_checkpoint_identity_and_all_member_hashes_verified(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));p=raw(work,e)
    store=CheckpointStore(tmp_path/'cp');z=store.publish(p,e)
    assert verify_checkpoint(z,e)['identity']==e
    with pytest.raises(ValueError):verify_checkpoint(z,{**e,'source_sha256':'other paper'})


def test_corrupt_raw_blocks_checkpoint(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));p=raw(work,e)
    (p/'baseline/raw_table.html').write_text('changed')
    with pytest.raises(ValueError):CheckpointStore(tmp_path/'cp').publish(p,e)


def test_changed_code_or_crop_never_reuses_call(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));p=raw(work,e)
    for field in ['code_fingerprint','input_sha256']:
        with pytest.raises(ValueError):CheckpointStore(tmp_path/'cp').publish(p,{**e,field:'wrong'})


def test_cache_restore_preserves_existing_user_edit(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));p=raw(work,e);s=CheckpointStore(tmp_path/'cp');s.publish(p,e)
    (p/'baseline/raw_table.html').write_text('user edit')
    with pytest.raises(ValueError):s.restore(work,ex)
    assert (p/'baseline/raw_table.html').read_text()=='user edit'


def test_fresh_cache_restore_has_original_bytes(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));p=raw(work,e);s=CheckpointStore(tmp_path/'cp');s.publish(p,e)
    target=tmp_path/'fresh';assert s.restore(target,ex)==1
    assert (target/'results/S1/p01_table_01/baseline/raw_table.html').read_bytes()==(p/'baseline/raw_table.html').read_bytes()


def test_conflicting_repeated_prediction_is_not_silently_replaced(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));p=raw(work,e);s=CheckpointStore(tmp_path/'cp');z=s.publish(p,e);before=z.read_bytes()
    raw(work,e,'99.9')
    with pytest.raises(ValueError):s.publish(p,e)
    assert z.read_bytes()==before


def test_unsafe_archive_member_is_rejected(tmp_path):
    p=tmp_path/'bad.zip'
    with zipfile.ZipFile(p,'w') as z:z.writestr('../escape','x')
    with pytest.raises(ValueError):verify_checkpoint(p)


def snapshot(tmp_path):
    p=tmp_path/'result';p.write_bytes(b'original results')
    s={'runtime':'runtimes/owned','owned_by_task':True,'dispatch_paused':True,'active_workers':0,
       'complete_inventory':True,'nonce':'freeze-token','captured_unix':100,'artifacts':[{'id':'a','sha256':sha(p)}]}
    return s,{'a':{'path':str(p)}}


def test_release_requires_actual_local_bytes(tmp_path):
    s,i=snapshot(tmp_path);assert release_certificate(s,i,'runtimes/owned',110)['release_allowed']
    Path(i['a']['path']).write_bytes(b'changed')
    with pytest.raises(ValueError):release_certificate(s,i,'runtimes/owned',110)


@pytest.mark.parametrize('change',[{'owned_by_task':False},{'active_workers':1},{'dispatch_paused':False},{'complete_inventory':False},{'runtime':'runtimes/other'},{'captured_unix':-1000}])
def test_release_rejects_unsafe_state(tmp_path,change):
    s,i=snapshot(tmp_path)
    with pytest.raises(ValueError):release_certificate({**s,**change},i,'runtimes/owned',110)


def test_missing_archive_blocks_release(tmp_path):
    s,i=snapshot(tmp_path)
    with pytest.raises(ValueError):release_certificate(s,{},'runtimes/owned',110)


def test_transient_status_file_lock_retries_without_corruption(tmp_path,monkeypatch):
    p=tmp_path/'status.json';p.write_text('{"old": true}')
    original=Path.replace;calls=[]
    def locked(self,target):
        calls.append(1)
        if len(calls)<3:raise PermissionError('fixture lock')
        return original(self,target)
    monkeypatch.setattr(Path,'replace',locked)
    atomic_json(p,{'new':True},sleep=lambda n:None)
    assert read(p)=={'new':True} and len(calls)==3


def test_permanent_lock_preserves_old_and_temp(tmp_path,monkeypatch):
    p=tmp_path/'status.json';p.write_text('{"old": true}')
    monkeypatch.setattr(Path,'replace',lambda *_:(_ for _ in ()).throw(PermissionError('fixture lock')))
    with pytest.raises(PermissionError):atomic_json(p,{'new':True},attempts=2,sleep=lambda n:None)
    assert read(p)=={'old':True} and list(tmp_path.glob('*.tmp'))


FAKE_WORKER='''import os,json,pathlib,time,hashlib
w=pathlib.Path(os.environ['OCR_WORKDIR']);counter=pathlib.Path(os.environ['TEST_COUNTER']);first=not (w/'already_started').exists();(w/'already_started').write_text('yes')
for n in [1,2]:
 b=w/'results/S1'/f'p01_table_0{n}'/'baseline';b.mkdir(parents=True,exist_ok=True)
 if not (b/'call.json').exists():
  prior=json.loads(counter.read_text()) if counter.exists() else [];prior.append(n);counter.write_text(json.dumps(prior))
  r=b/'raw_table.html';r.write_text(str(n));c={'input_sha256':os.environ['TEST_IMAGE_SHA'],'code_fingerprint':os.environ['TEST_FP'],'output_sha256':hashlib.sha256(r.read_bytes()).hexdigest()};(b/'call.json').write_text(json.dumps(c))
 if first and n==1:
  while True: print('noisy heartbeat, no actual progress',flush=True);time.sleep(.05)
'''


def test_real_process_hang_recovers_only_missing_table(tmp_path):
    work,env,ex=fixture(tmp_path,FAKE_WORKER);e=next(iter(ex.values()));counter=tmp_path/'calls.json'
    env.update(TEST_COUNTER=str(counter),TEST_IMAGE_SHA=e['input_sha256'],TEST_FP=e['code_fingerprint'])
    with (work/'console.log').open('wb') as log:
        p=ManagedWorker([sys.executable,str(work/'input/run_local.py')],env=env,checkpoint_root=tmp_path/'cp',
            policy=Policy(.4,.15,4,3,1),gpu=lambda:0,stdout=log,stderr=subprocess.STDOUT)
        deadline=time.monotonic()+10
        try:
            while p.poll() is None and time.monotonic()<deadline:time.sleep(.05)
            assert p.poll()==0
        finally:p.terminate();p.wait(timeout=3)
    assert read(counter)==[1,2]  # The completed first table was NOT predicted a second time.
    assert p.retries==1 and len(list((tmp_path/'cp').glob('*.zip')))==2
    assert list((work.parent/'guard_preserved_attempts').rglob('raw_table.html'))


def test_repeated_hang_stops_after_one_retry_and_retains_completed_table(tmp_path):
    work,env,ex=fixture(tmp_path,FAKE_WORKER.replace('if first and n==1:','if n==1:'))
    e=next(iter(ex.values()));counter=tmp_path/'calls.json'
    env.update(TEST_COUNTER=str(counter),TEST_IMAGE_SHA=e['input_sha256'],TEST_FP=e['code_fingerprint'])
    with (work/'console.log').open('wb') as log:
        p=ManagedWorker([sys.executable,str(work/'input/run_local.py')],env=env,checkpoint_root=tmp_path/'cp',
            policy=Policy(.3,.1,3,3,1),gpu=lambda:0,stdout=log,stderr=subprocess.STDOUT)
        deadline=time.monotonic()+10
        try:
            while p.poll() is None and time.monotonic()<deadline:time.sleep(.05)
            assert p.poll() not in (None,0)
        finally:p.terminate();p.wait(timeout=3)
    assert p.retries==1 and read(counter)==[1]
    assert read(work/'recovery_guard/attention.json')['reason']=='retry_budget_exhausted'
    assert len(list((tmp_path/'cp').glob('*.zip')))==1


def test_non_gpu_error_is_not_blindly_retried(tmp_path):
    work,env,ex=fixture(tmp_path,"raise ValueError('source identity mismatch')\n")
    with (work/'console.log').open('wb') as log:
        p=ManagedWorker([sys.executable,str(work/'input/run_local.py')],env=env,checkpoint_root=tmp_path/'cp',
            gpu=lambda:0,stdout=log,stderr=subprocess.STDOUT)
        deadline=time.monotonic()+5
        try:
            while p.poll() is None and time.monotonic()<deadline:time.sleep(.05)
            assert p.poll()==1 and p.retries==0
        finally:p.terminate();p.wait(timeout=3)


def test_model_or_dependency_profile_change_invalidates_restored_cache(tmp_path):
    work,env,ex=fixture(tmp_path);e=next(iter(ex.values()));s=CheckpointStore(tmp_path/'cp');s.publish(raw(work,e),e)
    changed={k:{**v,'execution_identity':{'model_archive_sha256':['different']}} for k,v in ex.items()}
    assert s.restore(tmp_path/'fresh',changed)==0


def test_single_worker_run_path_uses_recovery_and_skips_completed_raw(tmp_path):
    work,env,ex=fixture(tmp_path,FAKE_WORKER);e=next(iter(ex.values()));counter=tmp_path/'calls.json'
    env.update(TEST_COUNTER=str(counter),TEST_IMAGE_SHA=e['input_sha256'],TEST_FP=e['code_fingerprint'])
    proxy=SubprocessProxy(tmp_path/'cp',Policy(.4,.15,4,3,1));proxy.gpu=lambda:0
    with (work/'console.log').open('wb') as log:
        result=proxy.run([sys.executable,str(work/'input/run_local.py')],env=env,check=True,stdout=log,stderr=subprocess.STDOUT)
    assert result.returncode==0 and proxy.workers[0].retries==1 and read(counter)==[1,2]
