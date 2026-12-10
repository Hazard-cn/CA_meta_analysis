import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from v32_common import known_sum, fingerprint, save
from v32_provider import cost, request
from v32_pipeline import bind_plan, REQUIRED

def test_accounting_unknown_is_not_zero():
    assert known_sum([1.2, None]) is None
    assert cost({'completion_tokens': 1000}) is None
    u = {'prompt_cache_hit_tokens': 1000000, 'prompt_cache_miss_tokens': 1000000,
         'completion_tokens': 1000000, 'completion_tokens_details': {'reasoning_tokens': 700000}}
    assert cost(u) == pytest.approx(5.02)
    assert cost(u, 2) == pytest.approx(10.04)

def test_effort_is_real_max_and_does_not_accept_alias(tmp_path):
    with pytest.raises(ValueError, match='genuine high/max'):
        request([], 'xhigh', tmp_path / 'call')
    assert not (tmp_path / 'call').exists()

def test_cache_exactness_preserves_scientific_typography():
    assert fingerprint({'unit': 'm²'}) != fingerprint({'unit': 'm2'})
    assert fingerprint({'effort': 'max'}) != fingerprint({'effort': 'high'})
    assert fingerprint({'a': 1, 'b': 2}) == fingerprint({'b': 2, 'a': 1})

def test_deterministic_binding_does_not_guess_missing_semantics(tmp_path):
    save(tmp_path / 'semantic_input/source_lines.json', {'pages': 2})
    save(tmp_path / 'semantic_input/external_tables/import_report.json', {'package_sha256': 'source-sha'})
    save(tmp_path / 'task_paths.json', {'paper_id': 'A9001'})
    raw = {key: [] for key in REQUIRED}
    raw['table_groups'] = [{'rows': [{'line': 'xt_p01_table_01_t000_r0001'}]}]
    raw['experiments'] = [{'independent_n': ''}]
    raw['figure_pending'] = [{'page': 2, 'locator': 'Fig 1'}]
    out = bind_plan(raw, tmp_path)
    assert out['experiments'][0]['independent_n'] == ''
    assert out['figure_pending'] == raw['figure_pending']
    assert out['figure_pages'] == []
    assert out['viewed_pages'] == [1, 2]
    assert out['external_table_package_sha256'] == 'source-sha'
    raw['table_groups'][0]['rows'][0]['line'] = 'p001r001'
    with pytest.raises(ValueError, match='frozen xt_'):
        bind_plan(raw, tmp_path)
    del raw['uncertainty_policy']
    with pytest.raises(ValueError, match='Missing required'):
        bind_plan(raw, tmp_path)

def test_immutable_artifact_prevents_overwrite(tmp_path):
    p = tmp_path / 'first.json'
    save(p, {'old': 1})
    with pytest.raises(FileExistsError):
        save(p, {'new': 1})
    assert json.loads(p.read_text()) == {'old': 1}

@pytest.mark.parametrize('finish,expected_ok', [('stop', True), ('length', False)])
def test_stream_accounting_and_secret_not_persisted(tmp_path, monkeypatch, finish, expected_ok):
    import urllib.request
    secret = 'test-secret-never-persist'
    monkeypatch.setenv('DEEPSEEK_API_KEY', secret)
    usage = {'prompt_tokens': 20, 'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 10,
             'completion_tokens': 50, 'completion_tokens_details': {'reasoning_tokens': 40}}
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def __iter__(self):
            yield ('data: '+json.dumps({'id':'fake-id','model':'deepseek-flash','choices':[{'delta':{'content':'{"ok":true}', 'reasoning_content':'private reasoning'}}]})).encode()
            yield ('data: '+json.dumps({'choices':[{'delta':{},'finish_reason':finish}],'usage':usage})).encode()
            yield b'data: [DONE]'
    monkeypatch.setattr(urllib.request, 'urlopen', lambda *a, **k: Response())
    result, recorded = request([{'role':'user','content':'Return JSON'}], 'max', tmp_path/'call')
    assert (result is not None) is expected_ok
    assert recorded['usage']['completion_tokens'] == 50
    assert recorded['estimated_cost_cny'] > 0
    artifacts = '\n'.join(p.read_text(encoding='utf-8') for p in (tmp_path/'call').iterdir())
    assert secret not in artifacts
    assert 'private reasoning' not in artifacts

def test_exact_quote_fallback_preserves_page_hash_and_numbers(tmp_path):
    import fitz
    from v32_source_evidence import exact_quote_in_v32_pdf, literal_text
    from v32_common import digest
    pdf=tmp_path/'source.pdf'
    doc=fitz.open();page=doc.new_page()
    page.insert_text((30,40), 'with\n3 replicates')
    page.insert_text((300,40), 'unrelated words in the right column')
    doc.save(pdf);doc.close()
    save(tmp_path/'semantic_input/source_lines.json',{'pdf':str(pdf),'pdf_sha256':digest(pdf)})
    assert not exact_quote_in_v32_pdf(tmp_path,1,'with 3 replicates')
    save(tmp_path/'v32_source_reading_policy.json',{'mode':'native_pdf_reading_order_exact_quote_v1','pdf_sha256':digest(pdf)})
    assert exact_quote_in_v32_pdf(tmp_path,1,'with 3 replicates')
    assert not exact_quote_in_v32_pdf(tmp_path,1,'with 4 replicates')
    assert not exact_quote_in_v32_pdf(tmp_path,2,'with 3 replicates')
    assert literal_text('m²') != literal_text('m2')
    pdf.write_bytes(pdf.read_bytes()+b'\nchanged')
    with pytest.raises(ValueError,match='PDF changed'):
        exact_quote_in_v32_pdf(tmp_path,1,'with 3 replicates')

@pytest.mark.parametrize('marker',['*','**','***','$ *** $c','Pt = 0.46, LSD = 1.72; Ptxd < 0.001, LSD = 3.00; Soil total N'])
def test_external_stars_stay_statistics_without_inferred_numbers(tmp_path,marker):
    from test_shared_v286 import extended
    from test_v31_external_tables import package_for, attach_plan
    from shared_materialize import expand_statistics
    paper,plan_path,plan,_=extended(tmp_path)
    package=package_for(paper, [['0'],['12.5'],['8'],[marker],['LSD']])
    attach_plan(paper,plan,package)
    plan['glyph_overrides']=[]
    group=plan['statistics_groups'][0]
    group['rows']=[{'line':'xt_region_t000_r0003','outcome':'yield','comparison':'tillage'}]
    group['columns']=[{'index':0,'outcome':'','comparison':''}]
    group['evidence']={'page':1,'locator':'Accepted statistic header','quote':'LSD','exact_quote':True,
        'external_source':{'package_sha256':plan['external_table_package_sha256'],'line':'xt_region_t000_r0004','index':0}}
    rows=expand_statistics(paper,plan)
    assert rows[0]['raw']==marker
    assert rows[0]['outcome']=='yield'
    assert rows[0]['comparison']=='tillage'
    assert 'mean_value' not in rows[0] and 'p_value' not in rows[0]
    plan['statistics_expected_counts']['Table without target statistics']=0
    assert expand_statistics(paper,plan)==rows

def test_json_punctuation_recovery_does_not_rewrite_data():
    from v32_json_recovery import recover
    obj,edits=recover('{"paper":{},"experiments":[{"n":"3"] ,"outcomes":{},"table_groups":[]}')
    assert obj['experiments']==[{'n':'3'}]
    assert edits and all(e['new'] in ',:{}[]' or e['new']=='' for e in edits)
    assert recover('{"paper":{},"paper":{},"experiments":[],"outcomes":{},"table_groups":[]}')[0] is None
    assert recover('{"paper":{},"experiments":[{"n":"3}')[0] is None
    obj,edits=recover('{"paper":{"quote":"first\nsecond"},"experiments":[],"outcomes":{},"table_groups":[]}')
    assert obj['paper']['quote']=='first\nsecond'
    assert edits[0]['decoded_characters_changed'] is False

def test_body_line_bindings_are_exact_and_page_bound(tmp_path):
    from v32_body_sources import expand,validate,index_body
    p=tmp_path/'semantic_input/body_without_accepted_tables.txt'
    p.parent.mkdir(parents=True)
    p.write_text('=== PDF PAGE 1 ===\nThere were three blocks.\nMean yield was 5.0 t ha-1.\n=== PDF PAGE 2 ===\nSD was not reported.\n',encoding='utf-8')
    save(tmp_path/'semantic_input/external_tables/import_report.json',{'package_sha256':'fake'})
    raw={'evidence':{'locator':'Methods','body_line_refs':['b_p001_l0000','b_p001_l0001']}}
    evidence=expand(tmp_path,raw)['evidence']
    assert evidence['page']==1
    assert evidence['quote']=='There were three blocks.\nMean yield was 5.0 t ha-1.'
    assert validate(tmp_path,evidence)
    evidence['quote']='There were four blocks.'
    with pytest.raises(ValueError,match='differs'):validate(tmp_path,evidence)
    multi=expand(tmp_path,{'locator':'Linked passages','body_line_refs':['b_p001_l0000','b_p002_l0000']})
    assert multi['body_source']['pages']==[1,2]
    assert '[PDF page 1]' in multi['quote'] and '[PDF page 2]' in multi['quote']
    assert validate(tmp_path,multi)

def test_syntax_repair_protects_every_data_token():
    from v32_syntax_repair import apply_edits
    raw='{"paper":{"title":"Study"},"experiments":[{"n":"3"] ,"outcomes":{},"table_groups":[]}'
    obj,_=apply_edits(raw,[{'old':'"n":"3"]','new':'"n":"3"}]'}])
    assert obj['experiments']==[{'n':'3'}]
    with pytest.raises(ValueError,match='protected'):
        apply_edits(raw,[{'old':'"n":"3"]','new':'"n":"4"}]'}])
    with pytest.raises(ValueError,match='exactly one'):
        apply_edits(raw,[{'old':'"','new':'[]'}])

def test_evidence_union_preserves_all_fragments_and_rejects_tampering():
    from v32_body_sources import evidence_union,validate_union
    fragments=[{'page':1,'locator':'Methods','quote':'Three blocks.','fields':['n']},
               {'page':2,'locator':'Table note','quote':'SE shown.','fields':['uncertainty_type']}]
    combined=evidence_union(fragments)
    assert combined['evidence_set']==fragments
    assert validate_union(combined)
    combined['quote']='Four blocks.'
    with pytest.raises(ValueError,match='differs'):validate_union(combined)

def test_normalizer_never_applies_external_glyph_edits_or_guesses_aliases(tmp_path):
    from test_shared_v286 import extended
    from test_v31_external_tables import package_for,attach_plan
    from v32_normalize import source_pages
    paper,_,plan,_=extended(tmp_path)
    attach_plan(paper,plan,package_for(paper,[['0'],['12.5'],['8'],['ns'],['LSD']]))
    plan['statistics_groups']=[]
    plan['glyph_overrides']=[{'line':'xt_region_t000_r0001','index':0,'old':'12.5','new':'99'}]
    plan['outcomes']['rootN']['fields']['invented_alias']='ambiguous value'
    plan['outcomes']['rootN']['fields']['n']='7'
    normalized,changes=source_pages(paper,plan)
    assert normalized['glyph_overrides']==[]
    assert normalized['v32_rejected_source_overrides'][0]['original_source_raw']=='12.5'
    assert normalized['v32_unmapped_fields'][0]['old_value']=='ambiguous value'
    assert 'invented_alias' not in normalized['outcomes']['rootN']['fields']
    assert normalized['outcomes']['rootN']['fields']['n']=='7'
    assert plan['glyph_overrides'][0]['new']=='99'

@pytest.mark.parametrize('unit,accepted',[('%',True),('kg/ha',False)])
def test_text_percent_preserves_literal_and_requires_matching_unit(tmp_path,unit,accepted):
    from test_semantic_v284 import fixture
    from compile_semantics import materialize
    import csv
    paper,path,plan=fixture(tmp_path)
    (paper/'source/text').mkdir()
    (paper/'source/text/page_0001.txt').write_text('The increase was 84%.',encoding='utf8')
    plan['outcomes']['relative']={'fields':{'outcome_name_reported':'increase','outcome_metric':'ratio','unit_reported':unit}}
    plan['text_results']=[{'page':1,'locator':'Results','quote':'The increase was 84%.','exact_quote':True,
        'result_type':'relative_contrast','value':'84%','experiment':'e','selector':{'T':'NT','N':'zero'},
        'outcome':'relative','definition':'reported relative increase','denominator':'CT'}]
    path.write_text(json.dumps(plan),encoding='utf8')
    if not accepted:
        with pytest.raises(ValueError,match='Unsupported printed text'):materialize(paper,path,paper/'build')
    else:
        materialize(paper,path,paper/'build')
        rows=list(csv.DictReader((paper/'build/arm_observations.csv').open(encoding='utf8')))
        assert rows[-1]['value_raw']=='84%' and rows[-1]['mean_value']=='84' and rows[-1]['unit_reported']=='%'

def test_external_only_refs_are_expanded_without_body_refs(tmp_path):
    from test_shared_v286 import extended
    from test_v31_external_tables import package_for,attach_plan
    paper,_,plan,_=extended(tmp_path)
    attach_plan(paper,plan,package_for(paper,[['0'],['12.5'],['8'],['ns'],['LSD']]))
    plan['statistics_groups']=[];plan['glyph_overrides']=[]
    plan.update(comparisons=[],source_limitations=[],figure_pending=[])
    (paper/'semantic_input/body_without_accepted_tables.txt').write_text('=== PDF PAGE 1 ===\nBody.',encoding='utf8')
    plan['table_groups'][0]['evidence']=[{'locator':'header','external_source':{'line':'xt_region_t000_r0004','index':0}}]
    out=bind_plan(plan,paper)
    assert out['table_groups'][0]['evidence'][0]['page']==1
    assert out['table_groups'][0]['evidence'][0]['quote']=='LSD'

def test_preflight_cache_distinguishes_source_hash_bindings(tmp_path):
    import copy
    from v32_body_sources import expand
    from v32_preflight import inspect_plan
    save(tmp_path/'semantic_input/external_tables/import_report.json',{'package_sha256':'fake'})
    (tmp_path/'semantic_input/body_without_accepted_tables.txt').write_text('=== PDF PAGE 1 ===\nThree blocks.',encoding='utf8')
    (tmp_path/'source/pages').mkdir(parents=True)
    (tmp_path/'source/pages/page_0001.png').write_bytes(b'fixture')
    first=expand(tmp_path,{'locator':'Methods','body_line_refs':['b_p001_l0000']})
    stale=copy.deepcopy(first);stale['body_source']['sha256']='wrong'
    report=inspect_plan(tmp_path,{'evidence':[first,stale]})
    assert report['unique_evidence_checks']==2
    assert any(x['kind']=='source_evidence' and x['path']=='/evidence/1' for x in report['problems'])
