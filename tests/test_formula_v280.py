"""Real file/CLI regression chains with synthetic observations, never research data.

No validator or evidence function is mocked. These prove contract behavior and
source-file preservation, not the correctness of any published-paper reading.
"""
import copy
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_pairing as fx
from formula_contract import BINDING_FIELDS, HEADERS, FILE_NAME, validate_formula_contract
from figure_pairing_bridge import freeze_papers, current_roots

PACKAGE = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FormulaV280Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="formula_v280_", dir=PACKAGE / "tests")
        self.base = Path(self.tmp.name)
        self.folder = self.base / "A9999"
        self.data = list(fx.classified_data(fx.fixture()))
        tables = self.data[0]
        for rows in tables.values():
            for row in rows:
                row["paper_id"] = "A9999"
        for ev in self.data[1]:
            ev["paper_id"] = "A9999"
        tables["papers"][0]["source_pdf_sha256"] = "0" * 64
        for row in tables["arm_observations"]:
            row.update(outcome_id="WT06", outcome_metric="ratio", outcome_name_reported="Irrigation water productivity",
                source_pdf_page="1", table_figure_id="Table 1", source_row_or_text="source row " + row["arm_id"])
        fx.export_fixture(self.folder, self.data)
        (self.folder / "arm_scopes.csv").write_text(",".join(fx.builder.SCOPE_FIELDS) + "\n", encoding="utf-8")
        (self.folder / "source/pages").mkdir(parents=True)
        self.page = self.folder / "source/pages/page_0001.png"
        self.page.write_bytes(b"synthetic fixture evidence; not a source-audit image")
        (self.folder / "source/render_manifest.json").write_text(json.dumps({"pdf_sha256": "0" * 64,
            "pages": [{"page": 1, "image": "pages/page_0001.png", "image_sha256": digest(self.page)}]}), encoding="utf-8")
        self.records = []
        for row in tables["arm_observations"]:
            record = {k: row.get(k, "") for k in BINDING_FIELDS}
            record.update(formula_family="WUE", formula_type="irrigation_water_productivity",
                numerator="yield", denominator="irrigation_water", reference_basis="not_applicable",
                yield_basis="actual_grain_yield", time_basis="crop_season", formula_reported="grain yield / irrigation water",
                definition_status="source_resolved_as_reported", pending_reason="", source_pdf_sha256="0" * 64,
                definition_pdf_page="1", source_locator="Methods, formula 1", source_quote="Grain yield divided by irrigation water.",
                evidence_image="source/pages/page_0001.png", evidence_image_sha256=digest(self.page),
                review_status="reviewed", reviewer="synthetic-reader")
            self.records.append(record)
        self.write_formula()

    def tearDown(self):
        self.assertTrue(self.base.resolve().is_relative_to((PACKAGE / "tests").resolve()))
        self.tmp.cleanup()

    def write_formula(self):
        with (self.folder / FILE_NAME).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=HEADERS)
            writer.writeheader()
            writer.writerows(self.records)

    def check(self, required=True):
        return validate_formula_contract(self.folder, self.data[0], required=required)

    def pairs(self, source=True):
        if not source:
            return fx.builder.build_pairs(*self.data)
        # Isolate scientific formula matching after real file validation. This
        # deliberately does not impersonate a complete extraction package;
        # public-entrypoint evidence gates have separate complete-file tests.
        checked = self.check()
        if checked["errors"]:
            raise ValueError("; ".join(checked["errors"]))
        indexes, _ = fx.builder.prepare_inputs(*self.data)
        indexes["formula_by_observation"] = checked["formula_by_observation"]
        indexes["formula_issues"] = checked["issues_by_observation"]
        meta = fx.builder.metadata_index(self.data[2])
        evs = {r["arm_observation_id"]: r for r in self.data[1]}
        by_arm = {}
        for row in self.data[0]["arm_observations"]:
            by_arm.setdefault(row["arm_id"], []).append(fx.builder.prepare(row, evs[row["arm_observation_id"]], meta, indexes))
        return fx.builder._build_pairs_prepared(self.data[0], indexes, by_arm)

    def assert_no_match(self, rows):
        self.assertFalse(any(row["pairing_status"] == "matched" for row in rows))
        for row in rows:
            self.assertEqual(row["treatment_mean"], "")
            self.assertEqual(row["control_mean"], "")
            self.assertEqual(row["sampling_variance"], "")

    def test_equal_verified_formulas_pair_but_never_estimate_effect(self):
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertEqual(checked["blockers"], [])
        rows, audit = self.pairs()
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["analysis_readiness"], "not_ready")
        self.assertEqual(rows[0]["effect_size_raw"], "")
        provenance = json.loads(audit[0]["treatment_provenance_json"])[0]
        self.assertEqual(provenance["formula_provenance"]["formula_type"], "irrigation_water_productivity")

    def test_original_counterexample_denominator_only_difference_blocked(self):
        self.data[4][0]["denominator"] = "irrigation"
        self.data[4][1]["denominator"] = "irrigation + rainfall"
        self.assert_no_match(self.pairs()[0])

    def test_explicit_denominator_difference_applies_to_legacy_non_efficiency(self):
        for row in self.data[0]["arm_observations"]:
            row.update(outcome_id="YIELD", outcome_metric="grain_yield", outcome_name_reported="grain yield")
        self.data[4][0]["denominator"] = "harvested area"
        self.data[4][1]["denominator"] = "planted area"
        self.assert_no_match(self.pairs(source=False)[0])

    def test_standalone_wue_without_source_dir_always_pending(self):
        rows, audit = self.pairs(source=False)
        self.assert_no_match(rows)
        self.assertIn("formula source pending", audit[0]["reason"])

    def test_standalone_explicit_management_difference_cannot_escape(self):
        for row in self.data[0]["arm_observations"]:
            row.update(outcome_id="YIELD", outcome_metric="grain_yield", outcome_name_reported="grain yield")
        self.data[0]["treatment_arms"][0]["n_fertilizer_kg_ha_yr"] = "100"
        self.data[0]["treatment_arms"][1]["n_fertilizer_kg_ha_yr"] = "50"
        self.data[0]["comparisons"][0].update(contrast_type="tillage_only", components_changed="tillage", cointerventions_balanced="yes")
        rows, audit = self.pairs(source=False)
        self.assert_no_match(rows)
        self.assertEqual(rows[0]["pairing_status"], "invalid_comparison")
        self.assertIn("cointerventions_balanced", audit[0]["reason"])

    def test_missing_formula_sidecar_is_pending_not_fabricated(self):
        (self.folder / FILE_NAME).unlink()
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertEqual(len(checked["pending_observation_ids"]), 2)
        self.assert_no_match(self.pairs()[0])

    def test_irrigation_vs_total_water_never_pairs(self):
        self.records[1].update(formula_type="total_water_productivity", denominator="irrigation_plus_rainfall")
        self.write_formula()
        self.assertEqual(self.check()["errors"], [])
        self.assert_no_match(self.pairs()[0])

    def test_actual_vs_equivalent_yield_never_pairs(self):
        self.records[1]["yield_basis"] = "price_equivalent_yield"
        self.write_formula()
        self.assert_no_match(self.pairs()[0])

    def test_broad_total_water_label_does_not_erase_reported_formula_difference(self):
        for record in self.records:
            record.update(formula_type="total_water_productivity", denominator="total_water_input")
        self.records[0]["formula_reported"] = "yield / (irrigation + rainfall)"
        self.records[1]["formula_reported"] = "yield / (irrigation + rainfall + soil_water_depletion)"
        self.write_formula()
        self.assert_no_match(self.pairs()[0])

    def test_nue_agronomic_recovery_partial_factor_never_conflate(self):
        for first, second in (("agronomic_efficiency", "recovery_efficiency"), ("recovery_efficiency", "partial_factor_productivity"),
                              ("agronomic_efficiency", "partial_factor_productivity")):
            numerators = {"agronomic_efficiency": "yield_increment", "recovery_efficiency": "nitrogen_uptake_increment", "partial_factor_productivity": "yield"}
            for row, record, typ in zip(self.data[0]["arm_observations"], self.records, (first, second)):
                row.update(outcome_id="NT06", outcome_name_reported="Nitrogen use efficiency")
                record.update({k: row.get(k, "") for k in BINDING_FIELDS})
                record.update(formula_family="NUE", formula_type=typ, numerator=numerators[typ], denominator="nitrogen_applied",
                    reference_basis="zero_nitrogen_input_reference", formula_reported="source-specific NUE formula")
            self.write_formula()
            self.assertEqual(self.check()["errors"], [])
            self.assert_no_match(self.pairs()[0])

    def test_nue_formula_component_conflict_is_source_pending(self):
        for row, record in zip(self.data[0]["arm_observations"], self.records):
            row.update(outcome_id="NT06", outcome_name_reported="NUE")
            record.update({k: row.get(k, "") for k in BINDING_FIELDS})
            record.update(formula_family="NUE", formula_type="recovery_efficiency", numerator="yield", denominator="nitrogen_applied")
        self.write_formula()
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertEqual(len(checked["blockers"]), 2)
        self.assert_no_match(self.pairs()[0])

    def test_equal_unknown_formula_components_do_not_match(self):
        for record in self.records:
            record["denominator"] = "unknown"
        self.write_formula()
        self.assert_no_match(self.pairs()[0])

    def test_source_pending_has_no_approval_escape(self):
        for record in self.records:
            record.update(definition_status="source_pending", pending_reason="formula not stated", reviewer="teacher_approved")
        self.write_formula()
        self.assert_no_match(self.pairs()[0])

    def test_wrong_observation_source_binding_rejected(self):
        self.records[0]["source_row_or_text"] = self.records[1]["source_row_or_text"]
        self.write_formula()
        self.assertTrue(self.check()["errors"])
        self.assertEqual(self.check()["formula_by_observation"], {})

    def test_wrong_paper_hash_and_wrong_image_hash_rejected(self):
        for field in ("source_pdf_sha256", "evidence_image_sha256"):
            original = self.records[0][field]
            self.records[0][field] = "f" * 64
            self.write_formula()
            self.assertTrue(self.check()["errors"])
            self.records[0][field] = original

    def test_changed_page_image_and_external_path_rejected(self):
        self.page.write_bytes(b"changed source")
        self.assertTrue(self.check()["errors"])
        self.records[0]["evidence_image"] = "../outside.png"
        self.write_formula()
        self.assertTrue(self.check()["errors"])

    def test_missing_page_quote_or_reviewer_cannot_resolve(self):
        for field in ("source_quote", "reviewer", "time_basis", "reference_basis"):
            original = self.records[0][field]
            self.records[0][field] = ""
            self.write_formula()
            self.assertTrue(self.check()["blockers"])
            self.assert_no_match(self.pairs()[0])
            self.records[0][field] = original

    def test_duplicate_or_unrelated_observation_rejected(self):
        self.records.append(dict(self.records[0]))
        self.write_formula()
        self.assertTrue(self.check()["errors"])
        self.records[-1]["arm_observation_id"] = "unrelated-observation"
        self.write_formula()
        self.assertTrue(self.check()["errors"])

    def test_missing_one_observation_does_not_borrow_other_formula(self):
        self.records.pop()
        self.write_formula()
        self.assertEqual(len(self.check()["pending_observation_ids"]), 1)
        self.assert_no_match(self.pairs()[0])

    def test_incomplete_public_cli_and_freeze_chain_preserve_originals(self):
        before = {p.relative_to(self.folder).as_posix(): digest(p) for p in self.folder.rglob("*") if p.is_file()}
        output = self.base / "pairs"
        proc = subprocess.run([sys.executable, str(fx.SCRIPT), "--input-dir", str(self.folder), "--output-dir", str(output)], capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("paper_review.json", proc.stderr)
        self.assertFalse(output.exists())
        frozen = self.base / "frozen"
        frozen.mkdir()
        freeze_papers([self.folder], frozen)
        child = frozen / "_evidence/A9999"
        self.assertEqual(digest(child / FILE_NAME), digest(self.folder / FILE_NAME))
        self.assertEqual(self.check()["formula_by_observation"], validate_formula_contract(child, self.data[0], required=True)["formula_by_observation"])
        self.assertEqual(before, {p.relative_to(self.folder).as_posix(): digest(p) for p in self.folder.rglob("*") if p.is_file()})
        repeat = subprocess.run([sys.executable, str(fx.SCRIPT), "--input-dir", str(self.folder), "--output-dir", str(output)], capture_output=True, text=True)
        self.assertNotEqual(repeat.returncode, 0)

    def test_frozen_manifest_detects_formula_tamper_before_consumption(self):
        frozen = self.base / "frozen"
        frozen.mkdir()
        freeze_papers([self.folder], frozen)
        roots, _ = current_roots(frozen, {"A9999"})
        checked = validate_formula_contract(roots["A9999"], self.data[0], required=True)
        self.assertEqual(checked["errors"], [])
        sidecar = roots["A9999"] / FILE_NAME
        sidecar.write_bytes(sidecar.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "Frozen evidence file changed"):
            current_roots(frozen, {"A9999"})


if __name__ == "__main__":
    unittest.main()
