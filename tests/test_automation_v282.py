"""Rules and rejection cases only, not evidence of scientific correctness."""
import csv
import json
import sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from automation_contract import authorized_update, binding_ok, digest, safe_file, screening_classification, background_crop_role
from nonmean_adapter import quantity, parse_record, build_registry, validate_registry


def binding(tmp_path, **kwargs):
    (tmp_path / 'page.png').write_bytes(b'synthetic source fixture')
    return dict(review_status='reviewed', reviewer='test', source_quote='test source statement',
                source_locator='test figure', source_pdf_page='1', evidence_image='page.png',
                evidence_image_sha256=digest(tmp_path / 'page.png'), old_value='', **kwargs)


def test_depth_is_outcome_not_layer(tmp_path):
    b = binding(tmp_path, table='arm_observations', field='outcome_metric', normalized_value='depth', rule='reviewed_observed_depth', measurement_role='measured_depth_not_sampling_layer')
    core = dict(outcome_metric='', outcome_name_reported='frost depth', unit_reported='cm')
    assert authorized_update(tmp_path, b, core) == 'apply'
    core['outcome_metric'] = 'depth'
    assert authorized_update(tmp_path, b, core) == 'already_current'
    core['outcome_metric'] = 'rate'
    assert 'cannot be overwritten' in authorized_update(tmp_path, b, core)
    core.update(outcome_metric='', outcome_name_reported='SOC')
    assert authorized_update(tmp_path, b, core) != 'apply'


@pytest.mark.parametrize('basis', ['soil_cores', 'years', 'treatment_averages', '', 'unknown'])
def test_n_rejects_subsamples(tmp_path, basis):
    b = binding(tmp_path, table='arm_observations', field='n', normalized_value='9', reported_value='9', statistic_level='arm_mean', n_basis=basis)
    assert authorized_update(tmp_path, b, {'n': ''}) != 'apply'


def test_n_and_source_hash(tmp_path):
    b = binding(tmp_path, table='arm_observations', field='n', normalized_value='3', reported_value='3', statistic_level='arm_mean', n_basis='independent_experimental_units')
    assert authorized_update(tmp_path, b, {'n': ''}) == 'apply'
    (tmp_path / 'page.png').write_bytes(b'changed')
    assert not binding_ok(tmp_path, b)
    assert authorized_update(tmp_path, b, {'n': ''}) != 'apply'


def test_baseline_no_area_to_concentration(tmp_path):
    b = binding(tmp_path, table='experiments', field='baseline_available_p_value', normalized_value='13', raw_value='13', raw_unit='kg P ha-1', conversion_factor='1', timing='before_treatment', depth_basis='0-15 cm')
    assert 'area amount' in authorized_update(tmp_path, b, {'baseline_available_p_value': ''})


def test_source_bound_ph_and_wrong_table(tmp_path):
    b = binding(tmp_path, table='experiments', field='baseline_ph', normalized_value='8.6', raw_value='8.6', raw_unit='dimensionless', timing='before_treatment', depth_basis='0-15 cm')
    assert authorized_update(tmp_path, b, {'baseline_ph': ''}) == 'apply'
    b['table'] = 'arm_observations'
    assert 'whitelist' in authorized_update(tmp_path, b, {'baseline_ph': ''})


def test_path_escape(tmp_path):
    with pytest.raises(ValueError):
        safe_file(tmp_path, '../outside.png')


def test_background_role_cannot_approve_other_point(tmp_path):
    (tmp_path / 'bundle').mkdir()
    (tmp_path / 'bundle/generic_values.csv').write_text('frozen', encoding='utf8')
    (tmp_path / 'page.png').write_bytes(b'synthetic source fixture')
    b = binding(tmp_path, field='crop', role='site_background_only', position_id='P1', arm_observation_id='AO1', point_id='point1', bundle_dir='bundle', frozen_value='spring barley', core_value='', observation_crop_status='not_attributed', frozen_values_sha256=digest(tmp_path / 'bundle/generic_values.csv'), background_evidence_image='page.png', background_evidence_sha256=digest(tmp_path / 'page.png'))
    (tmp_path / 'figure_context_roles.json').write_text(json.dumps({'version': '1', 'records': [b]}))
    pos = dict(position_id='P1', point_id='point1', bundle_dir='bundle')
    core = dict(arm_observation_id='AO1', crop_name='')
    assert background_crop_role(tmp_path, pos, {'crop': 'spring barley'}, core, [])
    pos['point_id'] = 'another'
    errors = []
    assert not background_crop_role(tmp_path, pos, {'crop': 'spring barley'}, core, errors)
    assert errors


def test_screening_requires_exclusion_and_zero_observations(tmp_path):
    b = binding(tmp_path, paper_id=tmp_path.name, decision='excluded_observational', source_decision_id='S1')
    (tmp_path / 'scope_manifest.json').write_text(json.dumps({'include_observational': False}))
    (tmp_path / 'source_scope_decisions.json').write_text(json.dumps({'decisions': [dict(source_id='S1', exclusion_basis='observational_excluded', review_status='reviewed', source_quote=b['source_quote'], evidence_image='page.png')]}))
    b.update(scope_manifest_sha256=digest(tmp_path / 'scope_manifest.json'), source_scope_decisions_sha256=digest(tmp_path / 'source_scope_decisions.json'))
    (tmp_path / 'screening_disposition.json').write_text(json.dumps({'version': '1', 'records': [b]}))
    data = dict(papers=[{}], experiments=[dict(experiment_id='E1', site_id='', measurement_context='')], arm_observations=[], comparisons=[], treatment_arms=[])
    result = screening_classification(tmp_path, data)
    assert result['excluded'] and len(result['not_applicable_messages']) == 2
    data['arm_observations'] = [{}]
    assert not screening_classification(tmp_path, data)['excluded']
    data['arm_observations'] = []
    (tmp_path / 'scope_manifest.json').write_text(json.dumps({'include_observational': True}))
    assert not screening_classification(tmp_path, data)['excluded']


@pytest.mark.parametrize('raw', ['not 3', '3 to unknown', 'SD 1.4', '12.5 dollars plus 3', '101%', '10 to 2'])
def test_no_partial_numeric_inference(raw):
    assert quantity(raw) is None


@pytest.mark.parametrize('stat,raw,kind', [('IQR', '1.4', 'interquartile_range'), ('profit range', '500–2300', 'range'), ('profit at 60% probability', '∼620', 'conditional_profit'), ('probability at profit >2300', '10%', 'conditional_probability'), ('higher profit frequency', 'more than 60%', 'frequency'), ('probability threshold', 'below 30% around US$675', 'conditional_probability'), ('profit at probability ≤5%', '2300 to 2750', 'conditional_profit')])
def test_nonmean_semantics(stat, raw, kind):
    parsed = parse_record({'statistic': stat, 'value_raw': raw}, 'root_distribution_source_results.csv')
    assert parsed['result_type'] == kind
    assert 'mean' not in parsed and 'sd' not in parsed
    assert parsed['probability_convention'] == 'not_inferred'


def test_nonmean_registry_tamper(tmp_path):
    p = tmp_path / 'root_distribution_source_results.csv'
    with p.open('w', newline='', encoding='utf8') as f:
        w = csv.DictWriter(f, fieldnames=['source_occurrence_id', 'statistic', 'value_raw']);w.writeheader();w.writerow(dict(source_occurrence_id='S1', statistic='IQR', value_raw='1.4'))
    data = build_registry(tmp_path)
    target = tmp_path / 'structured_nonmean_results.json'
    target.write_text(json.dumps(data))
    assert not validate_registry(tmp_path)
    data['records'][0]['typed_result']['result_type'] = 'mean'
    target.write_text(json.dumps(data))
    assert validate_registry(tmp_path)


@pytest.mark.parametrize('raw,declared,kind', [('−2.2 to 4.6', 'range_of_absolute_contrasts', 'range_of_absolute_differences'), ('2.9', 'absolute_contrast', 'absolute_difference'), ('US$ 93–245', 'absolute_contrast', 'range_of_absolute_differences')])
def test_legacy_absolute_ranges(raw, declared, kind):
    row = dict(value_raw=raw, faithful_result_type=declared, unit_reported='US$ ha-1' if raw.startswith('US$') else 'kg N2O-N ha-1')
    parsed = parse_record(row, 'root_absolute_contrast_results.csv')
    assert parsed['result_type'] == kind
    assert 'mean' not in parsed and 'sd' not in parsed
    row['faithful_result_type'] = 'mean'
    assert parse_record(row, 'root_absolute_contrast_results.csv') is None
