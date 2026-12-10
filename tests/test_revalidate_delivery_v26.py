"""Evidence-preserving revalidation tests use explicit synthetic source fixtures."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import test_figure_pairing_bridge as fixtures
from revalidate_delivery import revalidate
from source_result_contract import contract_required
from validate_extraction import read_csv, validate_paper


class RevalidateDeliveryV26Tests(unittest.TestCase):
    def setUp(self):
        self.fx = fixtures.FigurePairingBridgeTests()
        self.fx.setUp()
        self.fx.fixture()
        # The public command forbids outputs inside the release package; keep
        # the test destination outside it rather than weakening path safety.
        self.temp = tempfile.TemporaryDirectory(prefix="ca_v26_revalidate_test_")
        self.destination = Path(self.temp.name)

    def tearDown(self):
        self.fx.tearDown()
        self.temp.cleanup()

    def original_bytes(self):
        return {p.relative_to(self.fx.paper).as_posix(): p.read_bytes()
                for p in self.fx.paper.rglob("*") if p.is_file() and "__pycache__" not in p.parts}

    def pending(self):
        self.fx.fx.review(metadata_review_complete=False,
                          pending_items=["Source replication requires further verification."])

    def test_complete_source_replays_to_new_package_without_changing_any_original_byte(self):
        original = self.original_bytes()
        output = self.destination / "complete"
        result = revalidate([self.fx.paper], output)
        self.assertEqual(self.original_bytes(), original)
        self.assertTrue(result["original_inputs_unchanged"])
        self.assertTrue(result["structure_valid"])
        self.assertTrue(result["review_delivery_complete"])
        self.assertTrue(result["extraction_complete"])
        self.assertFalse(result["analysis_ready"])
        self.assertFalse(result["source_accuracy_verified"])
        self.assertFalse(result["new_extraction_performed"])
        self.assertFalse(result["new_independent_source_read_performed"])
        for name, content in original.items():
            self.assertEqual((output / "source_copies" / self.fx.paper.name / name).read_bytes(), content, name)
        rows = read_csv(output / "pairs_review/observations.csv")[1]
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["effect_size_raw"], "")

    def test_pending_source_delivers_review_package_but_never_claims_complete_extraction(self):
        self.pending()
        original = self.original_bytes()
        output = self.destination / "pending"
        result = revalidate([self.fx.paper], output)
        self.assertEqual(self.original_bytes(), original)
        self.assertTrue(result["original_inputs_unchanged"])
        self.assertTrue(result["structure_valid"])
        self.assertTrue(result["review_delivery_complete"])
        self.assertFalse(result["extraction_complete"])
        self.assertFalse(result["analysis_ready"])
        self.assertFalse(result["source_accuracy_verified"])
        self.assertGreater(result["per_paper"][0]["blocker_count"], 0)
        rows = read_csv(output / "pairs_review/observations.csv")[1]
        self.assertTrue(rows)
        for row in rows:
            self.assertNotEqual(row["pairing_status"], "matched")
            self.assertEqual(row["treatment_mean"], "")
            self.assertEqual(row["control_mean"], "")
        pending = json.loads((output / "pairs_review/pending_review.json").read_text(encoding="utf-8"))
        self.assertEqual(pending["papers"][0]["arm_observations"], self.fx.fx.rows("arm_observations"))
        self.assertEqual(pending["papers"][0]["source_result_ledger"], self.fx.fx.rows("source_result_ledger"))
        self.assertFalse(pending["extraction_complete"])

    def test_structural_error_is_reported_without_exporting_pairs(self):
        self.fx.fx.edit("arm_observations", "mean_value", "999")
        original = self.original_bytes()
        output = self.destination / "invalid"
        result = revalidate([self.fx.paper], output)
        self.assertEqual(self.original_bytes(), original)
        self.assertFalse(result["structure_valid"])
        self.assertFalse(result["review_delivery_complete"])
        self.assertGreater(result["per_paper"][0]["error_count"], 0)
        self.assertFalse((output / "pairs_review").exists())
        self.assertTrue((output / "validation" / (self.fx.paper.name + ".json")).is_file())

    def test_existing_output_is_rejected_without_overwrite(self):
        output = self.destination / "existing"
        output.mkdir()
        marker = output / "keep.txt"
        marker.write_bytes(b"original output bytes")
        original = self.original_bytes()
        with self.assertRaises(FileExistsError):
            revalidate([self.fx.paper], output)
        self.assertEqual(marker.read_bytes(), b"original output bytes")
        self.assertEqual(sorted(p.name for p in output.iterdir()), ["keep.txt"])
        self.assertEqual(self.original_bytes(), original)

    def test_duplicate_paper_names_are_rejected_before_output_creation(self):
        second = self.destination / "second_parent" / self.fx.paper.name
        shutil.copytree(self.fx.paper, second)
        output = self.destination / "duplicate"
        with self.assertRaisesRegex(ValueError, "Distinct A####"):
            revalidate([self.fx.paper, second], output)
        self.assertFalse(output.exists())

    def test_release_26_cannot_drop_result_contract_marker(self):
        path = self.fx.paper / "paper_review.json"
        review = json.loads(path.read_text())
        review["release_version"] = "2.6.0"
        review.pop("review_contract_version")
        path.write_text(json.dumps(review))
        self.assertTrue(contract_required(review))
        self.assertTrue(contract_required({}, ({"release_version": "2.6.0"},)))
        report = validate_paper(self.fx.paper)
        self.assertTrue(any("review_contract_version" in issue for issue in report["errors"]), report)
        output = self.destination / "missing_marker"
        result = revalidate([self.fx.paper], output)
        self.assertFalse(result["structure_valid"])
        self.assertFalse(result["review_delivery_complete"])
        self.assertFalse((output / "pairs_review").exists())


if __name__ == "__main__":
    unittest.main()
