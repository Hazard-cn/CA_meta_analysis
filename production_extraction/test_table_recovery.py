import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import text_pipeline as pipeline
from common import save


class TableRouteTests(unittest.TestCase):
    def setUp(self):
        self.original = dict(region_id='left', kind='table', physical_page=2,
                             experiment_ids=[], action='exclude_non_target')
        self.inv = dict(experiments=[dict(experiment_id='exp')], treatment_arms=[],
                        comparisons=[], metric_registry=[dict(metric_id='mass', outcome_domain='Yield')],
                        site_registry=[], stratum_registry=[], assets=[self.original])
        self.source = dict(region_id='right', physical_page=3, kind='table')
        self.bundle = dict(assets=[self.original, self.source], sources=[dict(
            source_id='page', text='Grain yield', physical_page=3, kind='native_pdf_text')])
        self.route = dict(**self.source, action='extract_table', target_outcomes=['Yield'],
                          experiment_ids=['exp'], reported_arm_groups=[])

    def recover(self, response):
        with patch.object(pipeline, 'prepare_table', return_value={}), \
                patch.object(pipeline, 'render_packet', return_value={'rows': []}), \
                patch.object(pipeline, 'preserve_current_study_table_rows'), \
                patch.object(pipeline, 'call', return_value=response) as request:
            pipeline.recover_table_routes(None, 'paper', self.inv, self.bundle)
            return request

    def test_missing_only_and_idempotent(self):
        original = copy.deepcopy(self.original)
        request = self.recover(self.route)
        self.assertEqual(request.call_args.args[4]['asset']['region_id'], self.source['region_id'])
        self.assertEqual(self.inv['assets'], [original, self.route])
        self.assertFalse(pipeline.table_route_errors(self.inv, self.bundle))
        self.assertIn('result_group_coverage_missing', [w['code'] for w in self.inv['inventory_warnings']])
        self.recover(None).assert_not_called()

    def test_reject_wrong_source_or_invalid_registry(self):
        for changes in (dict(region_id='left'), dict(physical_page=7), dict(kind='figure'),
                        dict(action='unresolved'), dict(target_outcomes=['SOC']),
                        dict(reported_arm_groups=[dict(arm_id='absent')])):
            with self.subTest(changes=changes):
                self.recover({**self.route, **changes})
                self.assertEqual(self.inv['assets'], [self.original])
                self.assertEqual(pipeline.table_route_errors(self.inv, self.bundle)[0]['source'], 'right')

    def test_partial_recovery_preserves_other_tables(self):
        other = {**self.source, 'region_id': 'last'}
        self.bundle['assets'].append(other)
        with patch.object(pipeline, 'prepare_table', return_value={}), \
                patch.object(pipeline, 'render_packet', return_value={}), \
                patch.object(pipeline, 'preserve_current_study_table_rows'), \
                patch.object(pipeline, 'call', side_effect=[
                    pipeline.OutputTruncated('length'), {**self.route, 'region_id': 'last'}]):
            pipeline.recover_table_routes(None, 'paper', self.inv, self.bundle)
        self.assertEqual([a['region_id'] for a in self.inv['assets']], ['left', 'last'])
        self.assertEqual([e['source'] for e in pipeline.table_route_errors(self.inv, self.bundle)], ['right'])

    def test_cache_is_checked_even_after_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/'papers'/'sample'
            save(folder/'source_bundle.json', self.bundle)
            save(folder/'inventory_raw.json', self.inv)
            save(folder/'text_done.json', {'status': 'complete'})
            self.assertTrue(pipeline.cached_table_gaps(folder))
            self.inv['assets'].append(self.route)
            save(folder/'inventory.json', self.inv)
            self.assertFalse(pipeline.cached_table_gaps(folder))
