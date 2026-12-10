"""Synthetic regression cases: no research inputs or effect estimation are run."""
from __future__ import annotations

from contextlib import contextmanager
import csv
import importlib.util
import json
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
    parent = (PACKAGE / 'tests').resolve()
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
                   unit_reported='Mg/ha', unit_standard='Mg/ha', unit_conversion_factor='1', mean_value=mean,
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
    tables, evidence, metadata = data
    directory.mkdir()
    for name, rows in [*tables.items(), ('observation_evidence', evidence), ('metadata_evidence', metadata)]:
        fields = list(dict.fromkeys(k for row in rows for k in row))
        with (directory / f'{name}.csv').open('w', encoding='utf-8-sig', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)


class PairingTests(unittest.TestCase):
    def pair(self, data=None):
        return builder.build_pairs(*(data or fixture()))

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
        rows, _ = builder.build_pairs(data[0], data[1])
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
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001', mean_value='10000', uncertainty_value='500')
            ev['uncertainty_unit'] = 'kg/ha'
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_mean'], 10)
        self.assertEqual(rows[0]['treatment_uncertainty_value'], .5)
        self.assertEqual(rows[0]['treatment_sd_derived'], 1)

    def test_variance_scales_by_squared_factor(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001', mean_value='10000',
                       uncertainty_value='250000', uncertainty_type='VARIANCE')
            ev['uncertainty_unit'] = '(kg/ha)^2'
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_uncertainty_value'], .25)
        self.assertEqual(rows[0]['treatment_sd_derived'], .5)

    def test_standard_values_are_not_scaled_twice(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001')
            ev.update(value_scale='standard', uncertainty_scale='standard')
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]['treatment_mean'], 10)
        self.assertEqual(rows[0]['treatment_uncertainty_value'], .5)

    def test_mean_and_uncertainty_can_have_different_explicit_scales(self):
        data = fixture()
        for row, ev in zip(data[0]['arm_observations'], data[1]):
            row.update(unit_reported='kg/ha', unit_conversion_factor='0.001', uncertainty_value='500')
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
            row.update(mean_value='0', uncertainty_value='0', uncertainty_type='SD')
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
            self.assertEqual({p.name for p in dest.iterdir()}, {'observations.csv', 'pairing_review.csv', 'build_summary.json'})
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


if __name__ == '__main__':
    unittest.main()
