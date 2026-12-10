"""Independent-reader orchestration tests use explicitly synthetic points."""
import csv
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from test_digitize_xy_points import panel, point, synthetic_png
import digitize_xy_points as xy
import prepare_independent_review as review
from figure_delivery import reading_status
from prepare_pdf import sha256

TEST_ROOT = Path("D:/CA_meta_analysis/reports/extraction_v2_6_0_validation_20261024/delivery_tests")


class ReviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=TEST_ROOT)
        self.root = Path(self.temporary.name)
        (self.root / "pdfs").mkdir()
        self.pdf = self.root / "pdfs/A0001.pdf"
        self.pdf.write_bytes(b"synthetic PDF identity, not an article")
        for name in ("first", "second"):
            source = self.root / name
            (source / "panels").mkdir(parents=True)
            image = source / "panels/source.png"
            image.write_bytes(synthetic_png())
            spec = panel()
            spec["sha256"] = sha256(image)
            (source / "calibration.json").write_text(json.dumps({"paper_id": "A0001", "source_pdf_sha256": sha256(self.pdf), "panels": [spec]}))
            with (source / "points.csv").open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=xy.POINT_FIELDS)
                writer.writeheader()
                writer.writerow(point(reader=name))
            (source / "source_review.md").write_text("Synthetic test: distinct test actors reviewed supplied synthetic image; no real paper claim.")
            record = {"format": "reader_provenance_v1", "reader_id": name, "actor_type": "agent", "actor_id": "synthetic_actor_" + name,
                      "execution_id": "synthetic_execution_" + name, "source_pdf_sha256": sha256(self.pdf),
                      "calibration_sha256": sha256(source / "calibration.json"), "points_sha256": sha256(source / "points.csv"),
                      "source_rereview_complete": True, "independence_mode": "initial_source_read" if name == "first" else "independent_blind_read",
                      "semantic_review_status": "confirmed_against_source",
                      "source_rereview_evidence": {"path": "source_review.md", "sha256": sha256(source / "source_review.md")}}
            (source / "reader.json").write_text(json.dumps(record))
        self.first = self.root / "first_bundle"
        xy.create_bundle(self.root / "first/calibration.json", self.root / "first/points.csv", self.first)

    def tearDown(self):
        self.temporary.cleanup()

    def prepare(self):
        return review.prepare_review(self.first, self.pdf, self.root / "first/reader.json", self.root / "task")

    def accept(self):
        return review.accept_review(self.root / "task", self.root / "second/calibration.json", self.root / "second/points.csv",
                                    self.root / "second/reader.json", self.root / "reviewed")

    def test_task_does_not_reveal_first_coordinates_and_stays_pending(self):
        task = self.prepare()
        self.assertEqual(task["status"], "needs_independent_review")
        cal = json.loads((self.root / "task/reviewer_task/calibration_template.json").read_text())
        self.assertEqual(cal["panels"][0]["anchors"], [])
        with (self.root / "task/reviewer_task/points_template.csv").open() as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual(row["mean_x"], "")
        self.assertEqual(row["reader_id"], "")

    def test_two_documented_readers_recompute_new_bundle_without_claiming_source_accuracy(self):
        before = sha256(self.first / "bundle_manifest.json")
        self.prepare()
        result = self.accept()
        self.assertEqual(result["means_usable"], 1)
        self.assertFalse(result["source_accuracy_verified"])
        self.assertFalse(result["analysis_ready"])
        self.assertEqual(xy.validate_bundle(self.root / "reviewed"), [])
        manifest = json.loads((self.root / "reviewed/bundle_manifest.json").read_text())
        self.assertEqual(reading_status(self.root / "reviewed", manifest)["review_status"], "independent_reading_recorded_source_review_required")
        self.assertEqual(before, sha256(self.first / "bundle_manifest.json"))

    def test_renaming_reader_cannot_hide_same_actor_or_execution(self):
        self.prepare()
        path = self.root / "second/reader.json"
        original = json.loads(path.read_text())
        for key, value in (("actor_id", "synthetic_actor_first"), ("execution_id", "synthetic_execution_first")):
            with self.subTest(key=key):
                path.write_text(json.dumps(dict(original, **{key: value})))
                with self.assertRaisesRegex(ValueError, "distinct actual"):
                    self.accept()
                self.assertFalse((self.root / "reviewed").exists())

    def test_changed_first_read_or_source_task_rejected(self):
        self.prepare()
        (self.root / "task/reviewer_task/source.pdf").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "modified"):
            self.accept()
        self.assertFalse((self.root / "reviewed").exists())

    def test_adding_first_answers_to_blind_input_invalidates_independence(self):
        self.prepare()
        (self.root / "task/reviewer_task/first_answers.csv").write_text("first reader answers deliberately injected")
        with self.assertRaisesRegex(ValueError, "added or missing"):
            self.accept()
        self.assertFalse((self.root / "reviewed").exists())

    def test_deleting_blind_template_or_declaring_duplicate_member_is_rejected(self):
        self.prepare()
        manifest_path = self.root / "task/review_task_manifest.json"
        task = json.loads(manifest_path.read_text())
        task["task_files"].append(task["task_files"][0])
        manifest_path.write_text(json.dumps(task))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.accept()
        task["task_files"].pop()
        manifest_path.write_text(json.dumps(task))
        (self.root / "task/reviewer_task/TASK.md").unlink()
        with self.assertRaisesRegex(ValueError, "added or missing"):
            self.accept()

    def test_output_cannot_be_within_or_ancestor_of_any_frozen_or_reader_input(self):
        self.prepare()
        for target in (self.root / "task/new_bundle", self.first / "new_bundle", self.root / "second/new_bundle",
                       self.root / "second/panels/new_bundle", self.root / "first/new_bundle", self.root):
            with self.subTest(target=str(target)):
                before = {str(p.relative_to(self.root)): sha256(p) for p in self.root.rglob("*") if p.is_file()}
                with self.assertRaisesRegex(ValueError, "重叠"):
                    review.accept_review(self.root / "task", self.root / "second/calibration.json", self.root / "second/points.csv",
                                         self.root / "second/reader.json", target)
                after = {str(p.relative_to(self.root)): sha256(p) for p in self.root.rglob("*") if p.is_file()}
                self.assertEqual(before, after)

    def test_second_read_sibling_to_blind_inputs_remains_supported(self):
        self.prepare()
        second = self.root / "task/second_read"
        shutil.copytree(self.root / "second", second)
        result = review.accept_review(self.root / "task", second / "calibration.json", second / "points.csv",
                                      second / "reader.json", self.root / "reviewed")
        self.assertEqual(result["means_usable"], 1)
        self.assertFalse(result["analysis_ready"])

    def test_unconfirmed_review_or_fabricated_hash_rejected(self):
        self.prepare()
        path = self.root / "second/reader.json"
        original = json.loads(path.read_text())
        for changes in ({"source_rereview_complete": False}, {"points_sha256": "0" * 64}):
            path.write_text(json.dumps(dict(original, **changes)))
            with self.assertRaises(ValueError):
                self.accept()
            self.assertFalse((self.root / "reviewed").exists())

    def test_semantic_disagreement_is_retained_and_never_forced_to_template(self):
        self.prepare()
        path = self.root / "second/reader.json"
        record = json.loads(path.read_text())
        record["semantic_review_status"] = "disagreement"
        record["semantic_disagreement"] = "Synthetic second reader identifies a different legend mapping."
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "needs_semantic_adjudication"):
            self.accept()
        self.assertFalse((self.root / "reviewed").exists())
        self.assertEqual(json.loads(path.read_text())["semantic_review_status"], "disagreement")


if __name__ == "__main__":
    unittest.main()
