from pathlib import Path
import sys,json,copy,csv,hashlib
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from compile_semantics import materialize,digest

def fixture(tmp):
    p=tmp/'A9999';p.mkdir();(p/'semantic_input').mkdir();(p/'source/pages').mkdir(parents=True)
    pdf=p/'source.pdf';pdf.write_bytes(b'synthetic test PDF fingerprint, not real source evidence')
    (p/'source/pages/page_0001.png').write_bytes(b'synthetic fixture image')
    (p/'task_paths.json').write_text(json.dumps({'paper_id':'A9999'}))
    rows={f'p001r00{i}':{'page':1,'text':'synthetic row','cells':[{'raw':v,'bbox':[1,1,2,2],'word_id':str(i)}]} for i,v in enumerate(['0','12.5','8'])}
    packet=p/'semantic_input/source_lines.json';packet.write_text(json.dumps({'pdf':str(pdf),'pdf_sha256':digest(pdf),'pages':1,'rows':rows}))
    e={'page':1,'locator':'synthetic methods','quote':'synthetic source test only','fields':['soil_depth_top_cm','soil_depth_bottom_cm']}
    plan={'paper_id':'A9999','packet_sha256':digest(packet),'viewed_pages':[1],'figure_pages':[],'uncertainty_policy':'not_reported_source_declared','paper':{'fields':{'title':'Synthetic test'}},
      'experiments':[{'key':'e','fields':{},'independent_n':'4','n_evidence':e,'factors':[{'name':'T','levels':[{'code':'CT'},{'code':'NT'}]},{'name':'N','levels':[{'code':'zero'},{'code':'high'}]}]}],
      'samples':{'root':{'fields':{'soil_depth_top_cm':'0','soil_depth_bottom_cm':'15'},'evidence':[e]}},
      'outcomes':{'rootN':{'sample':'root','fields':{'outcome_name_reported':'root N','outcome_metric':'amount','unit_reported':'kg N/ha'}}},
      'contexts':{},'table_groups':[{'experiment':'e','table':'Table 1','outcome':'rootN','rows':[{'line':'p001r000','selector':{'T':'CT','N':'zero'}},{'line':'p001r001','selector':{'T':'NT','N':'zero'}},{'line':'p001r002','selector':{'T':'NT'}}],'columns':[{'index':0}]}],
      'table_expected_counts':{'Table 1':3},'text_results':[],'comparisons':[]}
    f=p/'plan.json';f.write_text(json.dumps(plan));return p,f,plan
def test_shared_context_and_independent_n(tmp_path):
    p,f,plan=fixture(tmp_path);out=p/'build';d=materialize(p,f,out)
    rows=list(csv.DictReader((out/'arm_observations.csv').open()))
    assert [r['mean_value'] for r in rows]==['0','12.5','8']
    assert [r['n'] for r in rows]==['4','4','']
    assert all(r['soil_depth_top_cm']=='0' and r['soil_depth_bottom_cm']=='15' for r in rows)
    assert all(r['unit_reported']=='kg N/ha' and not r['uncertainty_value'] for r in rows)
    assert d['table_source_cells']==3 and not d['analysis_ready']
    with pytest.raises(FileExistsError):materialize(p,f,out)
@pytest.mark.parametrize('damage',['stale','duplicate','count','fake_n','ns','figure','unknown_uncertainty'])
def test_refuse_bad_mapping_without_output(tmp_path,damage):
    p,f,plan=fixture(tmp_path)
    if damage=='stale':plan['packet_sha256']='bad'
    if damage=='duplicate':plan['table_groups'][0]['columns'].append({'index':0})
    if damage=='count':plan['table_expected_counts']['Table 1']=4
    if damage=='fake_n':plan['outcomes']['rootN']['fields']['n']='99'
    if damage=='figure':plan['figure_pages']=[1]
    if damage=='unknown_uncertainty':plan.pop('uncertainty_policy')
    if damage=='ns':
        src=p/'semantic_input/source_lines.json';d=json.loads(src.read_text());d['rows']['p001r000']['cells'][0]['raw']='ns';src.write_text(json.dumps(d));plan['packet_sha256']=digest(src)
    f.write_text(json.dumps(plan));out=p/'build'
    with pytest.raises(ValueError):materialize(p,f,out)
    assert not out.exists()

def test_candidate_pairs_do_not_certify_eligibility_or_pair_n_alone():
    from compile_semantics import candidate_comparisons
    exp={'e':{'id':'E','factors':[{'name':'T','levels':[{'code':'C','fields':{'tillage_category':'CT'}},{'code':'N','fields':{'tillage_category':'NT'}}]},
            {'name':'fert','levels':[{'code':'0'},{'code':'80'}]}]}}
    factors={'a':{'T':'C','fert':'0'},'b':{'T':'N','fert':'0'},'c':{'T':'C','fert':'80'},'d':{'T':'N','fert':'80'}}
    rows=candidate_comparisons('A9999',exp,{'e':list(factors)},factors)
    assert {(r['treatment_arm_id'],r['control_arm_id']) for r in rows}=={('b','a'),('d','c')}
    assert all(r['comparator_eligible']=='unclear' and r['cointerventions_balanced']=='unclear' for r in rows)

def test_finalize_refuses_populated_tables(tmp_path):
    from finalize_semantic_output import finalize
    p=tmp_path/'A9999';p.mkdir()
    (p/'change_log_manifest.json').write_text(json.dumps({'mode':'initial_extraction'}))
    f=p/'papers.csv';f.write_text('paper_id\nA9999\n');before=f.read_bytes()
    with pytest.raises(ValueError,match='overwrite populated'):finalize(p)
    assert f.read_bytes()==before and not (p/'final_materialization').exists()
