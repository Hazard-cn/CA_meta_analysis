"""Synthetic figure precision regressions; no project extraction is executed."""
from contextlib import contextmanager
import copy
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from digitize_from_points import POINT_FIELDS, create_bundle, validate_bundle, compute
from graph_precision import (BOUNDS_INTERPRETATION, compute_precision_records, derive_precision_records,
                             required_flags_for_link, validate_precision_propagation)


@contextmanager
def test_directory():
    parent = Path(os.environ.get('CA_META_TEST_TMP', tempfile.gettempdir())).resolve()
    temp = tempfile.TemporaryDirectory(prefix='graph-precision-', dir=parent)
    try:
        yield Path(temp.name)
    finally:
        if parent not in Path(temp.name).resolve().parents:
            raise RuntimeError('Refusing cleanup outside the chosen test directory')
        temp.cleanup()


def spec():
    return {'paper_id': 'SYNTHETIC', 'source_pdf_sha256': 'synthetic-source-hash', 'panels': [
        {'panel_id': 'F1A', 'width': 200, 'height': 150, 'image': 'panel.png', 'sha256': '',
         'anchors': [{'x': 10, 'y': 110, 'value': 0}, {'x': 190, 'y': 110, 'value': 0}, {'x': 10, 'y': 10, 'value': 100}],
         'pixel_error': 1.5, 'axis_scale': 'linear', 'legend': [{'series_id': 'A'}],
         'crop': 'maize', 'outcome': 'grain_yield', 'unit': 'kg/ha', 'source_pdf_page': 1, 'table_figure_id': 'Fig1A'}]}


def point(reader='reader1', upper='46', status='readable', notes=''):
    return dict(panel_id='F1A', series_id='A', year='1991', reader_id=reader, x='100', mean_y='50',
                upper_y=upper, lower_y='', mean_status='readable', error_status=status, error_bar_type='SD', notes=notes)


def records(first=None, second=None, review=None):
    cal = spec(); key = ('F1A', 'A', '1991')
    first = first or point(); second = second or point('reader2')
    a, b = {key: first}, {key: second}
    return compute_precision_records(compute(cal, a, cal, b), a, cal, b, cal, review)


def bundle(root, first=None, second=None, review=None):
    src = root / 'source'; src.mkdir()
    (src / 'panel.png').write_bytes(b'synthetic fixture image, not research evidence')
    cal = spec(); cal['panels'][0]['sha256'] = hashlib.sha256((src / 'panel.png').read_bytes()).hexdigest()
    for name in ['calibration.json', 'second_calibration.json']:
        (src / name).write_text(json.dumps(cal), encoding='utf-8')
    for name, item in [('first.csv', first or point()), ('second.csv', second or point('reader2'))]:
        with (src / name).open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=POINT_FIELDS); writer.writeheader(); writer.writerow(item)
    review_path = None
    if review is not None:
        review_path = src / 'review.json'; review_path.write_text(json.dumps(review), encoding='utf-8')
    out = root / 'bundle'
    create_bundle(src / 'calibration.json', src / 'first.csv', out, src / 'second.csv', src / 'second_calibration.json', review_path)
    return out


def propagation_rows(folder):
    expected = derive_precision_records(folder)[0]
    with (folder / 'digitized_values.csv').open(encoding='utf-8-sig', newline='') as stream:
        numeric = next(csv.DictReader(stream))
    link = dict(arm_observation_id='AO1', digitization_id='DG1', point_id=expected['point_id'], mean_source='digitized',
                uncertainty_source='digitized' if numeric['sd_value'] else 'unavailable')
    flags = required_flags_for_link(expected, link)
    core = dict(arm_observation_id='AO1', uncertainty_type='SD', uncertainty_value=numeric['sd_value'],
                extraction_notes=' '.join('[' + flag + ']' for flag in flags))
    sidecar = dict(arm_observation_id='AO1', digitization_id='DG1', point_id=expected['point_id'],
                   precision_flags=json.dumps(flags), evidence_reference=expected['evidence_reference'],
                   precision_note=expected['precision_note'], bounds_interpretation=BOUNDS_INTERPRETATION,
                   review_status='reviewed', reviewer='actual-test-reader')
    return core, link, sidecar


class GraphPrecisionTests(unittest.TestCase):
    def test_short_sd_warns_without_changing_accepted_number(self):
        row = records()[0]
        self.assertIn('sd_low_pixel_precision', json.loads(row['precision_flags']))
        self.assertEqual(float(row['sd_relative_span']), 1.5)
        self.assertEqual(row['sd_display'], '4.0')
        self.assertEqual(row['bounds_interpretation'], BOUNDS_INTERPRETATION)

    def test_specific_cap_guide_note_is_retained(self):
        note = 'Cap/stem joins dashed 30% reference; short separately visible cap.'
        row = records(first=point(notes=note))[0]
        self.assertIn('sd_cap_grid_overlap', json.loads(row['precision_flags']))
        self.assertIn('30%', row['precision_note'])
        self.assertIn('raw_points_first.csv#point_id=F1A_A_1991', row['evidence_reference'])

    def test_near_reference_note_and_explicit_tags(self):
        row = records(second=point('reader2', notes='Upper cap is near the dashed 30-percent guide; separate stem inspected. [precision:source_feature_ambiguity]'))[0]
        self.assertTrue({'sd_cap_grid_overlap', 'source_feature_ambiguity'} <= set(json.loads(row['precision_flags'])))

    def test_negated_overlap_and_generic_caption_do_not_invent_overlap(self):
        row = records(first=point(notes='Cap does not overlap grid. Significance letters and grid are not error bars.'))[0]
        self.assertNotIn('sd_cap_grid_overlap', json.loads(row['precision_flags']))

    def test_missing_sd_is_separate_from_low_numeric_precision(self):
        row = records(second=point('reader2', upper='', status='below_resolution'))[0]
        flags = json.loads(row['precision_flags'])
        self.assertIn('sd_unresolved', flags)
        self.assertNotIn('sd_low_pixel_precision', flags)
        self.assertEqual(row['sd_display'], '')

    def test_wide_sd_does_not_need_low_precision_warning(self):
        row = records(point(upper='20'), point('reader2', upper='20'))[0]
        self.assertNotIn('sd_low_pixel_precision', json.loads(row['precision_flags']))

    def test_reviewer_can_add_flag_not_remove_automatic_flag(self):
        review = {'schema_version': '1', 'reviewer': 'reviewer3', 'point_flags': [
            {'point_id': 'F1A_A_1991', 'flags': ['source_feature_ambiguity'], 'evidence_note': 'Upper endpoint obscured by printed letter.'}]}
        row = records(review=review)[0]
        self.assertTrue({'source_feature_ambiguity', 'sd_low_pixel_precision'} <= set(json.loads(row['precision_flags'])))
        self.assertIn('reviewer3', row['precision_note'])
        self.assertIn('precision_review.json', row['evidence_reference'])

    def test_unknown_reviewer_point_and_unknown_flag_rejected(self):
        for pid, flag in [('NO_SUCH_POINT', 'source_feature_ambiguity'), ('F1A_A_1991', 'precision_perfect')]:
            review = {'schema_version': '1', 'reviewer': 'r', 'point_flags': [{'point_id': pid, 'flags': [flag], 'evidence_note': 'Specific note'}]}
            with self.assertRaises(ValueError): records(review=review)

    def test_missing_precision_sidecar_and_generic_core_are_blocked(self):
        with test_directory() as root:
            folder = bundle(root, first=point(notes='Cap overlaps dashed grid guide.'))
            core, link, side = propagation_rows(folder)
            self.assertTrue(validate_precision_propagation(folder, [core], [link], []))
            core['extraction_notes'] = 'Approximate graph value; reviewed.'
            errors = validate_precision_propagation(folder, [core], [link], [side])
            self.assertTrue(any('generic approximate is insufficient' in error for error in errors))

    def test_correct_specific_propagation_passes_and_is_read_only(self):
        with test_directory() as root:
            folder = bundle(root, first=point(notes='Cap overlaps reference guide.'))
            before = {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob('*') if p.is_file()}
            core, link, side = propagation_rows(folder)
            self.assertEqual(validate_precision_propagation(folder, [core], [link], [side]), [])
            after = {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.rglob('*') if p.is_file()}
            self.assertEqual(before, after)

    def test_missing_sd_cannot_be_zero_or_type_none(self):
        with test_directory() as root:
            folder = bundle(root, second=point('reader2', upper='', status='unreadable'))
            core, link, side = propagation_rows(folder)
            self.assertEqual(validate_precision_propagation(folder, [core], [link], [side]), [])
            for uncertainty_type, value in [('none', ''), ('SD', '0'), ('SD', '123')]:
                core.update(uncertainty_type=uncertainty_type, uncertainty_value=value)
                self.assertTrue(any('known unresolved SD' in e for e in validate_precision_propagation(folder, [core], [link], [side])))

    def test_pixel_bounds_labelled_as_CI_and_orphan_link_are_rejected(self):
        with test_directory() as root:
            folder = bundle(root); core, link, side = propagation_rows(folder)
            side['bounds_interpretation'] = '95_percent_confidence_interval'
            self.assertTrue(any('must not be labelled' in e for e in validate_precision_propagation(folder, [core], [link], [side])))
            side['point_id'] = 'unknown'
            self.assertTrue(any('orphan' in e for e in validate_precision_propagation(folder, [core], [link], [side])))

    def test_printed_mean_does_not_inherit_graph_mean_warning(self):
        record = {'precision_flags': json.dumps(['mean_low_pixel_precision', 'sd_low_pixel_precision'])}
        self.assertEqual(required_flags_for_link(record, {'mean_source': 'printed', 'uncertainty_source': 'digitized'}), ['sd_low_pixel_precision'])

    def test_legacy_schema22_bundle_without_precision_file_is_valid(self):
        with test_directory() as root:
            folder = bundle(root)
            manifest = json.loads((folder / 'bundle_manifest.json').read_text(encoding='utf-8'))
            manifest.pop('precision_contract_version')
            manifest['files'] = [row for row in manifest['files'] if row['path'] != 'precision_flags.csv']
            (folder / 'precision_flags.csv').unlink()
            (folder / 'bundle_manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            before = (folder / 'bundle_manifest.json').read_bytes()
            self.assertEqual(validate_bundle(folder), [])
            self.assertTrue(derive_precision_records(folder))
            self.assertFalse((folder / 'precision_flags.csv').exists())
            self.assertEqual(before, (folder / 'bundle_manifest.json').read_bytes())

    def test_precision_file_tamper_fails_even_if_hash_is_refreshed(self):
        with test_directory() as root:
            folder = bundle(root)
            precision = folder / 'precision_flags.csv'
            precision.write_text(precision.read_text(encoding='utf-8').replace('sd_low_pixel_precision', 'source_feature_ambiguity'), encoding='utf-8')
            manifest = json.loads((folder / 'bundle_manifest.json').read_text(encoding='utf-8'))
            for item in manifest['files']:
                if item['path'] == 'precision_flags.csv': item['sha256'] = hashlib.sha256(precision.read_bytes()).hexdigest()
            (folder / 'bundle_manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            self.assertTrue(any('do not reproduce' in e for e in validate_bundle(folder)))

    def test_verified_reuse_requires_complete_provenance_and_current_source_rereview(self):
        with test_directory() as root:
            folder = bundle(root)
            manifest_path = folder / 'bundle_manifest.json'
            original_bytes = manifest_path.read_bytes()
            manifest = json.loads(original_bytes)
            manifest.update(provenance_status='reused_verified_source_digitization',
                            source_generation_id=manifest['generation_id'],
                            source_bundle_manifest_sha256=hashlib.sha256(original_bytes).hexdigest(),
                            requires_source_rereview=True)
            manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
            before = manifest_path.read_bytes()
            self.assertEqual(validate_bundle(folder), [])
            self.assertTrue(derive_precision_records(folder))
            self.assertEqual(before, manifest_path.read_bytes())
            for key, value in [('source_generation_id', ''), ('source_generation_id', '  '),
                               ('source_bundle_manifest_sha256', ''), ('source_bundle_manifest_sha256', 'z' * 64),
                               ('source_bundle_manifest_sha256', None), ('requires_source_rereview', False),
                               ('requires_source_rereview', 'true'), ('requires_source_rereview', 1)]:
                with self.subTest(key=key, value=value):
                    broken = dict(manifest); broken[key] = value
                    manifest_path.write_text(json.dumps(broken), encoding='utf-8')
                    self.assertTrue(any('Reused figure readings require' in e for e in validate_bundle(folder)))
            for key in ['source_generation_id', 'source_bundle_manifest_sha256', 'requires_source_rereview']:
                broken = dict(manifest); del broken[key]
                manifest_path.write_text(json.dumps(broken), encoding='utf-8')
                self.assertTrue(any('Reused figure readings require' in e for e in validate_bundle(folder)))

    def test_new_bundle_without_precision_artifact_is_rejected(self):
        with test_directory() as root:
            folder = bundle(root)
            manifest = json.loads((folder / 'bundle_manifest.json').read_text(encoding='utf-8'))
            manifest['files'] = [row for row in manifest['files'] if row['path'] != 'precision_flags.csv']
            (folder / 'precision_flags.csv').unlink()
            (folder / 'bundle_manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            self.assertTrue(any('requires precision_flags.csv' in e for e in validate_bundle(folder)))

    def test_nonfinite_or_inverted_bounds_fail_closed(self):
        cal = spec(); key = ('F1A', 'A', '1991'); a, b = {key: point()}, {key: point('reader2')}
        for patch in [{'sd_upper_bound': 'NaN'}, {'sd_lower_bound': '999'}]:
            rows = compute(cal, a, cal, b); rows[0].update(patch)
            with self.assertRaises(ValueError): compute_precision_records(rows, a, cal, b, cal)


if __name__ == '__main__':
    unittest.main()
