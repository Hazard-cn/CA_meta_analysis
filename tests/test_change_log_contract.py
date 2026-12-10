"""Synthetic correction baseline/revision checks; no project data are changed."""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))
from change_log_contract import CHANGE_LOG_HEADER, INITIAL_CHANGE_LOG_MANIFEST, TABLE_KEYS, snapshot_manifest, validate_change_log
from prepare_revision import prepare_revision


def write_csv(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def correction(table="arm_observations", rid="O1", field="mean_value", old="1", new="2", **kwargs):
    row = dict(source_version="v2.4.0-assignment-001", table=table, record_id=rid, field=field,
               old_value=old, new_value=new, source_pdf_page="2", table_figure_id="Table 1 row T", reason="Source reread", review_status="reviewed")
    row.update(kwargs)
    return row


class ChangeLogContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.folder = self.root / "P1"
        (self.folder / "baseline").mkdir(parents=True)
        self.headers = {}
        self.data = {}
        for table, key in TABLE_KEYS.items():
            with (PACKAGE / "codebook" / f"{table}.csv").open(encoding="utf-8-sig", newline="") as handle:
                self.headers[table] = next(csv.reader(handle))
            row = dict.fromkeys(self.headers[table], "")
            row.update(paper_id="P1")
            row[key] = "P1" if table == "papers" else "O1" if table == "arm_observations" else f"{table}-1"
            if table == "arm_observations":
                row["mean_value"] = "1"
            self.data[table] = [row]
            write_csv(self.folder / f"{table}.csv", self.headers[table], [row])
            write_csv(self.folder / "baseline" / f"{table}.csv", self.headers[table], [row])
        self.manifest = snapshot_manifest(self.folder, "v2.4.0-assignment-001", self.headers)

    def tearDown(self):
        self.temp.cleanup()

    def validate(self, logs=(), manifest=None, required=True):
        return validate_change_log(self.folder, self.data, list(logs), self.manifest if manifest is None else manifest, self.headers, required)

    def test_revision_with_unchanged_data_can_have_empty_log(self):
        self.assertEqual(self.validate()["errors"], [])

    def test_first_value_final_value_and_continuous_chain_pass(self):
        self.data["arm_observations"][0]["mean_value"] = "3"
        logs = [correction(), correction(old="2", new="3")]
        original = copy.deepcopy((self.data, logs, self.manifest))
        result = self.validate(logs)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["blockers"], [])
        self.assertEqual((self.data, logs, self.manifest), original)

    def test_round_trip_correction_is_still_auditable(self):
        self.assertEqual(self.validate([correction(), correction(old="2", new="1")])["errors"], [])

    def test_false_original_value_is_rejected(self):
        self.data["arm_observations"][0]["mean_value"] = "2"
        self.assertTrue(any("old_value" in e for e in self.validate([correction(old="9")])["errors"]))

    def test_broken_multiple_revision_chain_is_rejected(self):
        self.data["arm_observations"][0]["mean_value"] = "3"
        self.assertTrue(any("old_value" in e for e in self.validate([correction(), correction(old="1", new="3")])["errors"]))

    def test_final_value_must_match_current(self):
        self.assertTrue(any("final new_value" in e for e in self.validate([correction()])["errors"]))

    def test_unlogged_correction_is_rejected(self):
        self.data["arm_observations"][0]["mean_value"] = "2"
        self.assertTrue(any("missing from" in e for e in self.validate()["errors"]))

    def test_valid_correction_does_not_hide_another_unlogged_field(self):
        self.data["arm_observations"][0].update(mean_value="2", n="5")
        self.assertTrue(any(".n:" in e for e in self.validate([correction()])["errors"]))

    def test_unknown_table_field_and_record_rejected(self):
        for row in (correction(table="not_core"), correction(field="bogus"), correction(rid="absent")):
            with self.subTest(row=row):
                self.assertTrue(self.validate([row])["errors"])

    def test_equal_values_and_primary_key_edits_rejected(self):
        for row in (correction(new="1"), correction(field="arm_observation_id", old="O1", new="O2")):
            with self.subTest(row=row):
                self.assertTrue(self.validate([row])["errors"])

    def test_metadata_and_source_version_are_required(self):
        for field, value in (("source_version", "wrong"), ("source_pdf_page", "0"), ("table_figure_id", ""), ("reason", ""), ("review_status", "accepted")):
            with self.subTest(field=field):
                self.data["arm_observations"][0]["mean_value"] = "2"
                self.assertTrue(self.validate([correction(**{field: value})])["errors"])

    def test_pending_or_unresolved_correction_blocks_delivery(self):
        self.data["arm_observations"][0]["mean_value"] = "2"
        for status in ("pending", "unresolved"):
            with self.subTest(status=status):
                result = self.validate([correction(review_status=status)])
                self.assertEqual(result["errors"], [])
                self.assertTrue(result["blockers"])

    def test_additions_and_deletions_rejected_even_if_not_logged(self):
        self.data["arm_observations"].append(dict(self.data["arm_observations"][0], arm_observation_id="O2"))
        self.assertTrue(any("unsupported record additions" in e for e in self.validate()["errors"]))
        self.data["arm_observations"] = []
        self.assertTrue(any("unsupported record deletions" in e for e in self.validate()["errors"]))

    def test_snapshot_tampering_is_detected(self):
        path = self.folder / "baseline" / "papers.csv"
        path.write_bytes(path.read_bytes() + b"\n")
        self.assertTrue(any("sha256 mismatch" in e for e in self.validate()["errors"]))

    def test_snapshot_coverage_is_all_five_tables(self):
        del self.manifest["baseline"]["tables"]["papers"]
        self.assertTrue(self.validate()["errors"])

    def test_changed_snapshot_schema_is_rejected_even_with_matching_hash(self):
        path = self.folder / "baseline" / "papers.csv"
        payload = path.read_bytes().replace(b"paper_id,", b"wrong_key,", 1)
        path.write_bytes(payload)
        self.manifest["baseline"]["tables"]["papers"]["sha256"] = hashlib.sha256(payload).hexdigest()
        self.assertTrue(any("canonical core schema" in e for e in self.validate()["errors"]))

    def test_snapshot_reparse_point_is_rejected_before_read(self):
        # A junction and symlink share this guard; this does not require Windows
        # Developer Mode or privileged link creation in the test environment.
        with patch("change_log_contract.is_link_or_junction", side_effect=lambda p: Path(p).name == "baseline"):
            self.assertTrue(any("symlink or junction" in e for e in self.validate()["errors"]))

    def test_snapshot_paths_reject_absolute_traversal_current_and_hardlink(self):
        for value in ("../P1/papers.csv", str(self.folder / "papers.csv"), "papers.csv", "baseline/../papers.csv"):
            with self.subTest(path=value):
                self.manifest["baseline"]["tables"]["papers"]["path"] = value
                self.assertTrue(self.validate()["errors"])
        linked = self.folder / "baseline" / "hardlink.csv"
        os.link(self.folder / "papers.csv", linked)
        self.manifest["baseline"]["tables"]["papers"]["path"] = "baseline/hardlink.csv"
        self.assertTrue(any("hard link" in e for e in self.validate()["errors"]))

    def test_initial_extraction_empty_log_passes_but_correction_does_not(self):
        self.assertEqual(self.validate(manifest=INITIAL_CHANGE_LOG_MANIFEST)["errors"], [])
        self.assertTrue(self.validate([correction()], manifest=INITIAL_CHANGE_LOG_MANIFEST)["errors"])

    def test_missing_manifest_legacy_is_warning_only_when_no_log(self):
        result = validate_change_log(self.folder, self.data, [], None, self.headers, required=False)
        self.assertEqual(result["errors"], [])
        self.assertTrue(result["warnings"])
        self.assertTrue(validate_change_log(self.folder, self.data, [correction()], None, self.headers, required=False)["errors"])
        self.assertTrue(validate_change_log(self.folder, self.data, [], None, self.headers, required=True)["errors"])

    def test_prepare_revision_preserves_source_history_and_rejects_reuse(self):
        write_csv(self.folder / "change_log.csv", CHANGE_LOG_HEADER, [correction()])
        (self.folder / "change_log_manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        (self.folder / "paper_review.json").write_text(json.dumps({"release_version": "2.4.0", "review_status": "reviewed",
            "independent_review_status": "reviewed", "independent_reviewer": "prior-reader", "full_text_crosscheck_complete": True}), encoding="utf-8")
        (self.folder / "task_paths.json").write_text('{"source_directory":"old-batch"}', encoding="utf-8")
        (self.folder / "execution_result.json").write_text('{"status":"complete"}', encoding="utf-8")
        (self.folder / "validation_after_run.json").write_text('{"errors":[]}', encoding="utf-8")
        before = {str(p.relative_to(self.folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.folder.rglob("*") if p.is_file()}
        output = self.root / "new" / "P1"
        result = prepare_revision(self.folder, output, "new-baseline-v2.4.0")
        self.assertFalse(result["analysis_ready"])
        after = {str(p.relative_to(self.folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.folder.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertTrue((output / "revision_history" / "previous_contract_001" / "change_log.csv").is_file())
        history = output / "revision_history" / "previous_contract_001"
        for name in ("paper_review.json", "task_paths.json", "execution_result.json", "validation_after_run.json"):
            self.assertTrue((history / name).is_file())
        self.assertFalse((output / "task_paths.json").exists())
        self.assertFalse((output / "execution_result.json").exists())
        self.assertFalse((output / "validation_after_run.json").exists())
        review = json.loads((output / "paper_review.json").read_text(encoding="utf-8"))
        from evidence_contract import RELEASE_VERSION
        self.assertEqual(review["release_version"], RELEASE_VERSION)
        self.assertEqual(review["integrity_contract_version"], "2.5")
        self.assertEqual(review["review_contract_version"], "2.3")
        self.assertEqual(review["visual_contract_version"], "1")
        self.assertEqual(review["review_status"], "pending")
        self.assertEqual(review["independent_review_status"], "pending")
        self.assertEqual(review["independent_reviewer"], "")
        self.assertFalse(review["full_text_crosscheck_complete"])
        self.assertTrue(review["pending_items"])
        self.assertFalse(json.loads((output / "revision_provenance.json").read_text(encoding="utf-8"))["model_execution_started"])
        manifest = json.loads((output / "change_log_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(validate_change_log(output, self.data, [], manifest, self.headers)["errors"], [])
        self.data["arm_observations"][0]["mean_value"] = "2"
        self.assertTrue(validate_change_log(output, self.data, [], manifest, self.headers)["errors"])
        with self.assertRaises(FileExistsError):
            prepare_revision(self.folder, output, "new-baseline-v2.4.0")

    def test_prepare_revision_rejects_wrong_paper_folder_and_overlap(self):
        with self.assertRaises(ValueError):
            prepare_revision(self.folder, self.root / "wrong", "source-version")
        with self.assertRaises(ValueError):
            prepare_revision(self.folder, self.folder / "P1", "source-version")

    def test_prepare_revision_rejects_nested_reparse_point_before_writing(self):
        output = self.root / "new" / "P1"
        with patch("prepare_revision.is_link_or_junction", side_effect=lambda p: Path(p).name == "baseline"):
            with self.assertRaisesRegex(ValueError, "symlink/junction"):
                prepare_revision(self.folder, output, "source-version")
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
