"""Exercise the interfaces between completed declarations, merging and pairing."""
import copy
import csv
import importlib.util
import json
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
            review_path = paper / "paper_review.json"
            review = json.loads(review_path.read_text(encoding="utf-8"))
            review.update(release_version="2.3.1", review_contract_version="2.3",
                          source_result_ledger_complete=True, source_result_inventory_complete=True)
            review_path.write_text(json.dumps(review), encoding="utf-8")
            core_header, core_rows, _ = read_csv(paper / "arm_observations.csv")
            evidence = {r["arm_observation_id"]: r for r in read_csv(paper / "observation_evidence.csv")[1]}
            ledger, types = [], []
            for index, core in enumerate(core_rows, 1):
                core["measurement_method"] = "weighed dry grain harvest"
                ev = evidence[core["arm_observation_id"]]
                typed = dict.fromkeys(SIDECAR_HEADERS["observation_result_types"], "")
                typed.update(arm_observation_id=core["arm_observation_id"], result_type="mean", approximate="no",
                             denominator="per hectare of sampled plot", definition="Source-specific dry grain yield measured per hectare.",
                             source_locator="PDF1 Table1 measured yield", evidence_image=ev["evidence_image"],
                             review_status="reviewed", reviewer="synthetic-reviewer")
                result = dict.fromkeys(SIDECAR_HEADERS["source_result_ledger"], "")
                result.update(result_id=f"R{index}", source_id="SRC1", paper_id=paper.name,
                              source_locator=typed["source_locator"], evidence_image=ev["evidence_image"],
                              value_raw=core["value_raw"], value_reported=core["mean_value"], unit_reported=core["unit_reported"],
                              result_type="mean", approximate="no", denominator=typed["denominator"],
                              definition_id=ev["definition_id"], measurement_basis=ev["measurement_basis"],
                              measurement_method=core["measurement_method"], treatment_scope_id=core["arm_id"],
                              time_basis="named harvest season 2020", depth_basis="not_applicable: grain harvest",
                              statistic_level=ev["statistic_level"], disposition="core", arm_observation_id=core["arm_observation_id"],
                              review_status="reviewed", reviewer="synthetic-reviewer")
                types.append(typed)
                ledger.append(result)
            csv_write(paper / "arm_observations.csv", core_header, core_rows)
            for name, values in (("source_result_ledger", ledger), ("observation_result_types", types), ("source_result_relations", [])):
                csv_write(paper / f"{name}.csv", SIDECAR_HEADERS[name], values)
            report = validate_paper(paper)
            self.assertTrue(report["extraction_complete"], report["errors"] + report["blockers"])
            combined = merge(base / "papers", base / "merged", PACKAGE / "codebook")
            self.assertTrue(combined["exported"])
            self.assertFalse(combined["analysis_ready"])
            self.assertEqual(len(read_csv(base / "merged" / "observation_result_types.csv")[1]), 2)
            self.assertEqual(len(read_csv(base / "merged" / "source_result_ledger.csv")[1]), 2)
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
