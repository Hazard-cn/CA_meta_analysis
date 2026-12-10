"""Exercise the real frozen two-shard scheduler with a deterministic fake model.

No PDF parser, OCR model, GPU, network or Colab runtime is invoked.
"""
from pathlib import Path
import hashlib,json,os,sys,zipfile
import pytest
from PIL import Image
import guarded_batch
from guard_core import Policy,atomic_json,fingerprint,read,sha,expected_regions,CheckpointStore


FAKE_SCIENTIFIC_RUNNER='''from pathlib import Path
import os,json,time,hashlib,zipfile
w=Path(os.environ['OCR_WORKDIR']);out=w/'results';inp=w/'input'
load=lambda p:json.loads(p.read_text())
save=lambda p,d:p.write_text(json.dumps(d))
digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
fp=load(out/'scan_fingerprint.json')['sha256'];records=[];latency=0;model=None
first=not (w/'started').exists();(w/'started').write_text('yes')
for paper in load(inp/'sample_manifest.json')['selected']:
 for t in load(out/paper['code']/'targets.json')['targets']:
  region=out/paper['code']/t['id'];base=region/'baseline';base.mkdir(parents=True,exist_ok=True)
  raw=base/'raw_table.html';call=base/'call.json'
  if not call.exists():
   if model is None:
    from paddleocr import PaddleOCRVL
    model=PaddleOCRVL()
   counter=Path(os.environ['TEST_CALL_DIR'])/t['id'];counter.write_text(str(int(counter.read_text())+1) if counter.exists() else '1')
   raw.write_text('<table><tr><td>12.5</td></tr></table>')
   save(call,{'input_sha256':digest(Path(t['crop_file'])),'code_fingerprint':fp,'output_sha256':digest(raw),'predict_seconds':1})
   latency+=1
  if first and w.name=='worker_0' and os.environ.get('TEST_INJECT_HANG','1')=='1':
   while True:time.sleep(.05)
  candidate=region/'candidate_table.html';candidate.write_bytes(raw.read_bytes())
  records.append({'paper':paper['code'],'region':t['id'],'pdf_page':1,'status':'processed','candidate_sha256':digest(candidate)})
summary={'status':'complete','tables':records,'code_fingerprint':fp,'max_pixels':786432,'max_new_tokens':4096,
 'predict_seconds':latency,'precision':'fixture','worker_wall_seconds':1,'vl_model_load_seconds':0}
save(out/'summary.json',summary);(out/'effective_pipeline.yaml').write_text('fixture: true')
with zipfile.ZipFile(w/'results.zip','w') as z:z.write(out/'summary.json','summary.json')
'''


@pytest.mark.parametrize('workers,seeded,hang',[(2,0,True),(3,0,True),(3,3,False),(3,1,True)])
def test_capacity_batch_recovers_preserves_and_packages_evidence(tmp_path,monkeypatch,workers,seeded,hang):
    work=tmp_path/'batch';inp=work/'input';out=work/'results';inp.mkdir(parents=True);out.mkdir()
    pdf=inp/'paper.pdf';pdf.write_bytes(b'fixture PDF; precomputed scan only')
    (inp/'run_local.py').write_text(FAKE_SCIENTIFIC_RUNNER,encoding='utf-8')
    manifest={'max_papers':1,'excluded_sha256':[],
              'selected':[{'code':'S1','pdf':'paper.pdf','sha256':sha(pdf),'paper_id':'fixture'}]}
    atomic_json(inp/'sample_manifest.json',manifest)
    atomic_json(inp/'SHA256SUMS.json',{p.name:sha(p) for p in inp.iterdir()})
    model=tmp_path/'models';fp=fingerprint(inp,model,786432,4096)
    paper=out/'S1';paper.mkdir();targets=[]
    for i in range(1,workers+1):
        im=paper/f'crop_{i}.png';Image.new('RGB',(20,20),'white').save(im)
        targets.append({'id':f'p01_table_0{i}','pdf_page':1,'source_bbox_points':[0,0,10,10],'crop_file':str(im)})
    atomic_json(paper/'targets.json',{'source_sha256':sha(pdf),'targets':targets})
    atomic_json(out/'scan_fingerprint.json',{'sha256':fp});atomic_json(out/'scan_summary.json',{'fixture':True})
    calls=tmp_path/'calls';calls.mkdir();cp=tmp_path/'cp'
    fake=tmp_path/'fake_backend';fake.mkdir()
    (fake/'paddle.py').write_text('from types import SimpleNamespace\ndevice=SimpleNamespace(synchronize=lambda:None,cuda=SimpleNamespace(empty_cache=lambda:None,memory_allocated=lambda:123,memory_reserved=lambda:456))\n')
    (fake/'paddleocr.py').write_text('def PaddleOCRVL(*args,**kwargs):return object()\n')
    env={'OCR_WORKDIR':str(work),'OCR_MODEL_ROOT':str(model),'OCR_MAX_PIXELS':'786432','OCR_MAX_TOKENS':'4096',
         'OCR_CHECKPOINT_ROOT':str(cp),'OCR_ORCHESTRATION_DIR':str(Path(guarded_batch.__file__).parent),
         'OCR_RECOVERY_EXECUTION_IDENTITY':json.dumps({'model_archive_sha256':'fixture','package_versions':{'fixture':'1'}}),
         'TEST_CALL_DIR':str(calls),'OCR_TABLE_WORKERS':str(workers),'TEST_INJECT_HANG':'1' if hang else '0',
         'PYTHONPATH':str(fake)+os.pathsep+os.environ.get('PYTHONPATH','')}
    expectations=expected_regions(work,env);store=CheckpointStore(cp)
    for j,(key,expected) in enumerate(expectations.items()):
        if j>=seeded:break
        region=tmp_path/'seed'/key[1];base=region/'baseline';base.mkdir(parents=True)
        raw=base/'raw_table.html';raw.write_text('<table><tr><td>12.5</td></tr></table>')
        atomic_json(base/'call.json',{'input_sha256':expected['input_sha256'],'code_fingerprint':fp,'output_sha256':sha(raw),'predict_seconds':1})
        store.publish(region,expected)
    for k,v in env.items():monkeypatch.setenv(k,v)
    monkeypatch.setattr(guarded_batch,'Policy',lambda:Policy(.35,.1,4,3,1))
    monkeypatch.setattr(guarded_batch,'GPUSampler',lambda:lambda:0)
    assert guarded_batch.main()==0
    s=read(out/'summary.json')
    assert s['status']=='complete' and s['processed_regions']==workers
    assert s['predict_seconds']==workers
    assert s['recovery_guard']['failed_inflight_compute_unmeasured']==hang
    assert [w['retries'] for w in s['recovery_guard']['workers']]==([1]+[0]*(workers-1) if hang else [0]*workers)
    assert [p.read_text() for p in sorted(calls.iterdir())]==['1']*(workers-seeded)
    assert len(list(cp.glob('*.zip')))==workers
    if hang:assert any(read(p).get('event')=='attempt_preserved' for p in (out/'orchestration_recovery_guard/worker_0').glob('*.json'))
    with zipfile.ZipFile(work/'results.zip') as z:
        assert z.testzip() is None
        sums=json.loads(z.read('OUTPUT_SHA256SUMS.json'))
        assert 'execution_orchestration/baseline/parallel_batch.py' in sums
        assert any('worker_0_attempt_' in n and n.endswith('.zip') for n in sums)==hang
        for name,h in sums.items():assert hashlib.sha256(z.read(name)).hexdigest()==h
