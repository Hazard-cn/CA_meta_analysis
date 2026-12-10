"""Source extraction is distinct from deferred analytical eligibility.

Synthetic fixtures exercise the consumer boundary. Real source-definition
authority, hashes and record binding are checked by its own contract tests.
"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_figure_pairing_bridge as figure_fixtures
import test_pairing
import test_scope_v26
from test_validation import complete_fixture, modify, read_csv
from validate_extraction import validate_paper


class AnalysisSeparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paper = complete_fixture(self.root)
        self.oid = 'A9999-O1'

    def tearDown(self):
        self.temp.cleanup()

    def approval(self, *, errors=()):
        return dict(active=True, errors=list(errors), blockers=[], pending_families=[],
                    source_definition_review=dict(errors=[], blockers=[],
                        retained_unmapped_observation_ids=[self.oid], analysis_holds=[]))

    def unmapped(self):
        for field in ('outcome_id', 'outcome_domain', 'outcome_name_standard', 'outcome_metric'):
            modify(self.paper, 'arm_observations', field, '')

    def review(self, **changes):
        path = self.paper / 'paper_review.json'
        obj = json.loads(path.read_text())
        obj.update(changes)
        path.write_text(json.dumps(obj), encoding='utf-8')

    def test_bound_unmapped_source_can_complete_extraction_without_mapping(self):
        self.unmapped()
        before = (self.paper / 'arm_observations.csv').read_bytes()
        with patch('abstract_scope.validate_abstract_output', return_value=self.approval()):
            report = validate_paper(self.paper)
        self.assertEqual(report['errors'], [])
        self.assertEqual(report['blockers'], [])
        self.assertTrue(report['extraction_complete'])
        self.assertTrue(report['analysis_holds'])
        self.assertFalse(report['analysis_ready'])
        self.assertEqual((self.paper / 'arm_observations.csv').read_bytes(), before)

    def test_unbound_candidate_keeps_existing_ontology_gate(self):
        self.unmapped()
        report = validate_paper(self.paper)
        self.assertTrue(any('ontology' in item for item in report['blockers']))
        self.assertFalse(report['extraction_complete'])

    def test_invalid_abstract_cannot_authorize_unmapped_fields(self):
        self.unmapped()
        with patch('abstract_scope.validate_abstract_output', return_value=self.approval(errors=['hash mismatch'])):
            report = validate_paper(self.paper)
        self.assertEqual(report['retained_unmapped_observation_ids'], [])
        self.assertTrue(any('ontology' in item for item in report['blockers']))

    def test_unknown_nonempty_ontology_id_not_waived(self):
        modify(self.paper, 'arm_observations', 'outcome_id', 'NOT_IN_ONTOLOGY')
        with patch('abstract_scope.validate_abstract_output', return_value=self.approval()):
            report = validate_paper(self.paper)
        self.assertTrue(any('ontology extension' in item for item in report['blockers']))

    def test_conflicting_known_ontology_not_waived(self):
        modify(self.paper, 'arm_observations', 'outcome_name_standard', 'wfps')
        with patch('abstract_scope.validate_abstract_output', return_value=self.approval()):
            report = validate_paper(self.paper)
        self.assertTrue(any('conflicts with outcome_id' in item for item in report['errors']))

    def test_reported_value_and_name_requirements_not_waived(self):
        self.unmapped()
        modify(self.paper, 'arm_observations', 'value_raw', '')
        modify(self.paper, 'arm_observations', 'outcome_name_reported', '')
        with patch('abstract_scope.validate_abstract_output', return_value=self.approval()):
            report = validate_paper(self.paper)
        self.assertTrue(any('value_raw' in item for item in report['blockers']))
        self.assertTrue(any('outcome_name_reported' in item for item in report['errors']))

    def test_documented_lab_setting_is_analysis_hold_not_missing_source(self):
        modify(self.paper, 'observation_evidence', 'study_setting', 'ex_situ_lab')
        report = validate_paper(self.paper)
        self.assertTrue(report['extraction_complete'], report)
        self.assertTrue(any('ex_situ_lab' in item for item in report['analysis_holds']))

    def test_unclear_or_mixed_setting_still_needs_source_review(self):
        for setting in ('mixed', 'unclear'):
            with self.subTest(setting=setting):
                modify(self.paper, 'observation_evidence', 'study_setting', setting)
                report = validate_paper(self.paper)
                self.assertTrue(any('setting needs' in item for item in report['blockers']))

    def test_analysis_notes_do_not_become_missing_data(self):
        self.review(analysis_policy_notes=['Decide how to model repeated measurements later.'])
        report = validate_paper(self.paper)
        self.assertTrue(report['extraction_complete'])
        self.assertTrue(report['analysis_holds'])

    def test_pending_items_never_cleared_by_word_matching(self):
        self.review(pending_items=['analysis: source measurement identity still unclear'],
                    analysis_policy_notes=['Later model choice.'])
        report = validate_paper(self.paper)
        self.assertIn('paper_review: pending items remain', report['blockers'])

    def test_malformed_analysis_notes_rejected(self):
        self.review(analysis_policy_notes='approved by teacher')
        self.assertTrue(any('analysis_policy_notes' in item for item in validate_paper(self.paper)['errors']))

    def test_merged_report_retains_analysis_holds_separately(self):
        from merge_validate import merge
        from validate_extraction import PACKAGE_DIR
        self.review(analysis_policy_notes=['Later analysis model decision.'])
        with tempfile.TemporaryDirectory() as output_parent:
            result = merge(self.root, Path(output_parent) / 'merged', PACKAGE_DIR / 'codebook')
        self.assertTrue(result['exported'])
        self.assertTrue(result['extraction_complete'])
        self.assertEqual(result['blockers'], [])
        self.assertIn('A9999', result['analysis_holds'])
        self.assertEqual(result['analysis_policy_notes']['A9999'], ['Later analysis model decision.'])
        self.assertFalse(result['analysis_ready'])


class AnalysisPairingTests(unittest.TestCase):
    def setUp(self):
        self.fx = figure_fixtures.FigurePairingBridgeTests()
        self.fx.setUp()
        self.fx.fixture()
        self.fx.fx.review(analysis_policy_notes=['Analysis of source-reported lab result deferred.'])

    def tearDown(self):
        self.fx.tearDown()

    def test_strict_pairing_rejects_analysis_hold(self):
        with self.assertRaisesRegex(ValueError, 'later analysis decisions'):
            test_pairing.builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper)

    def test_review_delivery_retains_values_but_emits_separate_analysis_hold(self):
        output = self.fx.output_base / 'analysis_review'
        summary = test_pairing.builder.run(self.fx.paper, output, review_delivery=True)
        self.assertTrue(summary['extraction_complete'])
        self.assertEqual(summary['pending_paper_ids'], [])
        self.assertEqual(summary['analysis_pending_paper_ids'], [self.fx.paper.name])
        rows = read_csv(output / 'observations.csv')[1]
        self.assertTrue(rows)
        for row in rows:
            for field in ('treatment_mean', 'control_mean', 'treatment_sd_derived', 'sampling_variance'):
                self.assertEqual(row[field], '')
        pending = json.loads((output / 'analysis_pending.json').read_text(encoding='utf-8'))
        self.assertIn(self.fx.paper.name, pending['papers'])
        audit = read_csv(output / 'pairing_review.csv')[1]
        self.assertIn('analysis_pending', audit[0]['reason'])
        self.assertNotIn('source_pending', audit[0]['reason'])
        self.assertIn('"reported_mean": "40"', audit[0]['treatment_provenance_json'])


class AbstractInputCostScopeTests(unittest.TestCase):
    def setUp(self):
        self.fx = test_scope_v26.ScopeV26Tests()
        self.fx.setUp()
        self.fx.write('abstract_scope_decision.json', dict(targets=[dict(family='Cost', source_term='save input costs')]))

    def tearDown(self):
        self.fx.tearDown()

    def frozen(self):
        return patch('abstract_scope.validate_abstract_output', return_value=dict(active=True, errors=[]))

    def test_input_cost_components_cannot_be_silently_excluded(self):
        self.fx.inventory([self.fx.source(outcome_family='Cost_components')])
        with self.frozen():
            self.assertTrue(self.fx.result()['blockers'])

    def test_input_cost_components_can_be_collected_as_reported(self):
        self.fx.inventory([self.fx.source(outcome_family='Cost_components', in_scope='yes', coverage_status='complete')])
        with self.frozen():
            self.fx.assert_clean()

    def test_unverified_local_decision_does_not_activate_new_scope(self):
        self.fx.inventory([self.fx.source(outcome_family='Cost_components', in_scope='yes', coverage_status='complete')])
        with patch('abstract_scope.validate_abstract_output', return_value=dict(active=True, errors=['invalid'])):
            self.assertTrue(self.fx.result()['blockers'])


if __name__ == '__main__':
    unittest.main()
