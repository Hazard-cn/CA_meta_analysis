import sys,json,hashlib
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from metered_codex import usage_total
from cost_aware_io import grid_from_words,compile_records,grouped_messages
from review_queue_router import route_report

def test_usage_no_double_count():
    u=usage_total([{'input_tokens':1000,'cached_input_tokens':800,'output_tokens':100,'reasoning_output_tokens':60}])
    assert u['total_throughput_tokens']==1100
    assert u['noncached_input_plus_output_tokens']==300
    assert usage_total([])['total_throughput_tokens'] is None
    assert usage_total([{'input_tokens':10,'output_tokens':4}])['cached_input_tokens'] is None

def test_bad_usage_rejected():
    with pytest.raises(ValueError):usage_total([{'input_tokens':2,'cached_input_tokens':3,'output_tokens':1}])
    with pytest.raises(ValueError):usage_total([{'input_tokens':2,'cached_input_tokens':1,'output_tokens':1,'reasoning_output_tokens':2}])

def test_grid_empty_cells_and_all_words():
    p={'page':4,'source_pdf_sha256':'a'*64,'words':[{'id':'a','bbox':[1,10,5,12],'raw':'0'}, {'id':'b','bbox':[21,10,25,12],'raw':'4.5a'},{'id':'c','bbox':[1,20,5,22],'raw':'ns'}]}
    g=grid_from_words(p,[0,0,40,30],[0,10,20,30,40])
    assert len(g['rows'])==2 and g['selected_word_count']==3
    assert g['rows'][0]['cells'][1]['raw']==''
    assert g['rows'][0]['cells'][2]['raw']=='4.5a'
    assert sum(len(c['word_ids']) for r in g['rows'] for c in r['cells'])==3

def test_compile_semantics_and_unknowns(tmp_path):
    p={'page':4,'source_pdf_sha256':'a'*64,'words':[{'id':'a','bbox':[1,10,5,12],'raw':'0'},{'id':'b','bbox':[21,10,25,12],'raw':'ns'}]}
    g=grid_from_words(p,[0,0,30,20],[0,10,20,30]);f=tmp_path/'g.json';f.write_text(json.dumps(g))
    m={'source_pdf_sha256':'a'*64,'matrices':[{'id':'t1','source_table':'Table 1','grid_file':'g.json','grid_sha256':hashlib.sha256(f.read_bytes()).hexdigest(),'defaults':{'outcome_name':'yield','unit_reported':'kg/ha','treatment_scope':'marginal','treatment_label':'CT'},'rows':[{'index':0}],'columns':[{'index':0},{'index':1},{'index':2}]}]}
    r=compile_records(m,tmp_path)
    assert [x['value_state'] for x in r]==['printed_numeric','blank_source_cell','needs_interpretation']
    assert r[0]['value_numeric']=='0' and r[1]['value_numeric']==''
    assert r[0]['treatment_scope']=='marginal' and r[0]['source_word_ids']==['a']
    m['matrices'][0]['defaults'].pop('unit_reported')
    with pytest.raises(ValueError):compile_records(m,tmp_path)

def test_validation_group_count_preserved():
    g=grouped_messages(['A0339_AO001 mean missing','A0339_AO002 mean missing','other error'])
    assert sum(x['count'] for x in g)==3 and len(g)==2

def test_routing_never_hides_errors_or_clears_holds():
    r={'errors':['bad source_pending field'],'blockers':['A0339_O001: outcome candidate requires ontology review; reported definition remains preserved','A0339_O002: mean missing'],'extraction_complete':False}
    o=route_report(r)
    assert o['counts']['actionable_errors']==1
    assert o['counts']['ontology_review_hold']==1
    assert o['counts']['actionable_extraction']==1
    assert o['full_blockers_unchanged']==2 and not o['extraction_complete']
    assert not o['source_accuracy_verified'] and not o['analysis_ready']

def test_context_patch_rejects_stale_or_value_mutation(tmp_path):
    import csv,copy
    from apply_context_bindings import checked_changes,digest
    f=tmp_path/'arm_observations.csv'
    row={'arm_observation_id':'O1','mean_value':'12','soil_depth_top_cm':'','soil_depth_bottom_cm':'','depth_basis':'not_applicable'}
    with f.open('w',newline='',encoding='utf-8') as h:
        w=csv.DictWriter(h,fieldnames=list(row));w.writeheader();w.writerow(row)
    img=tmp_path/'page.png';img.write_bytes(b'source fixture')
    before=f.read_bytes()
    p={'input_csv_sha256':digest(f),'source_version':'blind-v1','reviewer':'source-review-context',
       'bindings':[{'evidence_image':'page.png','image_sha256':digest(img),'source_quote':'roots 0-15 cm',
         'source_locator':'Methods','source_pdf_page':3,'records':[{'record_id':'O1',
           'old':{k:row[k] for k in ('soil_depth_top_cm','soil_depth_bottom_cm','depth_basis')},
           'new':{'soil_depth_top_cm':'0','soil_depth_bottom_cm':'15','depth_basis':'fixed_depth'}}]}]}
    rows,changes=checked_changes(tmp_path,p)
    assert rows[0]['mean_value']=='12' and len(changes)==3 and f.read_bytes()==before
    bad=copy.deepcopy(p);bad['bindings'][0]['records'][0]['old']['mean_value']='12';bad['bindings'][0]['records'][0]['new']['mean_value']='13'
    with pytest.raises(ValueError):checked_changes(tmp_path,bad)
    bad=copy.deepcopy(p);bad['bindings'][0]['records'][0]['old']['depth_basis']='unknown'
    with pytest.raises(ValueError):checked_changes(tmp_path,bad)
    bad=copy.deepcopy(p);bad['bindings'][0]['records'][0]['new']['soil_depth_bottom_cm']='-1'
    with pytest.raises(ValueError):checked_changes(tmp_path,bad)
    assert f.read_bytes()==before

def test_delivery_uses_final_validation_and_all_attempt_costs(tmp_path,monkeypatch):
    import run_cost_optimized as runner
    import continue_cost_optimized as continuation
    folder=tmp_path/'A0001';folder.mkdir()
    prep={'execution_route':'cost_optimized_v283','papers':[{'folder':'A0001','paper_id':'A0001','source_index_hashes':{}}]}
    (tmp_path/'batch_preparation.json').write_text(json.dumps(prep))
    monkeypatch.setattr(runner,'verify_prepared',lambda *a,**kw:None)
    def meter(attempt,inp,out):
        p=folder/'telemetry'/attempt;p.mkdir(parents=True)
        d={'duration_seconds':1,'usage_complete':True,'raw_usage_events':[{'input_tokens':inp,'cached_input_tokens':0,'output_tokens':out,'reasoning_output_tokens':0}]}
        (p/'usage_summary.json').write_text(json.dumps(d));return d
    monkeypatch.setattr(runner,'run',lambda *a:meter('attempt_01',100,20))
    monkeypatch.setattr(continuation,'continue_batch',lambda *a:meter('attempt_02',50,10))
    def validation(folder,out):
        complete=(folder/'telemetry/attempt_02/usage_summary.json').exists()
        return {'issue_counts':{'errors':0,'blockers':0 if complete else 1},'structure_valid':True,'extraction_complete':complete}
    monkeypatch.setattr(runner,'compact_validate',validation)
    result=runner.execute(tmp_path)
    assert result[0]['extraction_complete'] and result[0]['usage']['total_throughput_tokens']==180
    assert result[0]['attempt_count']==2
    assert not json.loads((folder/'execution_result.json').read_text())['extraction_complete']
