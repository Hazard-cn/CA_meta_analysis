"""Synthetic revision -> validation -> merge -> figure-pairing integration."""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

import test_figure_pairing_bridge as bridge_fixtures
import test_validation as csv_fixtures
from change_log_contract import CHANGE_LOG_HEADER
from figure_pairing_bridge import current_roots
from merge_validate import merge
from prepare_revision import prepare_revision
from validate_extraction import read_csv, validate_paper

PACKAGE = Path(__file__).resolve().parents[1]
builder = bridge_fixtures.builder


class RevisionMergeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = bridge_fixtures.FigurePairingBridgeTests()
        self.fixture.setUp()
        self.fixture.fixture(kind="SD")
        self.original = self.fixture.paper
        self.revisions = self.fixture.output_base / "revision_inputs"
        self.paper = self.revisions / self.original.name
        self.source_version = "v2.5.0-synthetic-before-correction"
        prior_review = json.loads((self.original / "paper_review.json").read_text(encoding="utf-8"))
        prepare_revision(self.original, self.paper, self.source_version)

        # Simulate an independently reviewed printed control correction. The
        # treatment retains the actual synthetic XY bundle, so the complete
        # bridge runs after merging. No scientific source accuracy is asserted.
        header, rows, _ = read_csv(self.paper / "arm_observations.csv")
        control = next(row for row in rows if row["arm_id"].endswith("-C"))
        self.control_oid = control["arm_observation_id"]
        self.assertEqual(control["mean_value"], "30")
        control.update(mean_value="31", value_raw="31")
        csv_fixtures.csv_write(self.paper / "arm_observations.csv", header, rows)
        header, ledger, _ = read_csv(self.paper / "source_result_ledger.csv")
        for row in ledger:
            if row["arm_observation_id"] == self.control_oid:
                row.update(value_raw="31", value_reported="31")
        csv_fixtures.csv_write(self.paper / "source_result_ledger.csv", header, ledger)
        self.logs = [dict(source_version=self.source_version, table="arm_observations", record_id=self.control_oid,
                          field=field, old_value="30", new_value="31", source_pdf_page="1", table_figure_id="Table 2 control",
                          reason="Synthetic reviewed printed control correction", review_status="reviewed")
                     for field in ("mean_value", "value_raw")]
        csv_fixtures.csv_write(self.paper / "change_log.csv", CHANGE_LOG_HEADER, self.logs)
        # Explicitly simulates completing the source reread after preparation;
        # prepare_revision itself is tested to leave this review pending.
        (self.paper / "paper_review.json").write_text(json.dumps(prior_review), encoding="utf-8")

    def tearDown(self):
        self.fixture.tearDown()

    def merged(self):
        paper_report = validate_paper(self.paper)
        self.assertTrue(paper_report["extraction_complete"], paper_report)
        output = self.fixture.output_base / "revised_merged"
        report = merge(self.revisions, output, PACKAGE / "codebook")
        self.assertTrue(report["exported"], report)
        self.assertTrue(report["extraction_complete"], report)
        self.assertFalse(report["analysis_ready"])
        return output

    def test_revision_baseline_and_log_survive_merge_and_pairing(self):
        output = self.merged()
        self.assertEqual(read_csv(output / "change_log.csv")[1], self.logs)
        refs = json.loads((output / "merged_change_log_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(refs["format"], "merged_source_references_1")
        self.assertFalse(refs["analysis_ready"])
        self.assertEqual(refs["papers"], [{"paper_id": self.paper.name,
            "paper_root": f"_evidence/{self.paper.name}",
            "manifest": f"_evidence/{self.paper.name}/change_log_manifest.json"}])

        roots, _ = current_roots(output, {self.paper.name})
        frozen = roots[self.paper.name]
        self.assertEqual(frozen, output / "_evidence" / self.paper.name)
        manifest = json.loads((output / refs["papers"][0]["manifest"]).read_text(encoding="utf-8"))
        self.assertEqual(manifest["mode"], "revision")
        self.assertEqual(manifest["source_version"], self.source_version)
        entry = manifest["baseline"]["tables"]["arm_observations"]
        baseline = frozen / entry["path"]
        self.assertEqual(hashlib.sha256(baseline.read_bytes()).hexdigest(), entry["sha256"])
        baseline_control = next(r for r in read_csv(baseline)[1] if r["arm_observation_id"] == self.control_oid)
        self.assertEqual(baseline_control["mean_value"], "30")
        current_control = next(r for r in read_csv(frozen / "arm_observations.csv")[1] if r["arm_observation_id"] == self.control_oid)
        self.assertEqual(current_control["mean_value"], "31")
        self.assertTrue(validate_paper(frozen)["extraction_complete"])

        rows, _ = builder.build_pairs(*self.fixture.data(output), source_dir=output)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["control_mean"], 31)
        self.assertEqual(rows[0]["analysis_readiness"], "not_ready")
        self.assertEqual(rows[0]["effect_size_raw"], "")

    def test_tampered_merged_root_log_is_rejected_by_figure_bridge(self):
        output = self.merged()
        header, logs, _ = read_csv(output / "change_log.csv")
        logs[0]["old_value"] = "999"
        csv_fixtures.csv_write(output / "change_log.csv", header, logs)
        with self.assertRaisesRegex(ValueError, "differs from current source evidence: change_log"):
            builder.build_pairs(*self.fixture.data(output), source_dir=output)

    def test_frozen_baseline_tampering_is_rejected_despite_old_pass_report(self):
        output = self.merged()
        baseline = output / "_evidence" / self.paper.name / "baseline" / "arm_observations.csv"
        baseline.write_bytes(baseline.read_bytes() + b"tampered")
        self.assertTrue(json.loads((output / "validation_report.json").read_text(encoding="utf-8"))["extraction_complete"])
        with self.assertRaisesRegex(ValueError, "Frozen evidence file changed: .*baseline/arm_observations.csv"):
            builder.build_pairs(*self.fixture.data(output), source_dir=output)

    def test_unlogged_revision_does_not_export_core_tables(self):
        csv_fixtures.csv_write(self.paper / "change_log.csv", CHANGE_LOG_HEADER, self.logs[:1])
        output = self.fixture.output_base / "invalid_revision_merged"
        report = merge(self.revisions, output, PACKAGE / "codebook", allow_incomplete=True)
        self.assertFalse(report["exported"])
        self.assertTrue(any("value_raw: changed value is missing" in e for e in report["errors"]), report)
        self.assertFalse((output / "arm_observations.csv").exists())


if __name__ == "__main__":
    unittest.main()
