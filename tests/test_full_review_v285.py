"""Review copies must protect evidence and must not imply source approval."""
import importlib,sys,json
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
review=importlib.import_module('run_full_review')

def fixture(tmp_path,monkeypatch):
 source=tmp_path/'original';source.mkdir()
 (source/'paper_review.json').write_text(json.dumps({'release_version':'2.8.4'}))
 (source/'source').mkdir();(source/'source/page.txt').write_text('immutable evidence')
 monkeypatch.setattr(review,'compact_validate',lambda *a,**k:{'row_counts':{},'issue_counts':{},'extraction_complete':False})
 return source

def test_refuses_overwrite_and_nested_output(tmp_path,monkeypatch):
 source=fixture(tmp_path,monkeypatch)
 with pytest.raises(ValueError):review.prepare(source,source/'inside')
 target=tmp_path/'existing';target.mkdir()
 with pytest.raises(FileExistsError):review.prepare(source,target)
 assert (source/'source/page.txt').read_text()=='immutable evidence'

def test_frozen_review_evidence_checked_before_model(tmp_path,monkeypatch):
 source=fixture(tmp_path,monkeypatch);out=review.prepare(source,tmp_path/'copy')
 (out/'paper/source/page.txt').write_text('changed')
 monkeypatch.setattr(review,'run',lambda *a,**k:pytest.fail('Do not run with altered source'))
 with pytest.raises(ValueError,match='Frozen review source'):review.execute(out)

def test_standard_tier_and_no_false_completion(tmp_path,monkeypatch):
 source=fixture(tmp_path,monkeypatch);out=review.prepare(source,tmp_path/'copy');seen={}
 def fake(*a,**k):seen.update(k);return {'process_exit_code':0}
 monkeypatch.setattr(review,'run',fake)
 assert review.execute(out)==0
 assert seen['tier']=='default'
 result=json.loads((out/'review_execution.json').read_text())
 assert not result['validation']['extraction_complete']
 assert result['completion_requires_source_audit']
 assert result['source_accuracy_verified'] is False and result['analysis_ready'] is False
 assert (source/'source/page.txt').read_text()=='immutable evidence'
