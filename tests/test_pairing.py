"""Synthetic regression cases: no research inputs or effect estimation are run."""
from __future__ import annotations

from contextlib import contextmanager
import csv
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE / 'codebook' / 'build_observations_from_arm_observations.py'
spec = importlib.util.spec_from_file_location('safe_pairing', SCRIPT)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@contextmanager
def temporary_directory():
    # Sandbox-compatible location; validate the exact recursive-cleanup target.
    parent = Path(os.environ.get('CA_META_TEST_TMP', str(PACKAGE / 'tests'))).resolve()
    temporary = tempfile.TemporaryDirectory(prefix='pairing-test-', dir=parent)
    try:
        yield temporary.name
    finally:
        target = Path(temporary.name).resolve()
        if parent not in target.parents:
            raise RuntimeError('refusing cleanup outside the test workspace')
        temporary.cleanup()


def fixture():
    tables = {
        'papers': [{'paper_id': 'P1'}],
        'experiments': [{'experiment_id': 'E1', 'paper_id': 'P1', 'experiment_family_id': 'F1',
                         'experimental_unit': 'plot', 'repeated_measurement': 'yes'}],
        'treatment_arms': [{'arm_id': aid, 'paper_id': 'P1', 'experiment_id': 'E1',
                            'arm_role_default': 'intervention' if aid == 'T1' else 'comparator'} for aid in ('T1', 'C1')],
        'comparisons': [{'comparison_id': 'COMP1', 'paper_id': 'P1', 'experiment_id': 'E1',
                         'treatment_arm_id': 'T1', 'control_arm_id': 'C1', 'comparator_eligible': 'yes',
                         'shared_control_id': 'SC1', 'multiarm_set_id': 'MA1'}],
        'arm_observations': [],
    }
    evidence, metadata = [], []
    for aid, oid, mean in [('T1', 'OT1', '10'), ('C1', 'OC1', '8')]:
        row = {field: '' for field in builder.CORE_REQUIRED['arm_observations']}
        row.update(arm_observation_id=oid, paper_id='P1', experiment_id='E1', arm_id=aid,
                   outcome_id='YIELD', outcome_metric='grain_yield', crop_name='maize', crop_stage='harvest',
                   measurement_year='2020', season_label='summer', timepoint_within_year='harvest',
                   measurement_start_date='2020-09-01', measurement_end_date='2020-09-01',
                   depth_basis='not_applicable', measurement_method='weighed_dry_grain',
                   unit_reported='Mg/ha', unit_standard='Mg/ha', unit_conversion_factor='1', mean_value=mean, value_raw=mean,
                   uncertainty_value='0.5', uncertainty_type='SE', n='4',
                   effect_cluster_id='DG1', sampling_event_id='EV1', sd_derived='999999')
        tables['arm_observations'].append(row)
        ev = {field: '' for field in builder.EVIDENCE_FIELDS}
        ev.update(arm_observation_id=oid, paper_id='P1', source_kind='table', source_locator='Table 1, row maize',
                  review_status='reviewed', reviewer='test-reviewer', value_scale='reported',
                  uncertainty_scale='reported', uncertainty_unit='Mg/ha', n_basis='independent_experimental_units',
                  statistic_level='arm_mean', definition_id='yield_dry_grain_per_area', measurement_basis='actual',
                  study_setting='field_in_situ', study_family_id='F1', sampling_event_id='EV1',
                  dependency_group_id='DG1', cross_source_checked='yes')
        evidence.append(ev)
        for field, value, definition in [('definition_id', ev['definition_id'], 'dry harvested grain mass / harvested plot area'),
                                          ('n', '4', 'four randomized independent plots per treatment')]:
            metadata.append({'table': 'arm_observations', 'record_id': oid, 'field': field,
                             'normalized_value': value, 'reported_value': value, 'definition': definition,
                             'source_pdf_page': '4', 'source_locator': 'Table 1 and Methods',
                             'review_status': 'reviewed', 'reviewer': 'test-reviewer'})
    return tables, evidence, metadata


def export_fixture(directory, data):
    tables, evidence, metadata = data[:3]
    scopes = data[3] if len(data) > 3 else None
    directory.mkdir()
    datasets = [*tables.items(), ('observation_evidence', evidence), ('metadata_evidence', metadata)]
    result_types = data[4] if len(data) > 4 else mean_result_types(tables)
    datasets.append(('observation_result_types', result_types))
    if scopes is not None:
        datasets.append(('arm_scopes', scopes))
    for name, rows in datasets:
        fields = list(dict.fromkeys(k for row in rows for k in row)) or builder.CORE_REQUIRED.get(name, [])
        with (directory / f'{name}.csv').open('w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


def mean_result_types(tables):
    return [dict(arm_observation_id=row['arm_observation_id'], result_type='mean', approximate='no',
                 denominator='', definition='Source-reported individual or aggregate mean',
                 source_locator='Table1', evidence_image='source/page_0001.png',
                 review_status='reviewed', reviewer='test-reviewer') for row in tables['arm_observations']]


def classified_data(data):
    """Explicit mean labels for synthetic positive fixtures, never production inference."""
    if len(data) == 5:
        return data
    if len(data) not in {3, 4}:
        raise ValueError('Synthetic fixture needs core, evidence and metadata')
    base = (*data, []) if len(data) == 3 else tuple(data)
    return (*base, mean_result_types(data[0]))


def scope_fixture():
    tables, evidence, metadata = fixture()
    scopes = []
    for index, aid in enumerate(('T1', 'C1')):
        sid = f'P1-SCOPE-{index + 1}'
        scopes.append(dict(scope_id=sid, paper_id='P1', experiment_id='E1', scope_type='pooled_across_years',
                           scope_label=f'{aid} source-reported multi-year mean', member_arm_ids=json.dumps([aid]),
                           averaged_over_factors=json.dumps(['measurement_year']), statistic_level='pooled_across_years',
                           source_definition='Author-reported multi-year grain yield; exact averaging weights not stated',
                           source_pdf_page='4', source_locator='Table 1 summary', evidence_image='source/page_0004.png',
                           dependency_group_id='DG1', review_status='reviewed', reviewer='test-reviewer'))
        tables['arm_observations'][index].update(arm_id=sid, measurement_year='', season_label='source pooled summary',
                                               measurement_start_date='', measurement_end_date='')
        evidence[index]['statistic_level'] = 'pooled_across_years'
    tables['comparisons'] = []
    return tables, evidence, metadata, scopes


class PairingTests(unittest.TestCase):
    def pair(self, data=None):
        return builder.build_pairs(*classified_data(data or fixture()))

    def assert_unselected(self, rows):
        for row in rows:
            for key in ('treatment_mean', 'control_mean', 'treatment_arm_observation_id', 'control_arm_observation_id',
                        'treatment_sd_derived', 'control_sd_derived', 'effect_size_raw', 'sampling_variance'):
                self.assertEqual(row[key], '', key)

    def test_unique_pair_has_no_effects_and_is_never_ready(self):
        rows, audits = self.pair()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row['pairing_status'], 'matched')
        self.assertEqual(row['treatment_sd_derived'], 1)
        self.assertEqual(row['analysis_readiness'], 'not_ready')
        self.assertEqual(row['effect_cluster_id'], 'DG1')
        self.assertEqual(row['shared_control_id'], 'SC1')
        for field in ('effect_size_method', 'effect_size_raw', 'effect_size_benefit_direction', 'sampling_variance'):
            self.assertEqual(row[field], '')
        self.assertEqual(list(row), builder.OBSERVATIONS_HEADER)
        self.assertEqual(json.loads(audits[0]['match_context_json'])['study_family_id'], 'F1')

    def test_compatibility_header_is_identical_to_v17_template(self):
        with (PACKAGE / 'codebook' / 'observations.csv').open(encoding='utf-8-sig') as handle:
            self.assertEqual(next(csv.reader(handle)), builder.OBSERVATIONS_HEADER)

    def test_ambiguous_preserves_every_candidate_and_selects_none(self):
        data = fixture()
        tables, evs, meta = data
        original = tables['arm_observations'][0]
        duplicate = dict(original, arm_observation_id='OT2')
        tables['arm_observations'].append(duplicate)
        evs.append(dict(evs[0], arm_observation_id='OT2', source_kind='text', source_locator='Results paragraph'))
        meta.extend(dict(m, record_id='OT2') for m in list(meta) if m['record_id'] == 'OT1')
        rows, audit = self.pair(data)
        self.assertEqual(rows[0]['pairing_status'], 'ambiguous_multiple_candidates')
        self.assertEqual(json.loads(audit[0]['treatment_candidate_ids']), ['OT1', 'OT2'])
        self.assertEqual(json.loads(audit[0]['control_candidate_ids']), ['OC1'])
        self.assert_unselected(rows)

    def test_blank_definition_never_matches(self):
        data = fixture()
        for ev in data[1]:
            ev['definition_id'] = ''
        rows, _ = self.pair(data)
        self.assertFalse(any(r['pairing_status'] == 'matched' for r in rows))
        self.assert_unselected(rows)

    def test_metadata_missing_never_matches(self):
        data = fixture()
        rows, _ = builder.build_pairs(data[0], data[1], result_type_rows=mean_result_types(data[0]))
        self.assertEqual(rows[0]['pairing_status'], 'requires_evidence_review')
        self.assert_unselected(rows)

    def test_wue_same_label_different_denominator_never_matches(self):
        data = fixture()
        for row in data[0]['arm_observations']:
            row.update(outcome_id='WUE', outcome_metric='water_use_efficiency')
        for m in data[2]:
            if m['field'] == 'definition_id':
                m['definition'] = 'grain yield / ' + ('evapotranspiration' if m['record_id'] == 'OT1' else 'irrigation applied')
        rows, audit = self.pair(data)
        self.assertEqual(rows[0]['pairing_status'], 'requires_evidence_review')
        self.assertIn('conflicting full semantic definitions', audit[0]['reason'])
        self.assert_unselected(rows)

    def test_same_named_outcome_different_context_does_not_match(self):
        for field, new_value in [('crop_stage', 'flowering'), ('timepoint_within_year', 'second harvest'),
                                 ('measurement_start_date', '2020-10-01'), ('measurement_end_date', '2020-10-01'),
                                 ('measurement_method', 'estimated'), ('depth_basis', 'equivalent_soil_mass'),
                                 ('soil_depth_bottom_cm', '30'), ('measurement_year', '2021')]:
            with self.subTest(field=field):
                data = fixture()
                data[0]['arm_observations'][1][field] = new_value
                rows, _ = self.pair(data)
                self.assertEqual(len(rows), 2)
                self.assertFalse(any(r['pairing_status'] == 'matched' for r in rows))
                self.assert_unselected(rows)

    def test_sidecar_context_is_part_of_matching(self):
        for field, value in [('statistic_level', 'marginal_mean'), ('measurement_basis', 'rice_equivalent_yield'),
                             ('study_setting', 'ex_situ_lab'), ('definition_id', 'soc_stock'),
                             ('sampling_event_id', 'EV2'), ('dependency_group_id', 'DG2')]:
            with self.subTest(field=field):
                data = fixture()
                data[1][1][field] = value
                rows, _ = self.pair(data)
                self.assertFalse(any(r['pairing_status'] == 'matched' for r in rows))
                self.assert_unselected(rows)

    def test_reported_mean_and_se_are_scaled_once(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001', mean_value='10000', value_raw='10000', uncertainty_value='500')
            ev['uncertainty_unit'] = 'kg/ha'
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_mean'], 10)
        self.assertEqual(rows[0]['treatment_uncertainty_value'], .5)
        self.assertEqual(rows[0]['treatment_sd_derived'], 1)

    def test_variance_scales_by_squared_factor(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001', mean_value='10000', value_raw='10000',
                       uncertainty_value='250000', uncertainty_type='VARIANCE')
            ev['uncertainty_unit'] = '(kg/ha)^2'
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_uncertainty_value'], .25)
        self.assertEqual(rows[0]['treatment_sd_derived'], .5)

    def test_standard_values_are_not_scaled_twice(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001')
            row['value_raw'] = str(float(row['mean_value']) * 1000)
            ev.update(value_scale='standard', uncertainty_scale='standard')
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_mean'], 10)
        self.assertEqual(rows[0]['treatment_uncertainty_value'], .5)

    def test_mean_and_uncertainty_can_have_different_explicit_scales(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001', uncertainty_value='500')
            row['value_raw'] = str(float(row['mean_value']) * 1000)
            ev.update(value_scale='standard', uncertainty_unit='kg/ha')
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_mean'], 10)
        self.assertEqual(rows[0]['treatment_uncertainty_value'], .5)

    def test_negative_nonfinite_or_invalid_numeric_inputs_block_selection(self):
        for field, value in [('uncertainty_value', '-1'), ('uncertainty_value', 'NaN'),
                             ('uncertainty_value', 'inf'), ('mean_value', 'NaN'), ('mean_value', '-inf'),
                             ('n', '0'), ('n', '2.5'), ('n', 'NaN'),
                             ('unit_conversion_factor', '-1'), ('unit_conversion_factor', 'NaN')]:
            with self.subTest(field=field, value=value):
                data = fixture()
                data[0]['arm_observations'][0][field] = value
                rows, _ = self.pair(data)
                self.assertFalse(any(r['pairing_status'] == 'matched' for r in rows))
                self.assert_unselected(rows)

    def test_lsd_is_not_arm_sd(self):
        for kind in ('LSD', 'BLSD'):
            data = fixture()
            for row in data[0]['arm_observations']:
                row['uncertainty_type'] = kind
            rows, _ = self.pair(data)
            self.assertEqual(rows[0]['pairing_status'], 'matched')
            for field in ('treatment_uncertainty_value', 'treatment_uncertainty_type', 'treatment_sd_derived'):
                self.assertEqual(rows[0][field], '')

    def test_se_conversion_requires_independent_n_and_reviewed_n_source(self):
        for condition in ('subsamples', 'missing_source', 'unreviewed_source'):
            with self.subTest(condition=condition):
                data = fixture()
                if condition == 'subsamples':
                    data[1][0]['n_basis'] = 'subsamples'
                elif condition == 'missing_source':
                    data[2][:] = [m for m in data[2] if not (m['record_id'] == 'OT1' and m['field'] == 'n')]
                else:
                    for m in data[2]:
                        if m['record_id'] == 'OT1' and m['field'] == 'n':
                            m['review_status'] = 'pending'
                rows, _ = self.pair(data)
                self.assertEqual(rows[0]['treatment_n'], '')
                self.assertEqual(rows[0]['treatment_sd_derived'], '')
                self.assertEqual(rows[0]['treatment_uncertainty_type'], 'SE')

    def test_zero_sd_and_zero_mean_are_preserved_without_effects(self):
        data = fixture()
        for row in data[0]['arm_observations']:
            row.update(mean_value='0', value_raw='0', uncertainty_value='0', uncertainty_type='SD')
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_mean'], 0)
        self.assertEqual(rows[0]['treatment_sd_derived'], 0)
        self.assertEqual(rows[0]['zero_or_negative_flag'], 'yes')
        self.assertEqual(rows[0]['effect_size_raw'], '')

    def test_invalid_comparison_does_not_match(self):
        for condition in ('same_arm', 'ineligible', 'cross_experiment'):
            data = fixture()
            if condition == 'same_arm':
                data[0]['comparisons'][0]['control_arm_id'] = 'T1'
            elif condition == 'ineligible':
                data[0]['comparisons'][0]['comparator_eligible'] = 'unclear'
            else:
                data[0]['treatment_arms'][1]['experiment_id'] = 'E2'
            rows, _ = self.pair(data)
            self.assertEqual(rows[0]['pairing_status'], 'invalid_comparison')
            self.assert_unselected(rows)

    def test_background_reference_and_invalid_control_roles_are_blocked(self):
        for role in ('background_reference', '', 'unclear', 'typo'):
            with self.subTest(role=role):
                data = fixture()
                data[0]['treatment_arms'][1]['arm_role_default'] = role
                rows, _ = self.pair(data)
                self.assertEqual(rows[0]['pairing_status'], 'invalid_comparison')
                self.assert_unselected(rows)
        # The v1.7 role is a default; actual eligible comparisons may reuse an intervention arm.
        data = fixture()
        data[0]['treatment_arms'][1]['arm_role_default'] = 'intervention'
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['pairing_status'], 'matched')

    def test_shared_control_retained_and_missing_group_blocks(self):
        data = fixture()
        data[0]['comparisons'].append(dict(data[0]['comparisons'][0], comparison_id='COMP2'))
        rows, _ = self.pair(data)
        self.assertEqual([r['shared_control_id'] for r in rows], ['SC1', 'SC1'])
        self.assertEqual([r['control_arm_observation_id'] for r in rows], ['OC1', 'OC1'])
        data[0]['comparisons'][1]['shared_control_id'] = ''
        rows, _ = self.pair(data)
        self.assertEqual(rows[1]['pairing_status'], 'invalid_comparison')

    def test_duplicate_identifiers_fail_instead_of_deduplicating(self):
        data = fixture()
        data[0]['arm_observations'].append(dict(data[0]['arm_observations'][0]))
        with self.assertRaises(ValueError):
            self.pair(data)
        data = fixture()
        data[1].append(dict(data[1][0]))
        with self.assertRaises(ValueError):
            self.pair(data)

    def test_blank_uncertainty_requires_explicit_none(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(uncertainty_value='', uncertainty_type='')
            ev.update(uncertainty_scale='none', uncertainty_unit='')
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['pairing_status'], 'matched')
        self.assertEqual(rows[0]['treatment_sd_derived'], '')

    def test_figure_pending_is_never_selected(self):
        data = fixture()
        data[1][0]['source_kind'] = 'figure_pending'
        rows, _ = self.pair(data)
        self.assert_unselected(rows)

    def test_digitized_review_labels_alone_never_select_a_pair(self):
        data = fixture()
        for ev in data[1]:
            ev.update(source_kind='figure_digitized', digitization_id='D1', evidence_image='source/page.png')
        rows, audits = self.pair(data)
        self.assert_unselected(rows)
        self.assertIn('source_dir is required to independently validate', audits[0]['reason'])

    def test_run_exclusively_creates_output_and_preserves_source(self):
        with temporary_directory() as tmp:
            base = Path(tmp)
            src, dest = base / 'input', base / 'output'
            export_fixture(src, fixture())
            before = {p.name: p.read_bytes() for p in src.iterdir()}
            summary = builder.run(src, dest)
            self.assertFalse(summary['analysis_ready'])
            self.assertFalse(summary['effect_estimation_performed'])
            self.assertEqual({p.name: p.read_bytes() for p in src.iterdir()}, before)
            self.assertEqual({p.name for p in dest.iterdir()}, {'observations.csv', 'pairing_review.csv', 'pairing_exclusions.csv', 'build_summary.json'})
            output_before = {p.name: p.read_bytes() for p in dest.iterdir()}
            with self.assertRaises(FileExistsError):
                builder.run(src, dest)
            self.assertEqual({p.name: p.read_bytes() for p in dest.iterdir()}, output_before)
            with self.assertRaises((ValueError, FileExistsError)):
                builder.run(src, src)
            with self.assertRaises(ValueError):
                builder.run(src, src / 'nested')

    def test_empty_existing_output_is_also_protected(self):
        with temporary_directory() as tmp:
            base = Path(tmp)
            src, dest = base / 'input', base / 'existing'
            export_fixture(src, fixture())
            dest.mkdir()
            with self.assertRaises(FileExistsError):
                builder.run(src, dest)
            self.assertEqual(list(dest.iterdir()), [])

    def test_protected_source_snapshot_output_is_rejected(self):
        with temporary_directory() as tmp:
            base = Path(tmp)
            src = base / 'input'
            export_fixture(src, fixture())
            protected = base / 'materials' / 'user_provided'
            protected.mkdir(parents=True)
            with self.assertRaises(ValueError):
                builder.run(src, protected / 'new-output')
            self.assertFalse((protected / 'new-output').exists())

    def test_missing_sidecar_fails_without_output(self):
        with temporary_directory() as tmp:
            base = Path(tmp)
            src, dest = base / 'input', base / 'output'
            export_fixture(src, fixture())
            (src / 'observation_evidence.csv').unlink()
            with self.assertRaises(FileNotFoundError):
                builder.run(src, dest)
            self.assertFalse(dest.exists())

    def test_legacy_cli_cannot_overwrite_anything(self):
        with temporary_directory() as tmp:
            target = Path(tmp) / 'observations.csv'
            target.write_text('do not overwrite', encoding='utf-8')
            result = subprocess.run([sys.executable, str(SCRIPT), 'a.csv', 'c.csv', str(target)],
                                    cwd=tmp, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(target.read_text(encoding='utf-8'), 'do not overwrite')

    def test_scope_contract_matches_shared_contract(self):
        from evidence_contract import SIDECAR_HEADERS, OBS_ENUMS
        self.assertEqual(builder.SCOPE_FIELDS, SIDECAR_HEADERS['arm_scopes'])
        self.assertTrue(builder.SCOPE_STATISTIC_LEVELS <= OBS_ENUMS['statistic_level'])
        self.assertEqual(builder.RESULT_TYPE_FIELDS, SIDECAR_HEADERS['observation_result_types'])

    def test_composition_ratios_are_excluded_on_real_arms_without_deriving_SD_or_n(self):
        tables, evidence, metadata = fixture()
        types = mean_result_types(tables)
        for r in types:
            r.update(result_type='composition_ratio', denominator='Seeds sown in the same plot',
                     definition='Established plants / seeds sown')
        # Invalid-for-derivation fields must never get used as arm SD inputs.
        tables['arm_observations'][0].update(n='NaN', uncertainty_value='-999')
        data = (tables, evidence, metadata, [], types)
        _, prepared = builder.prepare_inputs(*data)
        self.assertTrue(all(r['values'] == {} for items in prepared.values() for r in items))
        rows, review = builder.build_pairs(*data)
        self.assertTrue(all(r['pairing_status'] == 'excluded_non_mean_statistic' for r in rows))
        self.assert_unselected(rows)
        excluded = builder.pairing_exclusions(*data)
        self.assertEqual(len(excluded), 2)
        self.assertTrue(all(r['result_type'] == 'composition_ratio' and not r['scope_id'] for r in excluded))
        self.assertEqual(json.loads(excluded[0]['observation_provenance_json'])['source']['dependency_group_id'], 'DG1')
        self.assertEqual(json.loads(excluded[0]['observation_provenance_json'])['result_type_provenance']['denominator'], 'Seeds sown in the same plot')

    def test_relative_contrast_cannot_masquerade_as_real_arm_mean(self):
        tables, evidence, metadata = fixture()
        types = mean_result_types(tables)
        types[0].update(result_type='relative_contrast', denominator='Control value', definition='Treatment / control')
        with self.assertRaisesRegex(ValueError, 'reported_contrast scope'):
            builder.build_pairs(tables, evidence, metadata, [], types)

    def test_reported_contrast_scope_can_have_no_average_factor(self):
        tables, evidence, metadata, scopes = scope_fixture()
        scopes = scopes[:1]
        scopes[0].update(scope_type='reported_contrast', statistic_level='reported_contrast',
                         member_arm_ids='["T1", "C1"]', averaged_over_factors='[]',
                         source_definition='Author-reported treatment/control ratio, not an arm mean')
        tables['arm_observations'][1]['arm_id'] = 'C1'
        evidence[0]['statistic_level'] = 'reported_contrast'
        evidence[1]['statistic_level'] = 'arm_mean'
        types = mean_result_types(tables)
        types[0].update(result_type='relative_contrast', denominator='C1 source value', definition='T1/C1 ratio')
        data = tables, evidence, metadata, scopes, types
        self.assertEqual(builder.build_pairs(*data), ([], []))
        excluded = builder.pairing_exclusions(*data)
        self.assertEqual(len(excluded), 1)
        self.assertEqual(excluded[0]['pairing_status'], 'excluded_non_mean_statistic')
        scopes[0]['member_arm_ids'] = '[]'
        with self.assertRaisesRegex(ValueError, 'member_arm_ids'):
            builder.prepare_inputs(*data)

    def test_same_arm_temporal_contrast_is_retained_without_invented_arm_or_pairing(self):
        tables, evidence, metadata, scopes = scope_fixture()
        scopes = scopes[:1]
        scopes[0].update(scope_type='reported_contrast', statistic_level='reported_contrast',
                         member_arm_ids='["T1"]', averaged_over_factors='[]',
                         source_definition='T1 current measurement divided by its earlier-study measurement; not an arm mean')
        tables['arm_observations'][1]['arm_id'] = 'C1'
        evidence[0]['statistic_level'] = 'reported_contrast'
        evidence[1]['statistic_level'] = 'arm_mean'
        types = mean_result_types(tables)
        types[0].update(result_type='relative_contrast', denominator='T1 earlier-study measurement from stated baseline period',
                        definition='T1 current / T1 earlier-study measurement')
        data = tables, evidence, metadata, scopes, types
        indexes, prepared = builder.prepare_inputs(*data)
        self.assertEqual(set(indexes['treatment_arms']), {'T1', 'C1'})
        self.assertEqual(builder.build_pairs(*data), ([], []))
        excluded = builder.pairing_exclusions(*data)
        self.assertEqual(len(excluded), 1)
        self.assertEqual(excluded[0]['pairing_status'], 'excluded_non_mean_statistic')
        self.assertEqual(json.loads(excluded[0]['scope_provenance_json'])['member_arm_ids'], '["T1"]')

    def test_result_type_sidecar_requires_complete_unique_classification(self):
        tables, evidence, metadata = fixture()
        for types in [[], mean_result_types(tables)[:1], mean_result_types(tables) * 2]:
            with self.subTest(types=types), self.assertRaises(ValueError):
                builder.build_pairs(tables, evidence, metadata, [], types)
        types = mean_result_types(tables); types[0]['result_type'] = 'unknown'
        with self.assertRaises(ValueError): builder.build_pairs(tables, evidence, metadata, [], types)

    def test_all_python_entrypoints_reject_omitted_or_none_result_types_before_derivation(self):
        data = fixture()
        # The same source is a ratio even when a legacy caller omits the new
        # classification argument; it must never receive an implicit mean label.
        for row in data[0]['arm_observations']:
            row.update(outcome_id='ESTABLISHMENT', outcome_metric='plants_per_seed',
                       unit_reported='proportion', unit_standard='proportion', mean_value='0.6')
        for row in data[1]:
            row.update(definition_id='plants_per_seed', uncertainty_unit='proportion')
        for row in data[2]:
            if row['field'] == 'definition_id':
                row.update(normalized_value='plants_per_seed', reported_value='plants_per_seed',
                           definition='plants established / seeds planted')
        before = json.dumps(data, sort_keys=True)
        for api in (builder.build_pairs, builder.prepare_inputs, builder.pairing_exclusions):
            for supplied in ({}, {'result_type_rows': None}):
                with self.subTest(api=api.__name__, explicit_none=bool(supplied)):
                    with self.assertRaisesRegex(ValueError, 'required.*implicit mean classification is disabled'):
                        api(*data, **supplied)
        self.assertEqual(json.dumps(data, sort_keys=True), before)

    def test_classified_means_still_use_exact_reviewed_pairing(self):
        data = fixture()
        rows, _ = builder.build_pairs(*data, [], mean_result_types(data[0]))
        self.assertEqual(rows[0]['pairing_status'], 'matched')
        self.assertEqual(rows[0]['analysis_readiness'], 'not_ready')
        types = mean_result_types(data[0]); types[0]['review_status'] = 'pending'
        rows, _ = builder.build_pairs(*data, [], types)
        self.assert_unselected(rows)

    def test_new_cli_requires_result_type_sidecar_before_creating_output(self):
        with temporary_directory() as tmp:
            src, dest = Path(tmp) / 'input', Path(tmp) / 'output'
            export_fixture(src, fixture())
            (src / 'observation_result_types.csv').unlink()
            with self.assertRaises(FileNotFoundError): builder.run(src, dest)
            self.assertFalse(dest.exists())

    def test_scope_observations_resolve_fk_without_fabricated_treatment_arms(self):
        data = scope_fixture()
        indexes, by_arm = builder.prepare_inputs(*classified_data(data))
        self.assertEqual(set(indexes['treatment_arms']), {'T1', 'C1'})
        self.assertEqual(set(indexes['arm_scopes']), {'P1-SCOPE-1', 'P1-SCOPE-2'})
        for items in by_arm.values():
            self.assertNotIn('observation arm relationship invalid', items[0]['reasons'])
            self.assertEqual(items[0]['values'], {})
        rows, audit = self.pair(data)
        self.assertEqual((rows, audit), ([], []))
        exclusions = builder.pairing_exclusions(*classified_data(data))
        self.assertEqual({r['arm_observation_id'] for r in exclusions}, {'OT1', 'OC1'})
        self.assertTrue(all(r['pairing_status'] == 'excluded_aggregate_scope' for r in exclusions))
        self.assertEqual(json.loads(exclusions[0]['comparison_ids']), [])
        provenance = json.loads(exclusions[0]['scope_provenance_json'])
        self.assertEqual(provenance['dependency_group_id'], 'DG1')
        self.assertEqual(json.loads(provenance['averaged_over_factors']), ['measurement_year'])

    def test_scope_comparison_never_selects_or_cross_pairs_seasons(self):
        data = scope_fixture()
        for right in ('P1-SCOPE-2', 'C1'):
            with self.subTest(control=right):
                data[0]['comparisons'] = [dict(fixture()[0]['comparisons'][0],
                                             treatment_arm_id='P1-SCOPE-1', control_arm_id=right)]
                rows, audits = self.pair(data)
                self.assertEqual(rows[0]['pairing_status'], 'excluded_aggregate_scope')
                self.assert_unselected(rows)
                self.assertEqual(json.loads(audits[0]['treatment_candidate_ids']), ['OT1'])
        data[0]['arm_observations'][0]['season_label'] = '1991-1992 winter season'
        data[0]['arm_observations'][1]['season_label'] = '1992 summer'
        rows, _ = self.pair(data)
        self.assert_unselected(rows)

    def test_aggregate_values_on_real_arm_do_not_escape_scope_exclusion(self):
        for level in sorted(builder.SCOPE_STATISTIC_LEVELS):
            with self.subTest(level=level):
                data = fixture()
                for ev in data[1]:
                    ev['statistic_level'] = level
                rows, _ = self.pair(data)
                self.assertFalse(any(r['pairing_status'] == 'matched' for r in rows))
                self.assert_unselected(rows)
                exclusions = builder.pairing_exclusions(*classified_data(data))
                self.assertEqual(len(exclusions), 2)
                self.assertTrue(all('explicit arm_scopes reference' in r['reason'] for r in exclusions))

    def test_scope_membership_rejects_alias_collision_nested_and_cross_experiment(self):
        for case in ('collision', 'unknown', 'nested', 'different_experiment', 'duplicate', 'malformed', 'empty', 'object'):
            with self.subTest(case=case):
                data = scope_fixture()
                if case == 'collision':
                    data[3][0]['scope_id'] = 'T1'
                elif case == 'unknown':
                    data[3][0]['member_arm_ids'] = '["UNREPORTED_COMBINATION"]'
                elif case == 'nested':
                    data[3][0]['member_arm_ids'] = '["P1-SCOPE-2"]'
                elif case == 'different_experiment':
                    data[0]['treatment_arms'][0]['experiment_id'] = 'OTHER_EXPERIMENT'
                elif case == 'duplicate':
                    data[3][0]['member_arm_ids'] = '["T1", "T1"]'
                elif case == 'malformed':
                    data[3][0]['member_arm_ids'] = 'T1;C1'
                elif case == 'empty':
                    data[3][0]['averaged_over_factors'] = '[]'
                elif case == 'object':
                    data[3][0]['averaged_over_factors'] = '{"year": "1991-1995"}'
                with self.assertRaises(ValueError):
                    self.pair(data)

    def test_scope_evidence_level_and_dependency_mismatch_is_explicit(self):
        data = scope_fixture()
        data[1][0].update(statistic_level='arm_mean', dependency_group_id='OTHER_GROUP')
        exclusions = builder.pairing_exclusions(*classified_data(data))
        row = next(row for row in exclusions if row['arm_observation_id'] == 'OT1')
        self.assertIn('scope/evidence statistic_level mismatch', row['reason'])
        self.assertIn('scope/evidence dependency_group_id mismatch', row['reason'])

    def test_scope_observation_in_wrong_experiment_is_not_accepted(self):
        data = scope_fixture()
        data[0]['arm_observations'][0]['experiment_id'] = 'E2'
        exclusions = builder.pairing_exclusions(*classified_data(data))
        row = next(row for row in exclusions if row['arm_observation_id'] == 'OT1')
        self.assertIn('observation arm relationship invalid', row['reason'])

    def test_run_exports_scope_exclusions_and_preserves_all_source_bytes(self):
        with temporary_directory() as tmp:
            src, dest = Path(tmp) / 'input', Path(tmp) / 'output'
            export_fixture(src, scope_fixture())
            before = {p.name: p.read_bytes() for p in src.iterdir()}
            summary = builder.run(src, dest)
            self.assertEqual(summary['scope_count'], 2)
            self.assertEqual(summary['aggregate_observation_exclusions'], 2)
            self.assertEqual(summary['observation_rows'], 0)
            self.assertEqual(len(builder.read_csv(dest / 'pairing_exclusions.csv')), 2)
            self.assertEqual({p.name: p.read_bytes() for p in src.iterdir()}, before)
            with self.assertRaises(FileExistsError):
                builder.run(src, dest)


if __name__ == '__main__':
    unittest.main()
