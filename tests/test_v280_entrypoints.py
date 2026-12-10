"""Public API/CLI gates with real temporary files and synthetic observations."""
import copy
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_pairing as pairing
import test_result_contract as source_fixture
from evidence_contract import TABLES
from formula_contract import HEADERS, BINDING_FIELDS, FILE_NAME
from figure_pairing_bridge import current_roots
from merge_validate import merge
from validate_extraction import validate_paper, read_csv

PACKAGE = Path(__file__).resolve().parents[1]


class EntryGateV280Tests(unittest.TestCase):
    def test_new_markers_and_semantic_files_cannot_downgrade_missing_review(self):
        for name in ("task_paths.json", "actual_task_paths.json", "source_context_evidence.json", "management_evidence.json", "outcome_formula_evidence.csv"):
            with self.subTest(name=name), tempfile.TemporaryDirectory(prefix="entry_gate_", dir=PACKAGE / "tests") as temp:
                root = Path(temp)
                folder = root / "source"
                pairing.export_fixture(folder, pairing.fixture())
                if name.endswith(".csv"):
                    (folder / name).write_text(",".join(HEADERS) + "\n", encoding="utf-8")
                else:
                    (folder / name).write_text(json.dumps({"release_version": "2.8.0", "semantic_contract_version": "1"}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "paper_review.json"):
                    pairing.builder.run(folder, root / "out")
                self.assertFalse((root / "out").exists())

    def test_standalone_cannot_use_unverified_footnote_exception(self):
        data = list(pairing.classified_data(pairing.fixture()))
        for row in data[0]["arm_observations"]:
            row.update(value_raw=row["mean_value"] + "a", significance_letter="", row_context="source row", column_context="mean column")
            data[2].append(dict(table="arm_observations", record_id=row["arm_observation_id"], field="significance_letter",
                reported_value="a", normalized_value="", definition=json.dumps({"value_raw": row["value_raw"],
                    "row_context": row["row_context"], "column_context": row["column_context"], "source_quote": "a is a source footnote",
                    "significance_cell_locator": "Table 1 note", "significance_cell_raw": "a", "marker_role": "source_footnote"}),
                source_pdf_page="1", source_locator="Table 1 note", evidence_image="nonexistent.png", reviewer="declared-reviewer", review_status="reviewed"))
        rows, _ = pairing.builder.build_pairs(*data)
        self.assertFalse(any(r["pairing_status"] == "matched" for r in rows))
        self.assertTrue(all(r["treatment_mean"] == "" for r in rows))


class CompleteFormulaEntryV280Tests(unittest.TestCase):
    def setUp(self):
        self.fx = source_fixture.ResultContractTests()
        self.fx.setUp()
        self.paper = self.fx.paper
        self.out_temp = tempfile.TemporaryDirectory(prefix="complete_formula_entry_", dir=PACKAGE / "tests")
        self.out = Path(self.out_temp.name)
        core = self.fx.rows("arm_observations")
        source_oid = core[0]["arm_observation_id"]
        target_oid = "A9999-O2"
        core.append(dict(core[0], arm_observation_id=target_oid, arm_id="A9999-C", value_raw="2", mean_value="2", table_figure_id="Table 2"))
        for row in core:
            row.update(outcome_id="WT06", outcome_domain="water", outcome_name_standard="water_use_efficiency", outcome_name_reported="Irrigation water productivity",
                outcome_metric="ratio", unit_reported="kg m-3", unit_standard="kg m-3", unit_conversion_factor="1", depth_basis="not_applicable",
                measurement_method="grain yield divided by seasonal irrigation water")
        self.fx.put("arm_observations", core)
        evidence = self.fx.rows("observation_evidence")
        evidence.append(dict(evidence[0], arm_observation_id=target_oid, source_locator="PDF 1 Table 2 control"))
        for ev in evidence:
            ev.update(definition_id="irrigation_water_productivity", measurement_basis="grain yield per irrigation water")
        self.fx.put("observation_evidence", evidence)
        inventory = self.fx.rows("source_inventory")
        inventory.append(dict(inventory[0], source_id="SRC_C", table_figure_id="Table 2", arm_observation_ids=target_oid))
        for record in inventory:
            record["outcome_family"] = "WUE"
        self.fx.put("source_inventory", inventory)
        ledger = self.fx.rows("source_result_ledger")
        ledger.append(dict(ledger[0], result_id="R_C", source_id="SRC_C", arm_observation_id=target_oid, treatment_scope_id="A9999-C", value_raw="2", value_reported="2"))
        for record in ledger:
            record.update(unit_reported="kg m-3", denominator="irrigation_water", definition_id="irrigation_water_productivity",
                measurement_basis="grain yield per irrigation water", measurement_method="grain yield divided by seasonal irrigation water")
        self.fx.put("source_result_ledger", ledger)
        types = self.fx.rows("observation_result_types")
        types.append(dict(types[0], arm_observation_id=target_oid))
        for record in types:
            record.update(denominator="irrigation_water", definition="Grain yield divided by seasonal irrigation water")
        self.fx.put("observation_result_types", types)
        metadata = self.fx.rows("metadata_evidence")
        metadata.extend(dict(r, record_id=target_oid) for r in list(metadata) if r["table"] == "arm_observations" and r["record_id"] == source_oid)
        for record in metadata:
            if record["table"] == "arm_observations" and record["field"] == "definition_id":
                record.update(normalized_value="irrigation_water_productivity", reported_value="irrigation_water_productivity", definition="Grain yield divided by seasonal irrigation water")
        self.fx.put("metadata_evidence", metadata)
        review_path = self.paper / "paper_review.json"
        review = json.loads(review_path.read_text())
        review["scope_outcome_families"] = ["WUE"]
        review_path.write_text(json.dumps(review), encoding="utf-8")
        image = self.paper / "source/pages/page_0001.png"
        page_hash = hashlib.sha256(image.read_bytes()).hexdigest()
        render_path = self.paper / "source/render_manifest.json"
        render = json.loads(render_path.read_text())
        render["pages"][0]["image_sha256"] = page_hash
        render_path.write_text(json.dumps(render), encoding="utf-8")
        records = []
        for row in core:
            record = {key: row.get(key, "") for key in BINDING_FIELDS}
            record.update(formula_family="WUE", formula_type="irrigation_water_productivity", numerator="yield", denominator="irrigation_water",
                reference_basis="not_applicable", yield_basis="actual_grain_yield", time_basis="crop_season", formula_reported="grain yield / seasonal irrigation water",
                definition_status="source_resolved_as_reported", pending_reason="", source_pdf_sha256="0" * 64, definition_pdf_page="1",
                source_locator="Methods water productivity", source_quote="Grain yield was divided by seasonal irrigation water.",
                evidence_image="source/pages/page_0001.png", evidence_image_sha256=page_hash, review_status="reviewed", reviewer="synthetic-reader")
            records.append(record)
        self.fx.put("outcome_formula_evidence", records)

    def tearDown(self):
        self.fx.tearDown()
        self.out_temp.cleanup()

    def test_complete_file_validation_merge_freeze_and_public_cli_pair(self):
        source = validate_paper(self.paper)
        self.assertEqual(source["errors"], [], source)
        self.assertEqual(source["blockers"], [], source)
        merged = self.out / "merged"
        report = merge(self.fx.base, merged, PACKAGE / "codebook")
        self.assertTrue(report["exported"], report)
        output = self.out / "pairs"
        process = subprocess.run([sys.executable, str(pairing.SCRIPT), "--input-dir", str(merged), "--output-dir", str(output)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        rows = read_csv(output / "observations.csv")[1]
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["effect_size_raw"], "")
        self.assertEqual(rows[0]["analysis_readiness"], "not_ready")
        self.assertTrue((merged / FILE_NAME).is_file())
        self.assertTrue((merged / "_evidence/A9999" / FILE_NAME).is_file())

    def test_deleting_frozen_new_json_is_rejected(self):
        # Unknown/unconsumed ancillary evidence still belongs to the frozen
        # inventory. Deletion cannot silently alter any delivered provenance.
        for name in ("source_context_evidence.json", "management_evidence.json"):
            with self.subTest(name=name):
                content = {"audit_note": "synthetic inventory preservation test"}
                (self.paper / name).write_text(json.dumps(content), encoding="utf-8")
                frozen = self.out / name.replace(".json", "")
                frozen.mkdir()
                from figure_pairing_bridge import freeze_papers
                freeze_papers([self.paper], frozen)
                target = frozen / "_evidence/A9999" / name
                self.assertTrue(target.is_file())
                target.unlink()
                with self.assertRaisesRegex(ValueError, "Frozen evidence inventory changed"):
                    current_roots(frozen, {"A9999"})
                (self.paper / name).unlink()


if __name__ == "__main__":
    unittest.main()
