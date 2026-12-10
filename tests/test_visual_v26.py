"""v2.6 regressions model real pilot failure shapes using synthetic sources.

These tests do not claim that source values have been checked against a paper.
"""
import copy
import json
import unittest

from visual_extraction_contract import validate_visual_contract
import test_visual_contract as fixtures


class VisualV26Tests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.VisualContractTests()
        self.fx.setUp()

    def tearDown(self):
        self.fx.tearDown()

    def validate_visual(self):
        names = ("visual_page_review", "visual_panels", "visual_value_positions",
                 "source_inventory", "source_result_ledger", "observation_evidence")
        sidecars = {name: self.fx.rows(name) for name in names}
        data = {"arm_observations": self.fx.rows("arm_observations")}
        review = json.loads((self.fx.paper / "paper_review.json").read_text())
        errors, blockers, warnings = [], [], []
        result = validate_visual_contract(self.fx.paper, data, sidecars, review, True,
            errors, blockers, warnings, lambda *args: None)
        return errors, blockers, result

    def excluded(self):
        self.fx.edit("source_inventory", "in_scope", "no")
        self.fx.edit("source_inventory", "arm_observation_ids", "")
        self.fx.edit("source_inventory", "notes", "Weather is excluded by this task's outcome scope.")
        self.fx.edit("visual_panels", "coverage_status", "out_of_scope")
        self.fx.edit("visual_panels", "expected_position_count", "unknown")
        self.fx.edit("visual_panels", "outcome_family", "weather")
        self.fx.edit("source_inventory", "outcome_family", "weather")
        self.fx.edit("visual_panels", "notes", "Weather curves inspected but excluded from numerical extraction.")
        self.fx.edit("visual_value_positions", "route", "out_of_scope")
        self.fx.edit("visual_value_positions", "mean_capture", "not_applicable")
        self.fx.edit("visual_value_positions", "mean_result_id", "")
        self.fx.edit("visual_value_positions", "arm_observation_id", "")
        self.fx.edit("visual_value_positions", "measurement_identity", "{}")
        self.fx.edit("visual_value_positions", "identity_evidence", "")
        self.fx.edit("visual_value_positions", "uncertainty_capture", "unavailable")
        self.fx.edit("visual_value_positions", "uncertainty_type", "unclear")
        self.fx.edit("visual_value_positions", "notes", "Weather is outside the declared target outcomes.")
        self.fx.fx.put("source_result_ledger", [])
        self.fx.fx.put("arm_observations", [])
        self.fx.put("observation_evidence", [])

    def pending(self, kind="none"):
        self.fx.generic(kind=kind, unit_unknown=True)
        self.fx.edit("visual_value_positions", "route", "pending")
        self.fx.edit("visual_value_positions", "mean_capture", "unavailable")
        self.fx.edit("visual_value_positions", "mean_result_id", "")
        self.fx.edit("visual_value_positions", "arm_observation_id", "")
        self.fx.edit("visual_value_positions", "candidate_result_ids", '["R1"]')
        self.fx.edit("visual_value_positions", "graph_to_reported_factor", "")
        self.fx.edit("source_result_ledger", "disposition", "pending")
        self.fx.edit("source_result_ledger", "arm_observation_id", "")
        self.fx.edit("source_result_ledger", "value_reported", "")
        self.fx.fx.put("arm_observations", [])
        self.fx.put("observation_evidence", [])

    def test_excluded_weather_needs_no_position_count_identity_or_sd(self):
        self.excluded()
        errors, blockers, result = self.validate_visual()
        self.assertEqual(errors, [])
        self.assertEqual(blockers, [])
        self.assertEqual(result["counts"]["positions"], 1)

    def test_excluded_panel_still_requires_page_registration(self):
        self.excluded()
        self.fx.edit("visual_page_review", "panel_ids", "[]")
        self.assertTrue(any("exactly one page" in x for x in self.validate_visual()[1]))

    def test_excluded_panel_still_requires_matching_source(self):
        self.excluded()
        self.fx.edit("source_inventory", "table_figure_id", "Figure 99")
        self.assertTrue(any("differs from inventory" in x for x in self.validate_visual()[0]))

    def test_excluded_panel_still_requires_position_parent(self):
        self.excluded()
        self.fx.edit("visual_panels", "position_ids", "[]")
        self.assertTrue(any("owning panel" in x for x in self.validate_visual()[0]))

    def test_exclusion_without_inventory_reason_is_not_a_waiver(self):
        self.excluded()
        self.fx.edit("source_inventory", "notes", "")
        blockers = self.validate_visual()[1]
        self.assertTrue(any("exclusion needs" in x for x in blockers))
        self.assertTrue(any("unknown expected_position_count" in x for x in blockers))

    def test_out_of_scope_cannot_override_in_scope_inventory(self):
        self.excluded()
        self.fx.edit("source_inventory", "in_scope", "yes")
        self.assertTrue(any("exclusion needs" in x for x in self.validate_visual()[1]))

    def test_out_of_scope_cannot_hide_conflict(self):
        self.excluded()
        self.fx.edit("visual_value_positions", "route", "conflict")
        self.assertTrue(any("must agree on scope" in x for x in self.validate_visual()[0]))

    def test_out_of_scope_cannot_hide_core_binding(self):
        self.excluded()
        self.fx.edit("source_inventory", "arm_observation_ids", "AO99")
        self.assertTrue(any("cannot bind core" in x for x in self.validate_visual()[0]))

    def test_out_of_scope_cannot_hide_result_candidate(self):
        self.excluded()
        self.fx.edit("visual_value_positions", "candidate_result_ids", '["R1"]')
        self.assertTrue(any("cannot bind results" in x for x in self.validate_visual()[0]))

    def test_out_of_scope_cannot_hide_source_ledger(self):
        ledger = copy.deepcopy(self.fx.rows("source_result_ledger"))
        self.excluded()
        self.fx.fx.put("source_result_ledger", ledger)
        self.assertTrue(any("source-result ledger" in x for x in self.validate_visual()[0]))

    def test_out_of_scope_cannot_hide_captured_uncertainty(self):
        self.excluded()
        self.fx.edit("visual_value_positions", "uncertainty_value_reported", "1")
        self.assertTrue(any("captured numbers" in x for x in self.validate_visual()[0]))

    def test_unresolved_axis_only_candidate_keeps_empty_factor_and_blocker(self):
        self.pending()
        errors, blockers, result = self.validate_visual()
        self.assertEqual(errors, [])
        self.assertTrue(any("axis-only candidate retained" in x for x in blockers))
        self.assertTrue(any("pending mean remains unresolved" in x for x in blockers))
        self.assertEqual(result["generic_observation_ids"], set())

    def test_pending_empty_factor_does_not_skip_point_identity(self):
        self.pending()
        self.fx.edit("visual_value_positions", "context_id", "wrong-context")
        self.assertTrue(any("generic point context_id mismatch" in x for x in self.validate_visual()[0]))

    def test_pending_empty_factor_does_not_skip_source_legend(self):
        self.pending()
        self.fx.edit("visual_panels", "legend_mapping", '{"T":"Wrong treatment"}')
        self.assertTrue(any("source legend differs" in x for x in self.validate_visual()[0]))

    def test_pending_empty_factor_does_not_hide_ledger_number(self):
        self.pending()
        self.fx.edit("source_result_ledger", "value_reported", "40")
        self.assertTrue(any("factor must be finite" in x for x in self.validate_visual()[0]))

    def test_pending_empty_factor_does_not_hide_core_binding(self):
        self.pending()
        self.fx.edit("visual_value_positions", "arm_observation_id", "AO99")
        self.assertTrue(any("factor must be finite" in x for x in self.validate_visual()[0]))

    def test_pending_invalid_factor_is_still_rejected(self):
        self.pending()
        self.fx.edit("visual_value_positions", "graph_to_reported_factor", "unknown")
        self.assertTrue(any("factor must be finite" in x for x in self.validate_visual()[0]))

    def test_confirmed_digitized_import_still_requires_positive_factor(self):
        self.fx.generic(kind="none")
        self.fx.edit("visual_value_positions", "graph_to_reported_factor", "")
        self.assertTrue(any("factor must be finite" in x for x in self.validate_visual()[0]))


if __name__ == "__main__":
    unittest.main()
