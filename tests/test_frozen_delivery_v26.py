"""Frozen preparation anchors and unlisted evidence fail closed on replay."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import test_figure_pairing_bridge as source_fixtures
import test_runner as runner_fixtures
import run_extraction as runner
from prepare_pdf import sha256
from revalidate_delivery import frozen_preparation_record, revalidate


class FrozenReplayV26Tests(unittest.TestCase):
    def setUp(self):
        self.fx = source_fixtures.FigurePairingBridgeTests()
        self.fx.setUp()
        self.fx.fixture()
        self.temporary = tempfile.TemporaryDirectory(prefix="ca_frozen_replay_v26_")
        self.root = Path(self.temporary.name)
        self.source = self.root / "prepared" / self.fx.paper.name
        shutil.copytree(self.fx.paper, self.source, ignore=shutil.ignore_patterns("figure_bundle"))
        bundle = runner.read_figure_bundle(self.fx.paper / "figure_bundle")
        self.anchor = runner.freeze_figure_bundle(bundle, self.source)
        self.batch_path = self.source.parent / "batch_preparation.json"
        self.batch_path.write_text(json.dumps({"papers": [{"paper_id": self.source.name,
            "folder": self.source.name, "figure_bundle": self.anchor}]}), encoding="utf-8")

    def tearDown(self):
        self.fx.tearDown()
        self.temporary.cleanup()

    def bytes_at_source(self):
        return {p.relative_to(self.source).as_posix(): p.read_bytes()
                for p in self.source.rglob("*") if p.is_file()}

    def test_valid_frozen_source_revalidates_through_original_preparation_anchor(self):
        before = self.bytes_at_source()
        self.assertEqual(frozen_preparation_record(self.source), self.anchor)
        result = revalidate([self.source], self.root / "review")
        self.assertTrue(result["review_delivery_complete"])
        self.assertTrue(result["structure_valid"])
        self.assertTrue(result["original_inputs_unchanged"])
        self.assertFalse(result["analysis_ready"])
        self.assertEqual(before, self.bytes_at_source())
        copied = self.root / "review/source_copies" / self.source.name / "figure_bundle/freeze_manifest.json"
        self.assertEqual(copied.read_bytes(), (self.source / "figure_bundle/freeze_manifest.json").read_bytes())

    def test_changed_freeze_manifest_cannot_be_reclassified_as_generated_bundle(self):
        freeze = self.source / "figure_bundle/freeze_manifest.json"
        original = json.loads(freeze.read_text())
        original["note"] = "Deliberately changed synthetic frozen metadata"
        freeze.write_text(json.dumps(original), encoding="utf-8")
        # A rewritten task_paths label is not the external preparation anchor.
        (self.source / "task_paths.json").write_text(json.dumps({"figure_bundle": dict(
            self.anchor, freeze_manifest_sha256=sha256(freeze))}), encoding="utf-8")
        before = self.bytes_at_source()
        output = self.root / "tampered_review"
        with self.assertRaisesRegex(ValueError, "冻结图形证据清单已改变"):
            revalidate([self.source], output)
        self.assertEqual(before, self.bytes_at_source())
        self.assertFalse((output / "pairs_review").exists())
        self.assertFalse((output / "revalidation_summary.json").exists())

    def test_missing_external_preparation_anchor_rejected_before_new_output(self):
        self.batch_path.unlink()
        (self.source / "task_paths.json").write_text(json.dumps({"figure_bundle": self.anchor}), encoding="utf-8")
        before = self.bytes_at_source()
        output = self.root / "missing_anchor"
        with self.assertRaisesRegex(ValueError, "original preparation fingerprint"):
            revalidate([self.source], output)
        self.assertFalse(output.exists())
        self.assertEqual(before, self.bytes_at_source())

    def test_preparation_without_bundle_fingerprint_cannot_adopt_frozen_files(self):
        self.batch_path.write_text(json.dumps({"papers": [{"paper_id": self.source.name,
            "folder": self.source.name, "figure_bundle": None}]}), encoding="utf-8")
        output = self.root / "missing_bundle_anchor"
        with self.assertRaisesRegex(ValueError, "original preparation fingerprint"):
            revalidate([self.source], output)
        self.assertFalse(output.exists())

    def test_frozen_copy_cannot_be_imported_as_new_unanchored_bundle(self):
        with self.assertRaisesRegex(ValueError, "原准备清单"):
            runner.read_figure_bundle(self.source / "figure_bundle")
        record = {"paper_id": self.source.name, "pdf_sha256": "0" * 64, "figure_bundle": self.anchor}
        runner.verify_frozen_bundle(record, self.source)


@unittest.skipUnless(importlib.util.find_spec("fitz"), "PyMuPDF unavailable")
class UnlistedBundleEvidenceV26Tests(unittest.TestCase):
    def setUp(self):
        self.fx = runner_fixtures.PreparationTests()
        self.fx.setUp()
        self.bundle, _ = self.fx.make_bundle()

    def tearDown(self):
        self.fx.tearDown()

    def test_single_bundle_extra_evidence_is_rejected_before_preparation_output(self):
        extra = self.bundle / "unlisted_evidence.txt"
        extra.write_text("This supplied evidence must never be silently discarded.", encoding="utf-8")
        output = self.fx.root / "rejected_preparation"
        with self.assertRaisesRegex(ValueError, "实际文件集合"):
            runner.prepare_batch(self.fx.source, output, dpi=72, figure_bundles=[self.bundle])
        self.assertFalse(output.exists())
        self.assertEqual(extra.read_text(encoding="utf-8"), "This supplied evidence must never be silently discarded.")

    def test_file_added_after_initial_read_is_rejected_before_freezing_output(self):
        checked = runner.read_figure_bundle(self.bundle)
        extra = self.bundle / "unlisted_evidence.txt"
        extra.write_bytes(b"evidence added after initial validation")
        paper = self.fx.root / "new_paper"
        paper.mkdir()
        with self.assertRaisesRegex(ValueError, "实际文件集合"):
            runner.freeze_figure_bundle(checked, paper)
        self.assertFalse((paper / "figure_bundle").exists())
        self.assertEqual(extra.read_bytes(), b"evidence added after initial validation")

    def test_ordinary_listed_bundle_freezes_and_checks_successfully(self):
        before = {p.relative_to(self.bundle).as_posix(): p.read_bytes()
                  for p in self.bundle.rglob("*") if p.is_file()}
        batch, preparation = runner.prepare_batch(self.fx.source, self.fx.root / "valid_preparation",
                                                  dpi=72, figure_bundles=[self.bundle])
        record = preparation["papers"][0]
        runner.verify_frozen_bundle(record, batch / "A0011")
        self.assertTrue(record["figure_bundle"]["freeze_manifest_sha256"])
        after = {p.relative_to(self.bundle).as_posix(): p.read_bytes()
                 for p in self.bundle.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
