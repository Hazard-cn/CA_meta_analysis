import importlib.util
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))
import run_extraction as runner
from evidence_contract import RELEASE_VERSION, SCHEMA_VERSION, SIDECAR_HEADERS
from path_safety import new_directory
from prepare_pdf import prepare_pdf, sha256


class DiscoveryTests(unittest.TestCase):
    def test_actual_project_numbered_filenames_and_uppercase_extension(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "1A0011-paper.pdf").touch()
            (root / "A0025-paper.PDF").touch()
            (root / "no-id.pdf").touch()
            found, ignored = runner.discover_pdfs(root)
            self.assertEqual(set(found), {"A0011", "A0025"})
            self.assertEqual(ignored, ["no-id.pdf"])

    def test_duplicate_id_and_missing_requested_paper_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "A0011-a.pdf").touch()
            (root / "A0011-b.pdf").touch()
            with self.assertRaises(ValueError):
                runner.discover_pdfs(root)
            with self.assertRaises(ValueError):
                runner.discover_pdfs(root, ["A0025"])

    def test_output_guards(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(FileExistsError):
                new_directory(root)
            for relative in ("materials/user_provided/new", "data/raw/new"):
                with self.assertRaises(ValueError):
                    new_directory(root / relative)
            with self.assertRaises(ValueError):
                new_directory(root / "inside", inputs=[root])


@unittest.skipUnless(importlib.util.find_spec("fitz"), "PyMuPDF未安装")
class PreparationTests(unittest.TestCase):
    def setUp(self):
        import fitz
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "inputs"
        self.source.mkdir()
        self.pdf = self.source / "1A0011-synthetic.pdf"
        with fitz.open() as doc:
            for number in range(2):
                page = doc.new_page()
                page.insert_text((72, 72), f"Page {number + 1}. Reported yield 23.8")
            doc.save(self.pdf)

    def tearDown(self):
        self.temp.cleanup()

    def test_preparation_renders_every_page_and_keeps_review_pending(self):
        batch, record = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        paper = batch / "A0011"
        manifest = json.loads((paper / "source/render_manifest.json").read_text())
        review = json.loads((paper / "paper_review.json").read_text())
        self.assertEqual(manifest["page_count"], 2)
        self.assertFalse(manifest["visual_review_complete"])
        self.assertFalse(review["inventory_complete"])
        self.assertEqual(review["pdf_page_count"], 2)
        self.assertEqual(review["reviewed_pdf_pages"], [])
        self.assertEqual(review["visual_contract_version"], "1")
        self.assertFalse(review["visual_census_complete"])
        self.assertFalse(review["visual_positions_complete"])
        with (paper / "visual_page_review.csv").open(encoding="utf-8-sig", newline="") as handle:
            page_rows = list(csv.DictReader(handle))
        self.assertEqual([r["source_pdf_page"] for r in page_rows], ["1", "2"])
        self.assertTrue(all(r["review_status"] == "pending" and r["panel_ids"] == "[]" for r in page_rows))
        self.assertIn('"release_version": "' + runner.RELEASE_VERSION + '"',
                      (paper / "task_prompt.md").read_text(encoding="utf-8"))
        from evidence_contract import RELEASE_VERSION
        self.assertEqual(runner.VERSION, RELEASE_VERSION)
        self.assertEqual(json.loads((paper / "change_log_manifest.json").read_text())["mode"], "initial_extraction")
        self.assertEqual(record["release_version"], RELEASE_VERSION)
        self.assertEqual(record["schema_version"], SCHEMA_VERSION)
        self.assertEqual(record["schema_version"], "2.2")
        self.assertEqual(review["schema_version"], "2.2")
        with (paper / "observation_source_links.csv").open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual(list(csv.reader(handle)), [SIDECAR_HEADERS["observation_source_links"]])
        self.assertEqual(record["status"], "prepared_not_extracted")
        runner.verify_prepared(record["papers"][0], paper)
        with self.assertRaises(FileExistsError):
            runner.prepare_batch(self.source, batch)

    def test_modified_render_is_detected(self):
        batch, record = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        paper = batch / "A0011"
        (paper / "source/text/page_0001.txt").write_text("changed")
        with self.assertRaises(ValueError):
            runner.verify_prepared(record["papers"][0], paper)

    def test_outcome_scope_is_frozen_canonical_and_not_removable(self):
        batch, record = runner.prepare_batch(self.source, self.root / "scoped", dpi=72, outcome_scope=["Yield", "CE/SCE"])
        paper = batch / "A0011"
        scope_path = paper / "scope_manifest.json"
        scope = json.loads(scope_path.read_text())
        self.assertEqual(scope["outcome_families"], ["Yield", "CE/SCE/CO2"])
        self.assertEqual(scope["mode"], "listed")
        self.assertEqual(json.loads((paper / "source_scope_decisions.json").read_text())["decisions"], [])
        original = scope_path.read_bytes()
        scope["outcome_families"].append("Runoff")
        scope_path.write_text(json.dumps(scope))
        with self.assertRaisesRegex(ValueError, "范围清单"):
            runner.verify_prepared(record["papers"][0], paper)
        scope_path.write_bytes(original)
        changed = dict(record["papers"][0]); changed.pop("scope_contract_version")
        with self.assertRaisesRegex(ValueError, "范围契约"):
            runner.verify_prepared(changed, paper)

    def test_changed_manifest_prompt_or_scope_is_not_trusted(self):
        for target in ("source/render_manifest.json", "task_prompt.md", "task_paths.json", "paper_review.json"):
            with self.subTest(target=target):
                output = self.root / ("prepared_" + target.replace("/", "_").replace(".", "_"))
                batch, record = runner.prepare_batch(self.source, output, dpi=72)
                paper = batch / "A0011"
                path = paper / target
                if target == "paper_review.json":
                    review = json.loads(path.read_text())
                    review["include_observational"] = True
                    path.write_text(json.dumps(review))
                else:
                    path.write_text("changed")
                with self.assertRaises(ValueError):
                    runner.verify_prepared(record["papers"][0], paper)

    def test_review_cannot_drop_current_contract_to_bypass_new_rules(self):
        batch, record = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        paper = batch / "A0011"
        review_path = paper / "paper_review.json"
        original = json.loads(review_path.read_text(encoding="utf-8"))
        for field in ("release_version", "review_contract_version"):
            review = dict(original)
            review.pop(field)
            review_path.write_text(json.dumps(review), encoding="utf-8")
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "版本契约"):
                runner.verify_prepared(record["papers"][0], paper)

    def test_prepared_data_cannot_be_silently_overwritten(self):
        batch, _ = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        with (batch / "A0011/papers.csv").open("a", encoding="utf-8") as handle:
            handle.write("A0011\n")
        with patch.object(runner.shutil, "which", return_value=sys.executable):
            with self.assertRaises(ValueError):
                runner.execute_batch(batch)
        self.assertFalse((batch / "execution_started.json").exists())

    def test_visual_marker_and_prepopulated_page_review_are_protected(self):
        batch, record = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        paper = batch / "A0011"
        review_path = paper / "paper_review.json"
        original = review_path.read_text(encoding="utf-8")
        review = json.loads(original); review.pop("visual_contract_version")
        review_path.write_text(json.dumps(review), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "图像逐项覆盖契约"):
            runner.verify_prepared(record["papers"][0], paper)
        review_path.write_text(original, encoding="utf-8")
        page_path = paper / "visual_page_review.csv"
        page_path.write_text(page_path.read_text(encoding="utf-8").replace("pending", "reviewed"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "逐页待审清单已改变"):
            runner.verify_prepared(record["papers"][0], paper)

    def test_execution_rejects_missing_old_or_wrong_preparation_release(self):
        batch, record = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        for release in (None, "2.2", "2.3"):
            with self.subTest(release=release):
                changed = dict(record)
                if release is None:
                    changed.pop("release_version")
                else:
                    changed["release_version"] = release
                (batch / "batch_preparation.json").write_text(json.dumps(changed), encoding="utf-8")
                with patch.object(runner.subprocess, "run") as call:
                    with self.assertRaisesRegex(ValueError, "release_version"):
                        runner.execute_batch(batch)
                    call.assert_not_called()
                self.assertFalse((batch / "execution_started.json").exists())
                self.assertFalse((batch / "A0011/codex_stdout.log").exists())

    def test_successful_model_exit_does_not_mean_extraction_complete(self):
        batch, _ = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        fake_result = subprocess.CompletedProcess([], 0)
        with patch.object(runner.shutil, "which", return_value=sys.executable), \
             patch.object(runner.subprocess, "run", return_value=fake_result):
            code = runner.execute_batch(batch)
        report = json.loads((batch / "batch_execution.json").read_text())
        self.assertEqual(code, 2)
        self.assertFalse(report["extraction_complete"])
        self.assertFalse(report["analysis_ready"])
        self.assertNotEqual(report["papers"][0]["status"], "extraction_complete_not_analysis_ready")
        with patch.object(runner.shutil, "which", return_value=sys.executable):
            with self.assertRaises(FileExistsError):
                runner.execute_batch(batch)

    def test_timeout_is_retained_as_timeout(self):
        batch, _ = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        with patch.object(runner.shutil, "which", return_value=sys.executable), \
             patch.object(runner.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 1)):
            self.assertEqual(runner.execute_batch(batch, timeout=1), 2)
        report = json.loads((batch / "batch_execution.json").read_text())
        self.assertEqual(report["papers"][0]["status"], "execution_timeout")

    def test_direct_pdf_prepare_refuses_overwrite(self):
        target = self.root / "pages"
        prepare_pdf(self.pdf, target, dpi=72)
        with self.assertRaises(FileExistsError):
            prepare_pdf(self.pdf, target, dpi=72)

    def make_bundle(self, name="bundle"):
        root = self.root / name
        (root / "readings").mkdir(parents=True)
        artifact = root / "readings/points.csv"
        artifact.write_text("panel_id,pixel_x,pixel_y\npanel1,10,20\n", encoding="utf-8")
        manifest = {"schema_version": "2.2", "paper_id": "A0011",
                    "source_pdf_sha256": sha256(self.pdf), "generation_id": "new_test_digitization",
                    "provenance_status": "created_for_current_reextraction",
                    "files": [{"path": "readings/points.csv", "sha256": sha256(artifact)}],
                    "figures": [{"panel_id": "panel1", "source_pdf_page": 1}]}
        (root / "bundle_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return root, manifest

    def test_figure_bundle_is_frozen_and_does_not_populate_core(self):
        bundle, _ = self.make_bundle()
        original = sha256(bundle / "bundle_manifest.json")
        batch, record = runner.prepare_batch(self.source, self.root / "prepared", dpi=72, figure_bundles=[bundle])
        paper = batch / "A0011"
        frozen = paper / "figure_bundle"
        self.assertEqual(original, sha256(frozen / "bundle_manifest.json"))
        self.assertEqual(original, sha256(bundle / "bundle_manifest.json"))
        self.assertEqual((paper / "arm_observations.csv").read_text().count("\n"), 1)
        self.assertIn("figure_bundle_read_only", (paper / "task_prompt.md").read_text(encoding="utf-8"))
        runner.verify_prepared(record["papers"][0], paper)

    def test_reused_readings_require_explicit_provenance_and_source_rereview(self):
        bundle, manifest = self.make_bundle()
        manifest.update(provenance_status="reused_verified_source_digitization",
                        source_generation_id="earlier_source_reading",
                        source_bundle_manifest_sha256="1" * 64,
                        requires_source_rereview=True)
        manifest_path = bundle / "bundle_manifest.json"
        for field, value in (("source_generation_id", ""),
                             ("source_bundle_manifest_sha256", "invalid"),
                             ("requires_source_rereview", False)):
            invalid = dict(manifest, **{field: value})
            manifest_path.write_text(json.dumps(invalid), encoding="utf-8")
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "复用图形读点"):
                runner.read_figure_bundle(bundle)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        batch, record = runner.prepare_batch(self.source, self.root / "reused", dpi=72,
                                             figure_bundles=[bundle])
        frozen = json.loads((batch / "A0011/figure_bundle/freeze_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(frozen["source_generation_id"], "earlier_source_reading")
        self.assertEqual(record["papers"][0]["figure_bundle"]["provenance_status"],
                         "reused_verified_source_digitization")
        runner.verify_prepared(record["papers"][0], batch / "A0011")

    def test_wrong_pdf_or_paper_bundle_rejected_before_output_creation(self):
        for field, value in (("source_pdf_sha256", "0" * 64), ("paper_id", "A0025"),
                             ("provenance_status", "historical_extraction")):
            with self.subTest(field=field):
                bundle, manifest = self.make_bundle(field)
                manifest[field] = value
                (bundle / "bundle_manifest.json").write_text(json.dumps(manifest))
                output = self.root / (field + "_output")
                with self.assertRaises(ValueError):
                    runner.prepare_batch(self.source, output, dpi=72, figure_bundles=[bundle])
                self.assertFalse(output.exists())

    def test_bundle_traversal_and_duplicate_paths_rejected(self):
        bundle, manifest = self.make_bundle()
        for path in ("../outside.csv", "C:/outside.csv", "/outside.csv", "readings\\points.csv", "./points.csv"):
            with self.subTest(path=path):
                manifest["files"][0]["path"] = path
                (bundle / "bundle_manifest.json").write_text(json.dumps(manifest))
                with self.assertRaises(ValueError):
                    runner.read_figure_bundle(bundle)
        manifest["files"][0]["path"] = "readings/points.csv"
        manifest["files"].append(dict(manifest["files"][0]))
        (bundle / "bundle_manifest.json").write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            runner.read_figure_bundle(bundle)

    def test_bundle_hash_mismatch_rejected(self):
        bundle, _ = self.make_bundle()
        (bundle / "readings/points.csv").write_text("changed")
        with self.assertRaises(ValueError):
            runner.read_figure_bundle(bundle)

    def test_no_preloaded_bundle_may_be_generated_only_during_execution(self):
        import shutil
        batch, record = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        paper = batch / "A0011"
        bundle, _ = self.make_bundle()
        shutil.copytree(bundle, paper / "figure_bundle")
        with self.assertRaises(ValueError):
            runner.verify_prepared(record["papers"][0], paper)
        runner.verify_prepared(record["papers"][0], paper, allow_generated=True)

    def test_bundle_symlink_rejected_where_supported(self):
        bundle, _ = self.make_bundle()
        linked = self.root / "linked_bundle"
        try:
            linked.symlink_to(bundle, target_is_directory=True)
        except OSError:
            self.skipTest("当前主机不允许创建测试符号链接")
        with self.assertRaises(ValueError):
            runner.read_figure_bundle(linked)

    def test_frozen_bundle_edits_additions_and_manifest_changes_detected(self):
        for change in ("data", "extra", "manifest", "freeze"):
            with self.subTest(change=change):
                bundle, _ = self.make_bundle("bundle_" + change)
                batch, record = runner.prepare_batch(self.source, self.root / ("output_" + change), dpi=72, figure_bundles=[bundle])
                paper = batch / "A0011"
                target = {"data": "readings/points.csv", "extra": "extra.csv",
                          "manifest": "bundle_manifest.json", "freeze": "freeze_manifest.json"}[change]
                (paper / "figure_bundle" / target).write_text("changed")
                with self.assertRaises(ValueError):
                    runner.verify_prepared(record["papers"][0], paper)

    def test_bundle_changed_by_model_cannot_finish_successfully(self):
        bundle, _ = self.make_bundle()
        batch, _ = runner.prepare_batch(self.source, self.root / "prepared", dpi=72, figure_bundles=[bundle])
        def fake_model(*args, **kwargs):
            (batch / "A0011/figure_bundle/readings/points.csv").write_text("changed")
            return subprocess.CompletedProcess([], 0)
        with patch.object(runner.shutil, "which", return_value=sys.executable), \
             patch.object(runner.subprocess, "run", side_effect=fake_model):
            self.assertEqual(runner.execute_batch(batch), 2)
        outcome = json.loads((batch / "A0011/execution_result.json").read_text())
        self.assertEqual(outcome["status"], "execution_failed")
        self.assertIn("SHA256", outcome["error"])


if __name__ == "__main__":
    unittest.main()
