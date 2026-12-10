"""Exercise the interfaces between completed declarations, merging and pairing."""
import copy
import csv
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))
from evidence_contract import SIDECAR_HEADERS
from merge_validate import merge
from validate_extraction import read_csv, validate_paper
from test_validation import complete_fixture, csv_write

spec = importlib.util.spec_from_file_location("pipeline_pair_builder", PACKAGE / "codebook" / "build_observations_from_arm_observations.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class PipelineTests(unittest.TestCase):
    def test_reviewed_pair_survives_merge_with_provenance_and_no_effect_estimate(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            paper = complete_fixture(base / "papers")
            header, rows, _ = read_csv(paper / "arm_observations.csv")
            control = dict(rows[0], arm_id="A9999-C", arm_observation_id="A9999-O2", mean_value="2", value_raw="2")
            rows.append(control)
            csv_write(paper / "arm_observations.csv", header, rows)
            for table in ("observation_evidence", "metadata_evidence"):
                header, values, _ = read_csv(paper / f"{table}.csv")
                duplicate = []
                for row in values:
                    key = "arm_observation_id" if table == "observation_evidence" else "record_id"
                    if row.get(key) == "A9999-O1":
                        duplicate.append(dict(row, **{key: "A9999-O2"}))
                csv_write(paper / f"{table}.csv", header, values + duplicate)
            header, inventory, _ = read_csv(paper / "source_inventory.csv")
            inventory[0].update(expected_observation_count="2", arm_observation_ids="A9999-O1;A9999-O2")
            csv_write(paper / "source_inventory.csv", header, inventory)
            report = validate_paper(paper)
            self.assertTrue(report["extraction_complete"], report["errors"] + report["blockers"])
            combined = merge(base / "papers", base / "merged", PACKAGE / "codebook")
            self.assertTrue(combined["exported"])
            self.assertFalse(combined["analysis_ready"])
            summary = builder.run(base / "merged", base / "pairs")
            self.assertEqual(summary["pairing_status_counts"], {"matched": 1})
            derived = read_csv(base / "pairs" / "observations.csv")[1][0]
            self.assertEqual(float(derived["control_mean"]), 2)
            self.assertEqual(derived["effect_size_raw"], "")
            self.assertEqual(derived["sampling_variance"], "")
            self.assertEqual(derived["analysis_readiness"], "not_ready")
            self.assertTrue((base / "merged" / "evidence_origins.json").is_file())


if __name__ == "__main__":
    unittest.main()
