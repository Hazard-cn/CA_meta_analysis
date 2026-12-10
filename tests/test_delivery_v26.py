"""Delivery regressions, including copies of the real v2.5 pilot failures."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import figure_delivery as delivery
import run_extraction as runner
from prepare_pdf import sha256

TEST_ROOT = Path("D:/CA_meta_analysis/reports/extraction_v2_6_0_validation_20261024/delivery_tests")
PILOT = Path("D:/CA_meta_analysis/reports/reextraction_v2_5_0_pilot_20261024")


class CollectionTests(unittest.TestCase):
    def setUp(self):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=TEST_ROOT)
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def synthetic_child(self, name="read1", paper_id="A0001", pdf_hash="a" * 64):
        root = self.root / "collection" / name
        root.mkdir(parents=True)
        (root / "points.csv").write_text("synthetic test evidence\n", encoding="utf-8")
        obj = {"schema_version": "2.2", "bundle_format": "bar_sd_v1", "paper_id": paper_id,
               "source_pdf_sha256": pdf_hash, "generation_id": name,
               "provenance_status": "created_for_current_reextraction", "figures": [{"panel_id": "test"}],
               "files": [{"path": "points.csv", "sha256": sha256(root / "points.csv")}], "analysis_ready": False}
        (root / "bundle_manifest.json").write_text(json.dumps(obj), encoding="utf-8")
        return root

    def test_multiple_bundles_are_collection_not_fabricated_independent_xy(self):
        self.synthetic_child("first")
        self.synthetic_child("repeat")
        root, manifest, digest = delivery.ensure_collection(self.root / "collection", "A0001", "a" * 64, runner.read_figure_bundle)
        self.assertEqual(manifest["bundle_format"], "collection_v1")
        self.assertEqual(manifest["review_status"], "needs_independent_review")
        self.assertEqual(len(manifest["members"]), 2)
        self.assertFalse(manifest["analysis_ready"])
        self.assertEqual(runner.read_figure_bundle(root)[2], digest)
        self.assertEqual(delivery.ensure_collection(root, "A0001", "a" * 64, runner.read_figure_bundle)[2], digest)

    def test_wrong_source_or_paper_leaves_no_half_manifest(self):
        for mismatch in ("paper", "pdf"):
            with self.subTest(mismatch=mismatch):
                if (self.root / "collection").exists():
                    self.assertTrue((self.root / "collection").resolve().is_relative_to(TEST_ROOT.resolve()))
                    shutil.rmtree(self.root / "collection")
                self.synthetic_child("first")
                self.synthetic_child("other", paper_id="A9999" if mismatch == "paper" else "A0001",
                                     pdf_hash="b" * 64 if mismatch == "pdf" else "a" * 64)
                with self.assertRaisesRegex(ValueError, "mismatch"):
                    delivery.ensure_collection(self.root / "collection", "A0001", "a" * 64, runner.read_figure_bundle)
                self.assertFalse((self.root / "collection/bundle_manifest.json").exists())

    def test_changed_missing_added_or_renamed_file_is_rejected(self):
        self.synthetic_child()
        root, _, _ = delivery.ensure_collection(self.root / "collection", "A0001", "a" * 64, runner.read_figure_bundle)
        original = (root / "read1/points.csv").read_bytes()
        for action in ("change", "add", "rename", "delete"):
            with self.subTest(action=action):
                path = root / "read1/points.csv"
                if action == "change":
                    path.write_text("tampered")
                elif action == "add":
                    (root / "extra.txt").write_text("new")
                elif action == "rename":
                    path.rename(root / "read1/renamed.csv")
                else:
                    path.unlink()
                with self.assertRaises(ValueError):
                    runner.read_figure_bundle(root)
                (root / "extra.txt").unlink(missing_ok=True)
                (root / "read1/renamed.csv").unlink(missing_ok=True)
                path.write_bytes(original)

    def test_path_traversal_or_link_paths_rejected(self):
        for name in ("../a", "C:/a", "/a", "a\\b", "a/./b", "a//b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                delivery.safe_path(self.root, name)

    def test_atomic_publish_failure_leaves_no_final_or_temporary_file(self):
        with patch.object(delivery.os, "link", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                delivery.atomic_json_new(self.root / "result.json", {"ok": False})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_atomic_publish_never_overwrites_existing_manifest(self):
        path = self.root / "result.json"
        path.write_text("original")
        with self.assertRaises(FileExistsError):
            delivery.atomic_json_new(path, {"changed": True})
        self.assertEqual(path.read_text(), "original")

    @unittest.skipUnless((PILOT / "run_A0025/A0025/figure_bundle").is_dir(), "real pilot inputs not present")
    def test_real_failed_pilot_copies_now_deliver_without_altering_readings(self):
        for paper in ("A0025", "A0535"):
            with self.subTest(paper=paper):
                source = PILOT / ("run_" + paper) / paper / "figure_bundle"
                original = delivery.inventory(source)
                target = self.root / paper
                shutil.copytree(source, target)
                child = next(target.rglob("bundle_manifest.json"))
                pdf_hash = json.loads(child.read_text(encoding="utf-8-sig"))["source_pdf_sha256"]
                _, manifest, _ = delivery.ensure_collection(target, paper, pdf_hash, runner.read_figure_bundle)
                self.assertEqual(len(manifest["members"]), 2)
                self.assertEqual(manifest["review_status"], "needs_independent_review")
                self.assertEqual(original, delivery.inventory(source))
                self.assertEqual(original, delivery.inventory(target))
                self.assertFalse((source / "bundle_manifest.json").exists())
                runner.read_figure_bundle(target)


if __name__ == "__main__":
    unittest.main()
