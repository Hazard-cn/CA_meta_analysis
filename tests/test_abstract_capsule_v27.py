"""Portable teacher-scope regressions; fixtures are not scientific evidence."""
import json
import csv
from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_abstract_scope_v27 as scope_fixtures
from abstract_scope import (CAPSULE_DIR, AbstractScopeError, freeze_abstract_capsule,
                            sha256, validate_abstract_output)
from evidence_contract import SCHEMA_VERSION
from figure_pairing_bridge import freeze_papers
from prepare_revision import prepare_revision
from revalidate_delivery import revalidate
from validate_extraction import validate_paper


class PortableAbstractTests(unittest.TestCase):
    def setUp(self):
        self.fixture = scope_fixtures.AbstractScopeTests()
        self.fixture.setUp()
        self.root = self.fixture.root

    def tearDown(self):
        self.fixture.tearDown()

    def source(self, pending=False):
        source = self.fixture.complete_output(pending=pending)
        batch_path = source.parent / "batch_preparation.json"
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
        batch["schema_version"] = SCHEMA_VERSION
        batch["papers"][0]["folder"] = source.name
        batch_path.write_text(json.dumps(batch), encoding="utf-8")
        render_path = source / "source/render_manifest.json"
        render = json.loads(render_path.read_text(encoding="utf-8"))
        render["pages"][0]["image_sha256"] = sha256(source / "source/pages/page_0001.png")
        render_path.write_text(json.dumps(render), encoding="utf-8")
        return source

    def copied(self, pending=False):
        source = self.source(pending)
        target = self.root / "copied" / source.name
        shutil.copytree(source, target)
        freeze_abstract_capsule(source, target)
        return source, target

    def test_confirmed_single_paper_copy_stays_complete(self):
        source, target = self.copied()
        result = validate_paper(target)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["blockers"], [])
        self.assertTrue(result["extraction_complete"])
        self.assertEqual((source / "abstract_scope_decision.json").read_bytes(),
                         (target / "abstract_scope_decision.json").read_bytes())

    def test_pending_single_paper_copy_stays_pending(self):
        _, target = self.copied(pending=True)
        result = validate_paper(target)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["blockers"]), 1)
        self.assertIn("pending_definition", result["blockers"][0])

    def test_copy_survives_original_manifest_and_pdf_unavailable(self):
        _, target = self.copied(pending=True)
        self.fixture.evidence.rename(self.root / "old_evidence_unavailable")
        self.fixture.pdf.rename(self.root / "old_pdf_unavailable")
        result = validate_abstract_output(target)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["pending_families"], ["Yield"])

    def test_capsule_can_be_copied_again_without_path_rewrites(self):
        _, target = self.copied(pending=True)
        second = self.root / "second_copy" / target.name
        shutil.copytree(target, second)
        freeze_abstract_capsule(target, second)
        self.assertEqual(validate_abstract_output(second)["pending_families"], ["Yield"])

    def test_changed_local_pdf_rejected(self):
        _, target = self.copied()
        (target / CAPSULE_DIR / "source.pdf").write_bytes(b"changed source")
        self.assertTrue(validate_abstract_output(target)["errors"])

    def test_changed_derived_pending_rejected_even_after_capsule_rehash(self):
        _, target = self.copied(pending=True)
        capsule = target / CAPSULE_DIR
        path = capsule / "paper_manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["papers"][0]["pending_families"] = []
        path.write_text(json.dumps(manifest), encoding="utf-8")
        anchor = capsule / "capsule_manifest.json"
        meta = json.loads(anchor.read_text(encoding="utf-8"))
        meta["files_sha256"]["paper_manifest.json"] = sha256(path)
        anchor.write_text(json.dumps(meta), encoding="utf-8")
        self.assertTrue(any("controlled" in e for e in validate_abstract_output(target)["errors"]))

    def test_missing_root_decision_cannot_use_capsule_to_downgrade(self):
        _, target = self.copied()
        (target / "abstract_scope_decision.json").rename(target / "old_decision.json")
        self.assertTrue(validate_abstract_output(target)["errors"])

    def test_missing_capsule_cannot_become_legacy(self):
        _, target = self.copied()
        (target / CAPSULE_DIR).rename(target / "old_capsule")
        self.assertTrue(validate_abstract_output(target)["errors"])

    def test_original_batch_precedence_rejects_bad_record_despite_capsule(self):
        source, target = self.copied()
        batch = json.loads((source.parent / "batch_preparation.json").read_text(encoding="utf-8"))
        batch["papers"][0]["abstract_scope_contract_version"] = "0"
        (target.parent / "batch_preparation.json").write_text(json.dumps(batch), encoding="utf-8")
        self.assertTrue(validate_abstract_output(target)["errors"])

    def test_freeze_papers_preserves_pending_and_inventory_includes_capsule(self):
        source = self.source(pending=True)
        output = self.root / "merged"
        output.mkdir()
        frozen = freeze_papers([source], output)
        self.assertTrue(any(f["path"] == CAPSULE_DIR + "/capsule_manifest.json"
                            for f in frozen["papers"][0]["files"]))
        result = validate_abstract_output(output / "_evidence" / source.name)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["pending_families"], ["Yield"])

    def test_prepare_revision_archives_task_without_losing_pending_scope(self):
        source = self.source(pending=True)
        target = self.root / "revision" / source.name
        prepare_revision(source, target, "synthetic teacher source")
        self.assertFalse((target / "task_paths.json").exists())
        result = validate_abstract_output(target)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["pending_families"], ["Yield"])

    def test_revalidate_delivery_preserves_abstract_pending_in_frozen_merge(self):
        source = self.source(pending=True)
        # The pairing API requires an explicit result classification even for
        # an incomplete fixture. Its missing ledger remains an honest blocker.
        template = Path(__file__).resolve().parents[1] / "templates/observation_result_types.csv"
        with template.open(encoding="utf-8-sig", newline="") as stream:
            fields = next(csv.reader(stream))
        row = dict.fromkeys(fields, "")
        row.update(arm_observation_id="A9999-O1", result_type="mean", approximate="no",
                   definition="Synthetic arm mean", source_locator="PDF 1 Table 1",
                   evidence_image="source/pages/page_0001.png", review_status="reviewed", reviewer="synthetic")
        with (source / "observation_result_types.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fields)
            writer.writeheader(); writer.writerow(row)
        output = self.root / "review_delivery"
        result = revalidate([source], output)
        self.assertTrue(result["structure_valid"])
        self.assertTrue(result["review_delivery_complete"])
        self.assertFalse(result["extraction_complete"])
        frozen = output / "merged_review/_evidence" / source.name
        report = validate_abstract_output(frozen)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["pending_families"], ["Yield"])

    def test_invalid_source_rejected_before_target_created(self):
        source = self.source(pending=True)
        (source / "abstract_scope_decision.json").write_text("{}", encoding="utf-8")
        target = self.root / "revision" / source.name
        with self.assertRaises(ValueError):
            prepare_revision(source, target, "synthetic source")
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
