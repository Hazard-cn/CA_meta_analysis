import copy
import importlib.util
import json
import sys
from pathlib import Path
import pytest

SPEC=importlib.util.spec_from_file_location('teacher_revision',Path(__file__).parents[1]/'scripts/integrate_teacher_revision.py')
m=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(m)
sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import attach_graph_review as graph


def row(rid='A0025-AO001',arm='A0025-A1',crop='corn',year='1991'):
    return dict(arm_observation_id=rid,paper_id='A0025',arm_id=arm,crop_name=crop,
                measurement_year=year,table_figure_id='Fig. 1A',outcome_name_standard='grain_yield')


def test_identity_uses_semantics_not_record_id():
    # Same source ID does not determine an arm or observation identity.
    labels={'A0025-A1':'C/C','A0025-A2':'C/S'}
    a=m.unique_figure_map([row()],labels)
    b=m.unique_figure_map([row(arm='A0025-A2')],labels)
    assert set(a)!=set(b)
    assert ('maize','1991','CC','fig1a') in a


def test_duplicate_semantic_candidates_rejected():
    with pytest.raises(ValueError,match='Ambiguous semantic'):
        m.unique_figure_map([row(),row(rid='A0025-AO999')],{'A0025-A1':'C/C'})


def test_sd_precision_is_not_lost_on_agreement():
    point={'uncertainty_usable':'yes','precision_flags':'[]'}
    assert m.acceptable_sd(point)
    for flag in ['uncertainty_low_pixel_precision','uncertainty_bounds_include_zero','uncertainty_unresolved']:
        point['precision_flags']='["'+flag+'"]'
        assert not m.acceptable_sd(point)
    point={'uncertainty_usable':'no','precision_flags':'[]'}
    assert not m.acceptable_sd(point)


def test_full_independent_farmer_matrix_preserves_missingness():
    values=[v for row in m.FARMER_TABLE1.values() for v in row]
    assert len(values)==84
    assert sum(v is not None for v in values)==64
    assert sum(v is None for v in values)==20
    assert not any(v==0 for v in values if v is not None)


def test_existing_output_is_never_overwritten(tmp_path):
    out=tmp_path/'out';out.mkdir();(out/'user_data').write_text('preserve')
    with pytest.raises(ValueError,match='overwrite'):
        m.build(tmp_path/'base',tmp_path/'source',tmp_path/'figures',out,tmp_path/'report')
    assert (out/'user_data').read_text()=='preserve'


def test_source_output_alias_rejected(tmp_path):
    with pytest.raises(ValueError,match='independent'):
        m.build(tmp_path,tmp_path/'source',tmp_path/'figures',tmp_path,tmp_path/'report')


def farmer_fixture():
    tables={k:[] for k in m.TABLE_KEYS};cells=[];designs=[]
    for district,values in m.FARMER_TABLE1.items():
        for yi,year in enumerate(['2008','2010']):
            pair=values[yi*2:yi*2+2];eid=district+year
            if any(v is not None for v in pair):
                tables['experiments'].append(dict(experiment_id=eid,paper_id='A0734',randomized='no'))
                designs.append(dict(experiment_id=eid,evidence_group='observational'))
            for ci,category in enumerate(['CT','ZT']):
                value=pair[ci];aid=eid+category
                cells.append(dict(source_cell_id=aid,table_figure_id='Table 1',aggregation_level='district',
                    district_or_aggregate=district,measurement_year=year,category_reported=category,
                    value_numeric='' if value is None else str(value),value_raw='' if value is None else str(value)))
                if value is None:continue
                tables['treatment_arms'].append(dict(arm_id=aid,paper_id='A0734',experiment_id=eid,arm_label_reported=category))
                tables['arm_observations'].append(dict(paper_id='A0734',source_row_or_text=district,
                    measurement_year=year,column_context=year+' '+category+';',mean_value=str(value),n='',uncertainty_value='',sd_derived=''))
            if all(v is not None for v in pair):
                tables['comparisons'].append(dict(paper_id='A0734',treatment_arm_id=eid+'ZT',
                    control_arm_id=eid+'CT',comparator_eligible='unclear'))
    return tables,cells,designs


def test_farmer_observations_retained_but_not_promoted_to_trial():
    tables,cells,designs=farmer_fixture()
    checks,summary=m.verify_farmer(tables,cells,designs)
    assert len(checks)==84 and summary['numeric_means_preserved']==64
    assert summary['descriptive_comparisons_preserved']==25 and not summary['analysis_ready']


def test_total_survey_n_cannot_be_used_as_arm_n():
    tables,cells,designs=farmer_fixture();tables['arm_observations'][0]['n']='927'
    with pytest.raises(ValueError,match='fabricated'):m.verify_farmer(tables,cells,designs)


def test_observational_source_cannot_be_reclassified_randomized():
    tables,cells,designs=farmer_fixture();tables['experiments'][0]['randomized']='yes'
    with pytest.raises(ValueError,match='misclassified'):m.verify_farmer(tables,cells,designs)


def test_cross_district_farmer_pair_rejected():
    tables,cells,designs=farmer_fixture()
    tables['comparisons'][0]['control_arm_id']=tables['comparisons'][1]['control_arm_id']
    with pytest.raises(ValueError,match='pairing'):m.verify_farmer(tables,cells,designs)


def test_graph_manifest_traversal_rejected_before_read(tmp_path):
    with pytest.raises(ValueError,match='inside'):
        graph.safe_relative(tmp_path,'../source.csv')


def test_graph_hash_mismatch_creates_no_attachment(tmp_path):
    figures=tmp_path/'figures';figures.mkdir()
    (figures/'points.csv').write_text('tampered',encoding='utf-8')
    (figures/'figures_manifest.json').write_text(json.dumps({'analysis_ready':False,
        'files_sha256':{'points.csv':'0'*64}}),encoding='utf-8')
    target=tmp_path/'curated'
    with pytest.raises(ValueError,match='hash mismatch'):graph.attach(target,figures)
    assert not target.exists()


def test_graph_attachment_never_overwrites_existing_evidence(tmp_path):
    target=tmp_path/'curated';dest=target/'supplementary/figure_review_v27';dest.mkdir(parents=True)
    (dest/'points.csv').write_text('preserve')
    with pytest.raises(ValueError,match='overwrite'):graph.attach(target,tmp_path/'figures')
    assert (dest/'points.csv').read_text()=='preserve'
