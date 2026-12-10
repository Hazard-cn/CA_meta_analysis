import copy,json,csv,sys
from pathlib import Path
from decimal import Decimal
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from v32_ocr_numbers import parse,validate_format

FMT={'syntax':'accepted_ocr_math_v1','annotation_evidence':{'quote':'Different letters indicate differences.'},
     'parenthetical_uncertainty':'SE','uncertainty_evidence':{'quote':'Mean (standard error).'},'footnote_markers':['b']}

@pytest.mark.parametrize('raw,mean,error,letter,foot',[
 ('1074.5e','1074.5',None,'e',''),('46.0de','46.0',None,'de',''),
 ('8730bc $ ^{b} $','8730',None,'bc','b'),('7.22 (0.36)c','7.22','0.36','c',''),
 ('8730bc $ b $','8730',None,'bc','b'),
 ('1.547 ( $ ± $ 0.0477) a','1.547','0.0477','a',''),
 ('3.34 $ \\times $10 $ ^{-2} $ ( $ \\pm $ 5.525 $ \\times $10 $ ^{-3} $) a','0.0334','0.005525','a',''),
 ('0 (0)','0','0','',''),('12.5','12.5',None,'','')])
def test_ocr_lexemes_are_exact(raw,mean,error,letter,foot):
    r=parse(raw,'unit',FMT)
    assert r['mean']==Decimal(mean)
    assert r['uncertainty']==(Decimal(error) if error is not None else None)
    assert r['mean_annotation']==letter and r['source_footnote']==foot

@pytest.mark.parametrize('raw',['10-12','<5','1,23','1.5 (2) (3)','1.5 (-0.2)','206²','5 $','1.2 ×10^{1001}','nan','1.2 and 1.3'])
def test_ocr_ambiguity_is_not_repaired(raw):
    with pytest.raises(ValueError):parse(raw,'unit',FMT)

def test_error_type_and_annotation_need_sources():
    with pytest.raises(ValueError,match='role'):parse('5 (0.2)','unit',{'syntax':'accepted_ocr_math_v1'})
    with pytest.raises(ValueError,match='legend'):parse('5e','unit',{'syntax':'accepted_ocr_math_v1'})
    with pytest.raises(ValueError,match='not supported'):
        validate_format({**FMT,'footnote_markers':[],'uncertainty_evidence':{'quote':'No values are given.'}},lambda e:None)
    from numeric_contract import parse_printed_number
    assert parse_printed_number('7.22 (0.36)c')['status']=='unresolved'
    assert parse_printed_number('1074.5e')['status']=='unresolved'

def test_source_receipt_protects_raw_number_uncertainty_and_hash(tmp_path):
    from test_shared_v286 import extended
    from test_v31_external_tables import package_for,attach_plan
    from v32_common import save
    from compile_semantics import materialize
    from v32_numeric_validation import validate
    paper,path,plan,_=extended(tmp_path)
    raw='7.22 (0.36)c';attach_plan(paper,plan,package_for(paper,[[raw],['12.5'],['8'],['ns'],['LSD']]))
    plan['statistics_groups']=[];plan['glyph_overrides']=[]
    proof={'page':1,'locator':'Table note','quote':'Means (standard error) followed by letters.','exact_quote':True}
    (paper/'source/text/page_0001.txt').write_text(proof['quote'],encoding='utf8')
    plan['table_groups'][0]['rows']=plan['table_groups'][0]['rows'][:1]
    plan['table_expected_counts']={'Table 1':1};plan['uncertainty_policy']='source_linked_sd_se'
    fmt={'syntax':'accepted_ocr_math_v1','annotation_evidence':proof,'parenthetical_uncertainty':'SE','uncertainty_evidence':proof}
    plan['table_groups'][0]['number_format']=fmt
    plan['table_groups'][0]['uncertainty']={'mode':'same_cell','type':'SE','unit':'kg N/ha','evidence':proof}
    path.write_text(json.dumps(plan),encoding='utf8');materialize(paper,path,paper/'build')
    import shutil
    shutil.copy2(paper/'build/v32_numeric_formats.json',paper/'v32_numeric_formats.json')
    core=next(csv.DictReader((paper/'build/arm_observations.csv').open(encoding='utf8')))
    evidence=next(csv.DictReader((paper/'build/observation_evidence.csv').open(encoding='utf8')))
    assert core['value_raw']==raw and core['uncertainty_value']=='0.36'
    assert validate(paper,core,evidence)=={'errors':[],'blockers':[]}
    wrong=copy.deepcopy(core);wrong['mean_value']='72.2'
    assert validate(paper,wrong,evidence)['errors']
    wrong=copy.deepcopy(core);wrong['value_raw']='7.22 (0.26)c'
    assert validate(paper,wrong,evidence)['errors']
    wrong=copy.deepcopy(core);wrong['uncertainty_type']='SD'
    assert validate(paper,wrong,evidence)['errors']
    receipt=json.loads((paper/'v32_numeric_formats.json').read_text('utf8'));receipt[0]['packet_sha256']='stale'
    (paper/'v32_numeric_formats.json').write_text(json.dumps(receipt),encoding='utf8')
    assert validate(paper,core,evidence)['errors']

def test_mechanical_intervals_stay_explicit_without_imputed_means():
    from v32_high_repair import mechanical
    plan={'experiments':[{'fields':{},'factors':[],'arm_defaults':{'residue_amount_mg_ha':'10-12'}}],
          'outcomes':{'yield':{'fields':{'measurement_year':'2005–2015'}}}}
    p,changes=mechanical(plan)
    assert p['outcomes']['yield']['fields']['measurement_year']==''
    assert p['experiments'][0]['arm_defaults']['residue_amount_mg_ha']==''
    assert p['v32_field_intervals'][0]['old_value'] in ('10-12','2005–2015')
    assert plan['outcomes']['yield']['fields']['measurement_year']=='2005–2015'

def test_interval_history_and_exact_density_conversion():
    from v32_high_repair import mechanical
    p={'experiments':[{'fields':{},'factors':[],'arm_defaults':{'planting_density':'3.6 × 10^6'}}],
       'v32_field_intervals':[{'old_value':'2016/17','new_value':''}]}
    changed,_=mechanical(p)
    assert Decimal(changed['experiments'][0]['arm_defaults']['planting_density'])==Decimal('3600000')
    assert changed['v32_field_intervals'][0]==p['v32_field_intervals'][0]
    again,_=mechanical(changed)
    assert again==changed

def test_optional_missing_depth_rules_do_not_fill_values():
    from shared_local_sync import missing_metadata
    rows=[{'arm_observation_id':'a','soil_depth_top_cm':'','table_figure_id':'Table 1','data_location_type':'table'}]
    facts=[{'observation_id':'a','outcome':'bd'}]
    rules=[{'field':'soil_depth_top_cm','match':{'outcome_keys':['bd']},'reason_code':'not_reported',
            'explanation':'Historical BD depth not stated.','evidence':{'quote':'BD adopted from earlier study.','locator':'Methods'}}]
    with pytest.raises(ValueError,match='timing'):missing_metadata(rows,facts,rules,lambda e:1,{'not_reported'})
    ev,links=missing_metadata(rows,facts,rules,lambda e:1,{'not_reported'},['soil_depth_top_cm'])
    assert rows[0]['soil_depth_top_cm']=='' and links[0]['value_remains_blank'] and ev[0]['normalized_value']==''

def test_record_semantics_are_scoped_and_conflicts_fail():
    from v32_record_semantics import resolve
    rule={'match':{'outcome_keys':['bd'],'measurement_year_present':False},'values':{'n_policy':'withhold','time_basis':'Historical study'},'evidence':{'quote':'BD adopted'}}
    plan={'record_semantics':[rule]};seen=[]
    assert resolve(plan,'bd','Table 1',None,[],{},lambda e:seen.append(e))==rule['values']
    assert len(seen)==1
    assert resolve(plan,'soc','Table 1',None,[],{},lambda e:None)=={}
    assert resolve(plan,'bd','Table 1',None,[],{'measurement_year':'2017'},lambda e:None)=={}
    other=copy.deepcopy(rule);other['values']['n_policy']='inherit_experiment'
    with pytest.raises(ValueError,match='Conflicting'):resolve({'record_semantics':[rule,other]},'bd','Table 1',None,[],{},lambda e:None)

def test_opt_in_compilation_preserves_depth_time_and_withholds_n(tmp_path):
    from test_shared_v286 import extended
    from compile_semantics import materialize
    paper,path,plan,_=extended(tmp_path)
    outcome=plan['table_groups'][0]['columns'][0].get('outcome',plan['table_groups'][0].get('outcome'))
    # Use the existing source-backed fixture, no fabricated production values.
    proof=plan['statistics_groups'][0]['evidence']
    plan['v32_semantic_compilation']=True
    plan['record_semantics']=[{'match':{'outcome_keys':[outcome]},'values':{'n_policy':'withhold','statistic_level':'pooled_across_years','time_basis':'2004–2014'},'evidence':proof}]
    plan['outcomes'][outcome]['fields'].update(soil_depth_top_cm='0',soil_depth_bottom_cm='30',depth_basis='unclear')
    path.write_text(json.dumps(plan),encoding='utf8');materialize(paper,path,paper/'newbuild')
    rows=list(csv.DictReader((paper/'newbuild/arm_observations.csv').open(encoding='utf8')))
    assert all(r['n']=='' and r['depth_basis']=='unclear' for r in rows)
    ledger=list(csv.DictReader((paper/'newbuild/source_result_ledger.csv').open(encoding='utf8')))
    assert all(r['time_basis']=='2004–2014' and r['statistic_level'] in ('pooled_across_years','marginal_mean') for r in ledger)
    identities=json.loads((paper/'newbuild/v32_record_identities.json').read_text())
    assert all(r['source_semantics']['statistic_level']=='pooled_across_years' for r in identities)

def test_relative_contrast_does_not_inherit_total_denominator():
    from v32_record_semantics import resolve
    p={'record_semantics':[{'match':{'result_types':['mean'],'contexts':['total']},
       'values':{'denominator':'not applicable: total depth'},'evidence':{'quote':'total'}}]}
    assert resolve(p,'runoff','Text',None,['total'],{},lambda e:None,'relative_contrast')=={}

def test_source_time_description_never_erases_the_actual_year():
    from v32_record_semantics import time_identity
    assert time_identity({'measurement_year':'2005'},{'time_basis':'measurement_year'})=='2005'
    assert time_identity({'measurement_year':'2015'},{'time_basis':'measurement_year'})=='2015'
    assert time_identity({'season_label':'seven-year annual average'},{})=='seven-year annual average'
    assert time_identity({}, {'time_basis':'measurement_year'})=='not reported explicitly'

def test_reported_management_year_span_is_not_an_unknown_year_wildcard():
    from v32_record_semantics import year_matches
    assert year_matches('2005','2005-2015') and year_matches('2015','2005–2015')
    assert not year_matches('2016','2005-2015')
    assert not year_matches('','2005-2015')
    assert not year_matches('2004–2014','2005-2015')
    assert not year_matches('2005','2015-2005')

def test_relative_scope_does_not_assert_averaging_and_formula_denominator_is_explicit(tmp_path):
    from test_shared_v286 import extended
    from compile_semantics import materialize
    paper,path,plan,proof=extended(tmp_path)
    plan['v32_semantic_compilation']=True
    plan['outcomes']['rootN']['formula']={'denominator':'nitrogen_applied','evidence':proof}
    plan['text_results']=[{**proof,'result_type':'relative_contrast','outcome':'rootN','experiment':'e',
                          'selector':{'T':'NT'},'value':'12','definition':'reported contrast',
                          'denominator':'CT source value'}]
    path.write_text(json.dumps(plan),encoding='utf8');materialize(paper,path,paper/'scopes_build')
    scopes=list(csv.DictReader((paper/'scopes_build/arm_scopes.csv').open(encoding='utf8')))
    assert all(json.loads(s['averaged_over_factors'])==[] for s in scopes if s['scope_type']=='reported_contrast')
    assert any(json.loads(s['averaged_over_factors']) for s in scopes if s['scope_type']=='marginal_mean')
    ledger=list(csv.DictReader((paper/'scopes_build/source_result_ledger.csv').open(encoding='utf8')))
    assert all('nitrogen_applied' in r['denominator'] for r in ledger if r['result_type']=='mean')
    assert ledger[-1]['denominator']=='CT source value'

def test_same_members_do_not_merge_different_source_scope_definitions(tmp_path):
    from test_shared_v286 import extended
    from compile_semantics import materialize
    paper,path,plan,proof=extended(tmp_path)
    plan['v32_semantic_compilation']=True
    plan['text_results']=[{**proof,'result_type':'mean','outcome':'rootN','experiment':'e',
                          'selector':{'T':'NT'},'value':value,'definition':definition}
                         for value,definition in [('12','Source definition one'),('15','Source definition two')]]
    path.write_text(json.dumps(plan),encoding='utf8');materialize(paper,path,paper/'distinct_scopes')
    core=list(csv.DictReader((paper/'distinct_scopes/arm_observations.csv').open(encoding='utf8')))
    scopes={r['scope_id']:r for r in csv.DictReader((paper/'distinct_scopes/arm_scopes.csv').open(encoding='utf8'))}
    assert core[-1]['arm_id']!=core[-2]['arm_id']
    assert scopes[core[-1]['arm_id']]['source_definition']=='Source definition two'
    assert scopes[core[-2]['arm_id']]['source_definition']=='Source definition one'

def test_audit_evidence_factoring_is_lossless():
    from v32_retest_audit import share_text
    original={'rows':[{'quote':'Source quotation '*30,'raw':'0.78bC'}, {'quote':'Source quotation '*30,'raw':'0.92abcC'}]}
    packed=share_text(original)
    assert len(packed['shared_text'])==1
    assert packed['data']['rows'][0]['raw']=='0.78bC'
    assert packed['shared_text'][packed['data']['rows'][0]['quote']['$text']]==original['rows'][0]['quote']

def test_different_reported_fraction_methods_do_not_pair():
    import v3_triage,v3_scope
    base={'paper_id':'P','experiment_id':'E','v3_scope':'in_scope','v3_outcome_id':'SC01','outcome_name_reported':'Aggregate SOC',
          'v3_family':'SOC','v3_tier':'main','v3_grade':'C','v3_b_flags':'','v3_c_reasons':'source_mapping_pending',
          'v3_statistic_level':'mean','v3_n':'','crop_name':'soybean','measurement_year':'2017','season_label':'',
          'timepoint_within_year':'','soil_depth_top_cm':'0','soil_depth_bottom_cm':'15','unit_reported':'g/kg','table_figure_id':'Table 3',
          'sampling_event_id':'same_event','mean_value':'1'}
    rows=[{**base,'arm_id':arm,'arm_observation_id':arm+fraction} for arm in ('ct','nt') for fraction in ('large','small')]
    arms=[{'arm_id':arm,'tillage_category':cat,'residue_management':'removed','crop_diversity_category':'monoculture'} for arm,cat in [('ct','CT'),('nt','NT')]]
    data={'treatment_arms':arms,'arm_scopes':[],'v32_pairing_dimensions':{r['arm_observation_id']:{'measurement_method':r['arm_observation_id'][2:]} for r in rows}}
    pairs=v3_triage.build_pairs(rows,data,v3_scope.load_config())
    assert len(pairs)==2
    assert all(p['treatment_obs_id'][2:]==p['control_obs_id'][2:] for p in pairs)

def test_held_source_identity_and_n_survive_triage(tmp_path,monkeypatch):
    from test_v31 import write
    from v32_record_semantics import binding_fields
    import shared_materialize,v3_triage
    monkeypatch.setattr(shared_materialize,'check_source_evidence',lambda folder,e:1)
    base={'paper_id':'P','experiment_id':'P_E01','outcome_id':'','outcome_name_reported':'Soil organic carbon',
          'outcome_metric':'concentration','unit_reported':'g kg-1','value_raw':'12','mean_value':'12','n':'',
          'source_pdf_page':'1','table_figure_id':'Table 1','crop_name':'maize','measurement_year':'2017',
          'soil_depth_top_cm':'0','soil_depth_bottom_cm':'15','sampling_event_id':'E2017','data_location_type':'table'}
    rows=[{**base,'arm_observation_id':'P_O0001','arm_id':'P_E01_A01'},
          {**base,'arm_observation_id':'P_O0002','arm_id':'P_E01_A02'}]
    write(tmp_path/'arm_observations.csv',rows)
    write(tmp_path/'experiments.csv',[{'experiment_id':'P_E01','number_blocks':'4'}])
    write(tmp_path/'treatment_arms.csv',[{'arm_id':'P_E01_A01','tillage_category':'CT'}, {'arm_id':'P_E01_A02','tillage_category':'NT'}])
    hold={'arm_observation_id':'P_O0001','binding':binding_fields(rows[0]),'target_family':'SOC',
          'reason':'Total C measured; inorganic carbon status unresolved.','evidence':{'quote':'total C'}}
    (tmp_path/'v32_mapping_holds.json').write_text(json.dumps([hold]))
    policy={'arm_observation_id':'P_O0001','binding':binding_fields(rows[0]),'source_semantics':{'n_policy':'withhold'}}
    (tmp_path/'v32_record_identities.json').write_text(json.dumps([policy]))
    result=v3_triage.triage(tmp_path,{'errors':[],'blockers':[],'warnings':[]})
    out={x['arm_observation_id']:x for x in result['observations']}
    assert out['P_O0001']['v3_outcome_id']=='' and out['P_O0001']['v3_grade']=='C'
    assert out['P_O0001']['v3_n']=='' and out['P_O0002']['v3_n']=='4'
    assert out['P_O0002']['v3_outcome_id']=='SC01'
    assert 'source_mapping_pending' in out['P_O0001']['v3_c_reasons']
    assert out['P_O0001']['value_raw']=='12'
    hold['binding']['value_raw']='13';(tmp_path/'v32_mapping_holds.json').write_text(json.dumps([hold]))
    with pytest.raises(ValueError,match='binding mismatch'):v3_triage.triage(tmp_path,{'errors':[],'blockers':[],'warnings':[]})

def test_unresolved_table_cells_keep_original_data_without_invented_arms(tmp_path):
    from test_shared_v286 import extended
    from compile_semantics import materialize
    paper,path,plan,_=extended(tmp_path)
    plan['v32_semantic_compilation']=True
    row=plan['table_groups'][0]['rows'][0];row.update(interpretation_resolved=False,pending_reason='Printed treatment label conflicts with heading.',evidence=plan['statistics_groups'][0]['evidence'])
    expected=plan['table_expected_counts']['Table 1'];plan['table_expected_counts']['Table 1']-=len(plan['table_groups'][0]['columns'])
    path.write_text(json.dumps(plan),encoding='utf8');materialize(paper,path,paper/'pending_build')
    retained=json.loads((paper/'pending_build/v32_pending_table_cells.json').read_text())
    core=list(csv.DictReader((paper/'pending_build/arm_observations.csv').open(encoding='utf8')))
    assert len(retained)+len(core)==expected and all(x['numeric_value_discarded'] is False for x in retained)
    assert retained[0]['cell']['raw']!='' and retained[0]['line']==row['line']
