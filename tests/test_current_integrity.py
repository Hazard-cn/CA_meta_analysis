"""Current release contract regressions; synthetic declarations, never papers."""
import json
import unittest

import test_visual_contract as visual_fixtures
from evidence_contract import CHANGE_LOG_MANIFEST_TEMPLATE, SIDECAR_HEADERS
from validate_extraction import validate_paper


class CurrentIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.fx = visual_fixtures.VisualContractTests()
        self.fx.setUp()
        self.paper = self.fx.paper
        self.fx.review(release_version="2.5.0", integrity_contract_version="2.5")
        self.fx.put("change_log", [])
        (self.paper / "change_log_manifest.json").write_text(json.dumps(CHANGE_LOG_MANIFEST_TEMPLATE), encoding="utf-8")

    def tearDown(self):
        self.fx.tearDown()

    def report(self):
        return validate_paper(self.paper)

    def test_full_current_contract_positive_control(self):
        report = self.report()
        self.assertTrue(report["extraction_complete"], report)
        self.assertEqual(report["integrity_contract_version"], "2.5")
        self.assertEqual(report["visual_contract_version"], "1")
        self.assertFalse(report["analysis_ready"])
        self.assertFalse(report["source_accuracy_verified"])

    def test_raw_mismatch_cannot_pass_by_changing_both_numeric_copies(self):
        for name in ("arm_observations", "source_result_ledger"):
            self.fx.edit(name, "value_raw", "23.8")
        self.fx.edit("arm_observations", "mean_value", "23.6")
        self.fx.edit("source_result_ledger", "value_reported", "23.6")
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertTrue(any("raw" in error.lower() for error in report["errors"]), report)

    def test_same_unit_bad_factor_is_rejected_on_standard_scale(self):
        self.fx.edit("arm_observations", "mean_value", "1000")
        self.fx.edit("arm_observations", "unit_conversion_factor", "1000")
        self.fx.edit("observation_evidence", "value_scale", "standard")
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertTrue(any("factor=1" in error for error in report["errors"]), report)

    def test_change_log_manifest_is_required_even_for_empty_initial_log(self):
        manifest = self.paper / "change_log_manifest.json"
        manifest.rename(self.paper / "saved_manifest_for_test.json")
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertTrue(any("change_log_manifest" in error for error in report["errors"]), report)

    def test_removing_review_marker_does_not_downgrade_prepared_task(self):
        self.fx.review(release_version="2.3.1", integrity_contract_version="")
        (self.paper / "task_paths.json").write_text(json.dumps({"release_version": "2.5.0", "integrity_contract_version": "2.5"}), encoding="utf-8")
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertEqual(report["integrity_contract_version"], "2.5")

    def test_same_control_with_two_labels_is_rejected_in_full_validator(self):
        rows = self.fx.rows("comparisons")
        rows.append(dict(rows[0], comparison_id="A9999-CMP2", shared_control_id="A9999-OTHER", multiarm_set_id="A9999-OTHER"))
        self.fx.fx.put("comparisons", rows)
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertTrue(any("conflicting" in error for error in report["errors"]), report)

    def test_nonempty_initial_change_log_cannot_hide_its_baseline(self):
        row = dict.fromkeys(SIDECAR_HEADERS["change_log"], "")
        row.update(source_version="old", table="arm_observations", record_id=self.fx.oid,
                   field="mean_value", old_value="2", new_value="1", source_pdf_page="1",
                   table_figure_id="Figure 1", reason="synthetic change", review_status="reviewed")
        self.fx.put("change_log", [row])
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertTrue(any("initial_extraction requires an empty log" in error for error in report["errors"]), report)
