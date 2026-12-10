"""Synthetic management contracts test failure modes, not source truth."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from management_contract import DIMENSIONS, FORMAT, validate_management_contract


class ManagementContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ca_management_v280_")
        self.folder = Path(self.temp.name)
        (self.folder / "source/pages").mkdir(parents=True)
        (self.folder / "source/pages/page_0001.png").write_bytes(b"SYNTHETIC TEST PIXELS")
        sha = hashlib.sha256(b"SYNTHETIC TEST PIXELS").hexdigest()
        manifest = {"pdf_sha256": "a" * 64, "pages": [
            {"page": 1, "image": "pages/page_0001.png", "image_sha256": sha}]}
        (self.folder / "source/render_manifest.json").write_text(json.dumps(manifest))
        self.source = {"physical_page": 1, "locator": "Synthetic methods",
                       "source_quote": "Synthetic management facts, no real paper.",
                       "page_image": "source/pages/page_0001.png",
                       "page_image_sha256": sha, "source_pdf_sha256": "a" * 64}
        self.data = {"papers": [{"paper_id": "P1"}], "treatment_arms": [
            {"arm_id": "T", "paper_id": "P1", "tillage_category": "NT"},
            {"arm_id": "C", "paper_id": "P1", "tillage_category": "CT"}],
            "arm_observations": [
                {"arm_id": a, "measurement_year": "2010", "crop_name": "wheat",
                 "season_label": "winter", "arm_observation_id": a + "-O1"} for a in ("T", "C")],
            "comparisons": [{"comparison_id": "P1-C1", "treatment_arm_id": "T",
                             "control_arm_id": "C", "contrast_type": "tillage_only",
                             "components_changed": "tillage", "cointerventions_balanced": "yes"}]}
        self.obj = {"format": FORMAT, "semantic_contract_version": 1, "paper_id": "P1",
                    "coverage_status": "complete", "records": []}
        values = ["drill", "drill", "retained", "wheat-rice", "100", "40", "50",
                  "100", "same product", "same density"]
        for a in ("T", "C"):
            for dim, val in zip(DIMENSIONS, values):
                row = {"arm_id": a, "measurement_year": "2010", "crop_name": "wheat",
                       "season_label": "winter", "dimension": dim, "status": "reported",
                       "value_reported": val, "basis": "reported_operation", "unit_reported": "",
                       "source": deepcopy(self.source)}
                if dim == "tillage_operations":
                    row["value_reported"] = "no separate tillage" if a == "T" else "mouldboard plough"
                    row["comparison_key"] = row["value_reported"]
                    row["comparison_definition"] = "Synthetic explicitly different operations"
                if dim in {"n_input", "p_input", "k_input"}:
                    row.update(basis=dim[0].upper(), source_label=dim[0].upper(), unit_reported="kg/ha/season")
                self.obj["records"].append(row)

    def tearDown(self):
        self.temp.cleanup()

    def record(self, arm="T", dim="p_input"):
        return next(r for r in self.obj["records"] if r["arm_id"] == arm and r["dimension"] == dim)

    def run_contract(self, required=True):
        (self.folder / "management_evidence.json").write_text(json.dumps(self.obj), encoding="utf-8")
        return validate_management_contract(self.folder, self.data, required)

    def blocked(self, text):
        report = self.run_contract()
        self.assertTrue(any(text in b for b in report["blockers"]), report)
        return report

    def test_complete_evidence_supported_pure_tillage_positive_control(self):
        report = self.run_contract()
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["blockers"], [])
        self.assertFalse(report["analysis_ready"])
        self.assertFalse(report["source_accuracy_verified"])
        self.assertEqual(report["coverage"]["required_slots"], 20)

    def test_core_input_difference_rejects_pure_tillage_without_sidecar(self):
        self.data["treatment_arms"][0]["n_fertilizer_kg_ha_yr"] = "120"
        self.data["treatment_arms"][1]["n_fertilizer_kg_ha_yr"] = "100"
        report = validate_management_contract(None, self.data)
        self.assertTrue(any("contradicts" in b for b in report["blockers"]), report)
        self.assertTrue(report["comparison_blockers"]["P1-C1"])

    def test_legacy_missing_values_are_not_invented(self):
        before = deepcopy(self.data)
        report = validate_management_contract(None, self.data)
        self.assertFalse(report["blockers"])
        self.assertTrue(report["unknown_dimensions"])
        self.assertEqual(self.data, before)

    def test_required_missing_sidecar_is_source_pending(self):
        report = validate_management_contract(None, self.data, True)
        self.assertTrue(any("missing" in b for b in report["blockers"]))
        self.assertFalse(report["errors"])

    def test_pk_source_basis_swap_blocked(self):
        self.record()["basis"] = "K2O"
        self.blocked("nutrient identity")

    def test_pk_source_column_swap_blocked(self):
        self.record()["source_label"] = "K2O"
        self.blocked("source_label")

    def test_pk_core_field_swap_blocked(self):
        self.record()["core_field"] = "k_fertilizer_kg_ha_yr"
        self.blocked("core_field belongs")

    def test_equal_numeric_amount_different_chemical_basis_is_not_equal(self):
        self.record()["basis"] = "P2O5"
        report = self.blocked("missing management information")
        self.assertTrue(any(x["dimension"] == "p_input" for x in report["unknown_dimensions"]))

    def test_legacy_core_equal_amount_different_basis_does_not_prove_balance(self):
        for arm in self.data["treatment_arms"]:
            arm["p_fertilizer_kg_ha_yr"] = "40"
        self.data["treatment_arms"][0]["p_basis"] = "P"
        self.data["treatment_arms"][1]["p_basis"] = "P2O5"
        report = validate_management_contract(None, self.data)
        self.assertTrue(any("chemical bases" in b for b in report["blockers"]))

    def test_wrong_oxide_conversion_coefficient_blocked(self):
        self.record().update(basis="P2O5", normalized_basis="P", normalized_value="32",
                             conversion_factor="0.8", conversion_formula="40 * 0.8",
                             normalized_unit="kg/ha/season")
        self.blocked("oxide-to-element")

    def test_explicit_correct_oxide_conversion_can_compare_on_element_basis(self):
        self.record().update(basis="P2O5", normalized_basis="P", normalized_value="17.456",
                             conversion_factor="0.4364", conversion_formula="40 * 0.4364",
                             normalized_unit="kg/ha/season")
        self.record("C")["value_reported"] = "17.456"
        report = self.run_contract()
        self.assertFalse(report["errors"], report)
        self.assertFalse(report["blockers"], report)

    def test_wrong_normalized_multiplication_blocked(self):
        self.record().update(normalized_basis="P", normalized_value="41", conversion_factor="1",
                             conversion_formula="same", normalized_unit="kg/ha/season")
        self.blocked("conversion calculation")

    def test_unknown_cannot_establish_balanced(self):
        for a in ("T", "C"):
            self.record(a).update(status="not_reported", value_reported="", reason="not stated in source")
        self.blocked("missing management information")

    def test_unknown_mixed_comparison_can_remain_reviewable_without_fake_values(self):
        self.data["comparisons"][0].update(contrast_type="whole_system",
                                           components_changed="tillage", cointerventions_balanced="unclear")
        for a in ("T", "C"):
            self.record(a).update(status="not_reported", value_reported="", reason="not stated")
        report = self.run_contract()
        self.assertFalse(report["errors"])
        self.assertFalse(report["blockers"])
        self.assertTrue(report["unknown_dimensions"])

    def test_reported_input_change_requires_components_and_nonpure_label(self):
        self.record(dim="n_input")["value_reported"] = "120"
        report = self.blocked("components_changed omits")
        self.assertTrue(any("tillage_only contradicts" in b for b in report["blockers"]))
        self.assertTrue(any("balanced=yes contradicts" in b for b in report["blockers"]))

    def test_mixed_intervention_honestly_described_is_retained(self):
        self.record(dim="n_input")["value_reported"] = "120"
        self.data["comparisons"][0].update(contrast_type="multi_component",
                                           components_changed="tillage+inputs", cointerventions_balanced="no")
        report = self.run_contract()
        self.assertFalse(report["errors"])
        self.assertFalse(report["blockers"], report)

    def test_establishment_difference_is_not_pure_tillage(self):
        self.record(dim="crop_establishment")["value_reported"] = "transplanting"
        for a in ("T", "C"):
            rec = self.record(a, "crop_establishment")
            rec.update(comparison_key=rec["value_reported"], comparison_definition="Synthetic reported establishment mode")
        self.blocked("tillage_only contradicts")

    def test_different_free_prose_does_not_prove_different_implement(self):
        self.record("T", "crop_establishment")["value_reported"] = "no-till/ridge-till planter Buffalo8000"
        self.record("C", "crop_establishment")["value_reported"] = "ridge-till planter Buffalo8000"
        report = self.run_contract()
        self.assertFalse(any(x["dimension"] == "crop_establishment" for x in report["observed_differences"]))
        self.assertTrue(any(x["dimension"] == "crop_establishment" for x in report["unknown_dimensions"]))

    def test_second_year_cannot_be_certified_by_first_year_records(self):
        self.data["arm_observations"].extend(
            dict(r, measurement_year="2011", arm_observation_id=r["arm_observation_id"] + "y")
            for r in list(self.data["arm_observations"]))
        report = self.blocked("first-year")
        self.assertEqual(report["coverage"]["missing_slots"], 20)

    def test_second_crop_season_cannot_be_hidden(self):
        self.data["arm_observations"].append(
            dict(self.data["arm_observations"][0], crop_name="rice", season_label="summer"))
        self.blocked("first-year")

    def test_pending_cannot_claim_complete(self):
        self.record().update(status="source_pending", value_reported="", reason="cannot resolve source")
        self.blocked("cannot be complete")

    def test_reviewed_label_does_not_replace_source(self):
        self.record().pop("source")
        self.record()["review_status"] = "reviewed"
        report = self.run_contract()
        self.assertTrue(any("requires source" in b for b in report["errors"]))

    def test_tampered_page_image_is_error(self):
        (self.folder / "source/pages/page_0001.png").write_bytes(b"CHANGED SYNTHETIC PIXELS")
        report = self.run_contract()
        self.assertTrue(any("fingerprint" in b for b in report["errors"]))

    def test_parent_path_is_error(self):
        self.record()["source"]["page_image"] = "../elsewhere.png"
        report = self.run_contract()
        self.assertTrue(any("inside" in b for b in report["errors"]))

    def test_wrong_pdf_binding_is_error(self):
        self.record()["source"]["source_pdf_sha256"] = "b" * 64
        report = self.run_contract()
        self.assertTrue(any("PDF fingerprint" in b for b in report["errors"]))

    def test_duplicate_record_is_error(self):
        self.obj["records"].append(deepcopy(self.record()))
        report = self.run_contract()
        self.assertTrue(any("duplicate" in b for b in report["errors"]))

    def test_unknown_arm_is_error(self):
        self.record()["arm_id"] = "invented"
        report = self.run_contract()
        self.assertTrue(any("unknown arm" in b for b in report["errors"]))

    def test_seasonal_dose_does_not_certify_annual_total(self):
        self.data["treatment_arms"][0]["p_fertilizer_kg_ha_yr"] = "40"
        self.record().update(core_field="p_fertilizer_kg_ha_yr", core_scope="season")
        self.blocked("seasonal dose")

    def test_explicit_scope_members_do_not_create_artificial_arms(self):
        self.data["arm_observations"] = [
            dict(self.data["arm_observations"][0], arm_id="summary")]
        self.data["arm_scopes"] = [{"scope_id": "summary", "member_arm_ids": '["T","C"]'}]
        report = self.run_contract()
        self.assertEqual(report["coverage"]["required_slots"], 20)
        self.assertFalse(report["errors"])
        self.assertFalse(report["blockers"], report)

    def test_unresolved_summary_scope_remains_pending(self):
        self.data["arm_observations"] = [
            dict(self.data["arm_observations"][0], arm_id="summary")]
        report = validate_management_contract(None, self.data, True)
        self.assertTrue(any("membership" in b for b in report["blockers"]))

    def test_missing_year_cannot_claim_exact_temporal_coverage(self):
        for row in self.data["arm_observations"] + self.obj["records"]:
            row["measurement_year"] = ""
        self.blocked("year is unspecified")


if __name__ == "__main__":
    unittest.main()
