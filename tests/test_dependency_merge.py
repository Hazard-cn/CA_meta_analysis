"""Cross-paper dependency regressions using individually valid current fixtures."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

import test_current_integrity as current_fixtures
import test_validation as fixtures
from merge_validate import merge
from validate_extraction import validate_paper

PACKAGE = Path(__file__).resolve().parents[1]


class DependencyMergeTests(unittest.TestCase):
    def setUp(self):
        self.fx = current_fixtures.CurrentIntegrityTests()
        self.fx.setUp()
        self.temp = tempfile.TemporaryDirectory(prefix="dependency_merge_", dir=PACKAGE / "tests")
        self.base = Path(self.temp.name)
        self.inputs = self.base / "papers"
        self.inputs.mkdir()
        self.papers = []
        for pid in ("A9991", "A9992"):
            paper = self.inputs / pid
            shutil.copytree(self.fx.paper, paper)
            for file in paper.rglob("*"):
                if file.is_file() and file.suffix in {".csv", ".json"}:
                    file.write_text(file.read_text(encoding="utf-8-sig").replace(self.fx.paper.name, pid), encoding="utf-8")
            fixtures.modify(paper, "papers", "doi", f"10.9999/synthetic.{pid}")
            fixtures.modify(paper, "comparisons", "shared_control_id", "S_SHARED_ACROSS_PAPERS")
            fixtures.modify(paper, "comparisons", "multiarm_set_id", f"{pid}_MULTI")
            self.papers.append(paper)

    def tearDown(self):
        self.fx.tearDown()
        assert self.base.resolve().is_relative_to((PACKAGE / "tests").resolve())
        self.temp.cleanup()

    def assert_individual_papers_valid(self):
        for paper in self.papers:
            report = validate_paper(paper)
            self.assertTrue(report["extraction_complete"], report)
            self.assertEqual(report["integrity_contract_version"], "2.5")

    def test_cross_paper_shared_control_blocks_complete_merge(self):
        self.assert_individual_papers_valid()
        output = self.base / "merged_default"
        report = merge(self.inputs, output, PACKAGE / "codebook")
        self.assertEqual(report["errors"], [], report)
        self.assertTrue(report["structure_valid"])
        self.assertFalse(report["extraction_complete"])
        self.assertFalse(report["exported"])
        self.assertTrue(any("cross-paper reuse requires source review" in issue for issue in report["blockers"]), report)
        self.assertFalse((output / "arm_observations.csv").exists())

        draft = merge(self.inputs, self.base / "merged_draft", PACKAGE / "codebook", allow_incomplete=True)
        self.assertTrue(draft["exported"], draft)
        self.assertTrue(draft["draft"])
        self.assertFalse(draft["extraction_complete"])
        self.assertFalse(draft["analysis_ready"])
        self.assertTrue(any("cross-paper reuse requires source review" in issue for issue in draft["blockers"]))

    def test_cross_paper_multiarm_collision_is_error_even_for_draft_merge(self):
        for paper in self.papers:
            fixtures.modify(paper, "comparisons", "shared_control_id", f"{paper.name}_SHARED")
            fixtures.modify(paper, "comparisons", "multiarm_set_id", "WRONGLY_SHARED_MULTIARM")
        self.assert_individual_papers_valid()
        output = self.base / "invalid_multiarm"
        report = merge(self.inputs, output, PACKAGE / "codebook", allow_incomplete=True)
        self.assertFalse(report["structure_valid"])
        self.assertFalse(report["exported"])
        self.assertTrue(any("multiarm_set_id" in issue and "crosses paper/experiment" in issue for issue in report["errors"]), report)
        self.assertFalse((output / "arm_observations.csv").exists())


if __name__ == "__main__":
    unittest.main()
