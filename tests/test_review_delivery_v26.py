"""Review delivery preserves unfinished evidence without manufacturing pairs."""
import json
import subprocess
import sys
import unittest

import test_figure_pairing_bridge as fixtures
import test_pairing
from validate_extraction import read_csv

builder = test_pairing.builder


class ReviewDeliveryV26Tests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.FigurePairingBridgeTests()
        self.fx.setUp()
        self.fx.fixture()

    def tearDown(self):
        self.fx.tearDown()

    def pending(self):
        self.fx.fx.review(metadata_review_complete=False,
                          pending_items=["Source n requires an independent source review."])

    def assert_no_numbers(self, rows):
        self.assertTrue(rows)
        self.assertFalse(any(row["pairing_status"] == "matched" for row in rows))
        for row in rows:
            for field in ("treatment_mean", "control_mean", "treatment_uncertainty_value",
                          "control_uncertainty_value", "treatment_n", "control_n",
                          "treatment_sd_derived", "control_sd_derived", "effect_size_raw", "sampling_variance"):
                self.assertEqual(row[field], "", (field, row))

    def test_default_strict_still_rejects_pending_source(self):
        self.pending()
        with self.assertRaisesRegex(ValueError, "metadata_review_complete"):
            builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper)

    def test_review_holds_whole_paper_and_retains_both_candidates(self):
        self.pending()
        rows, audit = builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper, review_delivery=True)
        self.assert_no_numbers(rows)
        self.assertIn("source_pending", audit[0]["reason"])
        original = {r["arm_observation_id"] for r in self.fx.data()[0]["arm_observations"]}
        retained = {rid for row in audit for field in ("treatment_candidate_ids", "control_candidate_ids")
                    for rid in json.loads(row[field])}
        self.assertEqual(original, retained)
        self.assertIn('"reported_mean": "40"', audit[0]["treatment_provenance_json"])

    def test_review_outputs_pending_ledger_and_explicit_status_boundaries(self):
        self.pending()
        output = self.fx.output_base / "review_delivery"
        summary = builder.run(self.fx.paper, output, review_delivery=True)
        self.assertTrue(summary["review_delivery_complete"])
        self.assertFalse(summary["extraction_complete"])
        self.assertFalse(summary["analysis_ready"])
        self.assertFalse(summary["source_accuracy_verified"])
        self.assert_no_numbers(read_csv(output / "observations.csv")[1])
        pending = json.loads((output / "pending_review.json").read_text(encoding="utf-8"))
        self.assertEqual(pending["papers"][0]["arm_observations"], self.fx.data()[0]["arm_observations"])
        self.assertEqual(pending["papers"][0]["source_result_ledger"], self.fx.fx.rows("source_result_ledger"))
        validation = json.loads((output / "source_validation.json").read_text(encoding="utf-8"))
        self.assertTrue(validation["papers"][0]["numeric_pairing_held"])
        self.assertTrue(validation["papers"][0]["blockers"])

    def test_review_refuses_in_memory_labels_without_source(self):
        self.pending()
        with self.assertRaisesRegex(ValueError, "requires current source_dir"):
            builder.build_pairs(*self.fx.data(), review_delivery=True)

    def test_review_refuses_structural_numeric_error(self):
        self.pending()
        self.fx.fx.edit("arm_observations", "mean_value", "999")
        with self.assertRaisesRegex(ValueError, "structural source errors"):
            builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper, review_delivery=True)

    def test_review_refuses_in_memory_mutation(self):
        self.pending()
        supplied = self.fx.data()
        supplied[0]["arm_observations"][0]["mean_value"] = "999"
        with self.assertRaisesRegex(ValueError, "differs from current source"):
            builder.build_pairs(*supplied, source_dir=self.fx.paper, review_delivery=True)

    def test_review_refuses_frozen_file_tampering(self):
        self.pending()
        merged = self.fx.merged(allow_incomplete=True)
        source = merged / "_evidence" / self.fx.paper.name / "paper_review.json"
        obj = json.loads(source.read_text())
        obj["metadata_review_complete"] = True
        obj["pending_items"] = []
        source.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ValueError, "Frozen evidence file changed"):
            builder.build_pairs(*self.fx.data(merged), source_dir=merged, review_delivery=True)

    def test_review_refuses_merged_sidecar_tampering(self):
        self.pending()
        merged = self.fx.merged(allow_incomplete=True)
        fixtures.fixtures.modify(merged, "visual_value_positions", "route", "out_of_scope")
        with self.assertRaisesRegex(ValueError, "differs from current source.*visual_value_positions"):
            builder.build_pairs(*self.fx.data(merged), source_dir=merged, review_delivery=True)

    def test_review_refuses_source_page_tampering_despite_pending(self):
        self.pending()
        (self.fx.paper / self.fx.fx.image).write_bytes(b"changed page")
        with self.assertRaisesRegex(ValueError, "rendered source image hash"):
            builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper, review_delivery=True)

    def test_complete_figure_still_uses_existing_strict_bridge(self):
        rows, audit = builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper, review_delivery=True)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_mean"], 40)
        proof = json.loads(audit[0]["treatment_provenance_json"])[0]["figure_pairing_provenance"]
        self.assertTrue(proof["bundle_manifest_sha256"])
        self.assertFalse(proof["analysis_ready"])

    def test_only_existing_strict_mean_only_exception_is_preserved(self):
        self.fx.tearDown()
        self.fx.setUp()
        self.fx.fixture(unreadable=True)
        rows, _ = builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper, review_delivery=True)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_mean"], 40)
        self.assertEqual(rows[0]["treatment_sd_derived"], "")
        self.fx.fx.review(metadata_review_complete=False)
        rows, _ = builder.build_pairs(*self.fx.data(), source_dir=self.fx.paper, review_delivery=True)
        self.assert_no_numbers(rows)

    def test_cli_explicit_review_delivery_exports_pending(self):
        self.pending()
        output = self.fx.output_base / "cli_review_delivery"
        command = [sys.executable, str(test_pairing.SCRIPT), "--input-dir", str(self.fx.paper),
                   "--output-dir", str(output), "--review-delivery"]
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_no_numbers(read_csv(output / "observations.csv")[1])
        self.assertTrue((output / "pending_review.json").is_file())


if __name__ == "__main__":
    unittest.main()
