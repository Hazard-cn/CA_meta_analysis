import importlib.util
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
from path_safety import new_directory
from prepare_pdf import prepare_pdf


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
        self.assertIn("v2.1", (paper / "task_prompt.md").read_text(encoding="utf-8"))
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

    def test_changed_manifest_prompt_or_scope_is_not_trusted(self):
        for target in ("source/render_manifest.json", "task_prompt.md", "paper_review.json"):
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

    def test_prepared_data_cannot_be_silently_overwritten(self):
        batch, _ = runner.prepare_batch(self.source, self.root / "prepared", dpi=72)
        with (batch / "A0011/papers.csv").open("a", encoding="utf-8") as handle:
            handle.write("A0011\n")
        with patch.object(runner.shutil, "which", return_value=sys.executable):
            with self.assertRaises(ValueError):
                runner.execute_batch(batch)
        self.assertFalse((batch / "execution_started.json").exists())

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


if __name__ == "__main__":
    unittest.main()
