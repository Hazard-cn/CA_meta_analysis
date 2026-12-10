from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from plan_figure_extraction import build_work_queue


class VisualQueueTests(unittest.TestCase):
    def row(self, **changes):
        return dict(position_id='P1', panel_id='F1', series_id='NT', context_id='surface',
                    route='graph_only', mean_capture='printed', uncertainty_capture='unavailable', **changes)

    def test_printed_mean_survives_unknown_uncertainty(self):
        queued = build_work_queue([self.row()])[0]
        self.assertEqual(queued['mean_action'], 'transcribe_and_verify_figure_label')
        self.assertEqual(queued['uncertainty_action'], 'retain_unknown_or_unreadable_error')

    def test_conflict_is_not_replaced_by_easier_printed_value(self):
        source=self.row();source['route']='conflict'
        queued=build_work_queue([source])[0]
        self.assertEqual(queued['mean_action'], 'retain_conflict_for_review')
        self.assertEqual(source['route'], 'conflict')

    def test_direct_text_links_do_not_create_new_core_records(self):
        source=self.row();source.update(route='text_table_direct',arm_observation_id='AO1')
        queued=build_work_queue([source])[0]
        self.assertEqual(queued['mean_action'], 'verify_and_link_text_table')
        self.assertEqual(queued['arm_observation_id'], 'AO1')

    def test_empty_mean_needs_coordinates_never_becomes_zero(self):
        source=self.row();source['mean_capture']='unavailable'
        queued=build_work_queue([source])[0]
        self.assertEqual(queued['mean_action'], 'inspect_and_digitize_coordinates')
        self.assertNotIn('mean_value', queued)

    def test_duplicate_position_and_unknown_route_rejected(self):
        with self.assertRaises(ValueError):build_work_queue([self.row(),self.row()])
        source=self.row();source['route']='all_complete'
        with self.assertRaises(ValueError):build_work_queue([source])


if __name__ == '__main__':unittest.main()
