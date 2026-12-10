"""Synthetic source-context regressions; no published-paper correctness claim.

These exercise actual files and validators without mocking evidence checks.
"""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))
from source_context_contract import (FILE_NAME, FORMAT, semantic_contract_required,
    validate_semantic_conflicts, validate_source_context)


class SourceContextV280Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="source_context_v280_", dir=PACKAGE / "tests")
        self.root = Path(self.temp.name)
        (self.root / "source/pages").mkdir(parents=True)
        self.image = self.root / "source/pages/page_0001.png"
        self.image.write_bytes(b"synthetic evidence file; not a source figure")
        self.sha = hashlib.sha256(self.image.read_bytes()).hexdigest()
        self.data = {"papers": [{"paper_id": "A9999", "source_pdf_sha256": "0" * 64}],
            "experiments": [{"experiment_id": "A9999-E1", "paper_id": "A9999"}],
            "treatment_arms": [{"arm_id": "A9999-T1", "paper_id": "A9999", "experiment_id": "A9999-E1", "arm_label_reported": "NT"}],
            "arm_observations": []}
        self.ev = {"physical_page": 1, "source_quote": "NT denotes no-tillage. Treatments were randomly allocated in a station field experiment.",
            "locator": "Methods: experimental treatments", "source_pdf_sha256": "0" * 64,
            "page_image": "source/pages/page_0001.png", "page_image_sha256": self.sha}
        self.obj = {"format": FORMAT, "paper_id": "A9999", "arm_names": [{"arm_id": "A9999-T1", "label_value": "NT",
            "status": "source_resolved_as_reported", "reported_name": "NT", "reviewer": "synthetic-reviewer", "evidence": [copy.deepcopy(self.ev)]}],
            "study_designs": [{"experiment_id": "A9999-E1", "status": "source_resolved_as_reported", "reviewer": "synthetic-reviewer",
                "design": "station_field_experiment", "allocation": "randomized", "management_actor": "station staff", "setting": "station field",
                "evidence": [copy.deepcopy(self.ev)]}]}
        self.manifest = {"pdf_sha256": "0" * 64, "pages": [{"page": 1, "image": "pages/page_0001.png", "image_sha256": self.sha}]}
        (self.root / "source/render_manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        self.write()

    def tearDown(self):
        self.assertTrue(self.root.resolve().is_relative_to((PACKAGE / "tests").resolve()))
        self.temp.cleanup()

    def write(self):
        (self.root / FILE_NAME).write_text(json.dumps(self.obj), encoding="utf-8")

    def check(self, required=True):
        self.write()
        return validate_source_context(self.root, self.data, required=required)

    def assert_held(self, checked):
        self.assertTrue(checked["errors"] or checked["blockers"], checked)

    def test_complete_names_and_design_never_certify_source_truth(self):
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertEqual(checked["blockers"], [])
        self.assertEqual(checked["names_reviewed"], ["A9999-T1"])
        self.assertEqual(checked["designs_reviewed"], ["A9999-E1"])
        self.assertFalse(checked["source_accuracy_verified"])
        self.assertFalse(checked["analysis_ready"])

    def test_internal_database_name_not_source_name(self):
        self.data["treatment_arms"][0]["arm_label_reported"] = "A9999-T1"
        self.obj["arm_names"][0].update(label_value="A9999-T1", reported_name="A9999-T1")
        self.assert_held(self.check())

    def test_legal_author_t1_with_source_quote_is_allowed(self):
        self.data["treatment_arms"][0]["arm_label_reported"] = "T1"
        self.obj["arm_names"][0].update(label_value="T1", reported_name="T1")
        self.obj["arm_names"][0]["evidence"][0]["source_quote"] = "T1 was the no-tillage treatment."
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertEqual(checked["blockers"], [])

    def test_t1_cannot_borrow_t10_substring_evidence(self):
        self.data["treatment_arms"][0]["arm_label_reported"] = "T1"
        self.obj["arm_names"][0].update(label_value="T1", reported_name="T1")
        self.obj["arm_names"][0]["evidence"][0]["source_quote"] = "T10 was the no-tillage treatment."
        self.assert_held(self.check())

    def constructed(self):
        self.data["treatment_arms"][0]["arm_label_reported"] = "NT + N120"
        self.obj["arm_names"][0].update(label_value="NT + N120", status="source_components", display_label_is_constructed=True,
            components=[{"reported_token": "NT", "role": "tillage"}, {"reported_token": "N120", "role": "fertilizer"}])
        self.obj["arm_names"][0]["evidence"][0]["source_quote"] = "NT and CT were crossed with N0 and N120."

    def test_constructed_labels_need_all_source_components(self):
        self.constructed()
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertEqual(checked["blockers"], [])
        self.obj["arm_names"][0]["components"][1]["reported_token"] = "N240"
        self.assert_held(self.check())

    def test_constructed_display_cannot_invent_different_component(self):
        self.constructed()
        self.data["treatment_arms"][0]["arm_label_reported"] = "NT + N240"
        self.obj["arm_names"][0]["label_value"] = "NT + N240"
        self.assert_held(self.check())

    def test_constructed_label_requires_explicit_flag(self):
        self.constructed()
        self.obj["arm_names"][0]["display_label_is_constructed"] = False
        self.assert_held(self.check())

    def test_current_label_binding_cannot_be_reused_after_change(self):
        self.data["treatment_arms"][0]["arm_label_reported"] = "CT"
        self.assertTrue(self.check()["errors"])

    def test_wrong_paper_hash_page_and_image_are_rejected(self):
        for field, changed in (("source_pdf_sha256", "f" * 64), ("physical_page", 2),
                               ("page_image_sha256", "f" * 64), ("page_image", "../escape.png")):
            with self.subTest(field=field):
                original = self.obj["arm_names"][0]["evidence"][0][field]
                self.obj["arm_names"][0]["evidence"][0][field] = changed
                self.assertTrue(self.check()["errors"])
                self.obj["arm_names"][0]["evidence"][0][field] = original

    def test_source_image_tamper_not_hidden_by_review_status(self):
        self.image.write_bytes(b"changed image bytes")
        self.assertTrue(self.check()["errors"])

    def test_missing_and_pending_names_remain_pending(self):
        self.obj["arm_names"] = []
        self.assertTrue(self.check()["blockers"])
        self.obj["arm_names"] = [{"arm_id": "A9999-T1", "label_value": "NT", "status": "source_pending", "reason": "table does not identify abbreviation"}]
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertTrue(checked["blockers"])
        self.assertEqual(checked["names_reviewed"], [])

    def test_pending_without_reason_rejected(self):
        self.obj["arm_names"][0].update(status="source_pending", reason="")
        self.assertTrue(self.check()["errors"])

    def test_duplicate_core_ids_cannot_overwrite_source_identity(self):
        self.data["treatment_arms"].append(copy.deepcopy(self.data["treatment_arms"][0]))
        self.assertTrue(self.check()["errors"])

    def test_duplicate_source_review_id_rejected(self):
        self.obj["arm_names"].append(copy.deepcopy(self.obj["arm_names"][0]))
        self.assertTrue(self.check()["errors"])

    def test_source_pending_does_not_need_fabricated_page(self):
        self.obj["arm_names"][0] = {"arm_id": "A9999-T1", "label_value": "NT", "status": "source_pending", "reason": "unreadable original label"}
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertTrue(checked["blockers"])

    def test_missing_sidecar_legacy_inspectable_new_version_pending(self):
        (self.root / FILE_NAME).unlink()
        legacy = validate_source_context(self.root, self.data, required=False)
        current = validate_source_context(self.root, self.data, required=True)
        self.assertEqual(legacy["errors"], [])
        self.assertEqual(legacy["blockers"], [])
        self.assertTrue(current["blockers"])

    def test_study_design_unknown_actor_does_not_certify_station_design(self):
        self.obj["study_designs"][0]["management_actor"] = "unknown"
        self.assert_held(self.check())

    def test_farmer_observation_can_be_retained_as_source_design(self):
        self.obj["study_designs"][0].update(design="farmer_observation", allocation="farmers self selected adoption", management_actor="farmers", setting="farmer fields")
        self.obj["study_designs"][0]["evidence"][0]["source_quote"] = "Farmer-selected adoption was surveyed in farmer-managed fields."
        checked = self.check()
        self.assertEqual(checked["errors"], [])
        self.assertEqual(checked["blockers"], [])

    def test_readonly_validation_preserves_all_bytes(self):
        self.write()
        before = {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob("*") if p.is_file()}
        validate_source_context(self.root, self.data, required=True)
        after = {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def organic_only_fixture(self):
        row = {"arm_observation_id": "O1", "paper_id": "A9999", "outcome_name_reported": "Total carbon",
            "outcome_id": "SC01", "outcome_name_standard": "soc_concentration", "value_raw": "10", "unit_reported": "g C kg-1 soil",
            "source_pdf_page": "1", "table_figure_id": "Table 1", "source_row_or_text": "NT row", "measurement_method": "carbon analysis after carbonate removal"}
        self.data["arm_observations"] = [row]
        entry = {key: row.get(key, "") for key in ("arm_observation_id", "outcome_name_reported", "value_raw", "unit_reported", "source_pdf_page", "table_figure_id", "source_row_or_text", "measurement_method")}
        entry.update(status="source_resolved_as_reported", reviewer="synthetic-reader", measurement_object="soil_organic_carbon",
            inorganic_carbon_excluded=True, exclusion_basis_reported="carbonate removed before analysis", evidence=[copy.deepcopy(self.ev)])
        entry["evidence"][0]["source_quote"] = "Carbonates were removed before total carbon analysis."
        self.obj["carbon_definitions"] = [entry]

    def test_source_bound_carbon_resolution_allows_organic_only_mapping(self):
        self.organic_only_fixture()
        context = self.check()
        self.assertEqual(context["errors"], [])
        self.assertEqual(context["blockers"], [])
        self.assertEqual(context["organic_only_observation_ids"], ["O1"])
        checked = validate_semantic_conflicts(self.data, {}, organic_only_ids=context["organic_only_observation_ids"])
        self.assertEqual(checked["blockers"], [])

    def test_unresolved_inorganic_component_keeps_total_carbon_pending(self):
        self.organic_only_fixture()
        self.obj["carbon_definitions"][0].update(inorganic_carbon_excluded=False, exclusion_basis_reported="")
        context = self.check()
        self.assertEqual(context["organic_only_observation_ids"], [])
        self.assertTrue(context["blockers"])
        self.assertTrue(validate_semantic_conflicts(self.data, {}, organic_only_ids=context["organic_only_observation_ids"])["blockers"])

    def test_carbon_source_binding_does_not_transfer_to_another_observation(self):
        self.organic_only_fixture()
        self.obj["carbon_definitions"][0]["source_row_or_text"] = "unrelated row"
        context = self.check()
        self.assertTrue(context["errors"])
        self.assertEqual(context["organic_only_observation_ids"], [])

    def test_semantic_contract_activates_from_review_or_frozen_task(self):
        self.assertTrue(semantic_contract_required({"semantic_contract_version": "1"}))
        self.assertTrue(semantic_contract_required({"release_version": "2.8.0"}))
        self.assertTrue(semantic_contract_required({}, [{"release_version": "2.10.0"}]))
        self.assertTrue(semantic_contract_required({}, [{"semantic_contract_version": 1}]))
        self.assertFalse(semantic_contract_required({"release_version": "2.7.1"}))
        self.assertFalse(semantic_contract_required({}))


class SemanticConflictV280Tests(unittest.TestCase):
    def check(self, observations=(), experiments=(), arms=(), sidecars=None):
        data = {"arm_observations": list(observations), "experiments": list(experiments), "treatment_arms": list(arms)}
        return validate_semantic_conflicts(data, sidecars or {})

    def test_total_carbon_soc_rejected_but_original_total_carbon_retained(self):
        row = {"arm_observation_id": "O1", "outcome_name_reported": "Total carbon", "outcome_id": "SC01", "outcome_name_standard": "soc_concentration"}
        self.assertTrue(self.check([row])["blockers"])
        row.update(outcome_id="", outcome_name_standard="")
        self.assertEqual(self.check([row])["blockers"], [])

    def test_total_organic_carbon_not_misread_as_total_carbon(self):
        row = {"arm_observation_id": "O1", "outcome_name_reported": "Total organic carbon", "outcome_id": "SC01", "outcome_name_standard": "soc_concentration"}
        self.assertEqual(self.check([row])["blockers"], [])

    def test_mineralization_rate_requires_time_denominator(self):
        row = {"arm_observation_id": "O1", "outcome_name_reported": "Cumulative carbon mineralization", "outcome_name_standard": "carbon_mineralization_rate", "outcome_metric": "rate", "unit_reported": "mg C kg-1 soil"}
        self.assertTrue(self.check([row])["blockers"])
        row.update(outcome_name_reported="Carbon mineralization rate", unit_reported="mg C kg-1 soil day-1")
        self.assertEqual(self.check([row])["blockers"], [])
        for unit in ("mg C kg-1 soil per day", "mg C kg-1 soil / day", "mg C kg-1 soil per hour"):
            row["unit_reported"] = unit
            self.assertEqual(self.check([row])["blockers"], [], unit)

    def test_metric_rate_cannot_escape_by_omitting_rate_from_standard_name(self):
        row = {"arm_observation_id": "O1", "outcome_name_reported": "Cumulative mineralized C", "outcome_name_standard": "carbon_mineralization", "outcome_metric": "rate", "unit_reported": "mg C kg-1 soil"}
        self.assertTrue(self.check([row])["blockers"])

    def test_equivalent_mass_and_fixed_depth_actual_core_fields_conflict(self):
        row = {"arm_observation_id": "O1", "outcome_name_reported": "SOC stock", "outcome_metric": "stock", "depth_basis": "fixed_depth", "measurement_method": "equivalent_soil_mass"}
        self.assertTrue(self.check([row])["blockers"])
        row["depth_basis"] = "equivalent_soil_mass"
        self.assertEqual(self.check([row])["blockers"], [])

    def test_negated_esm_note_does_not_invent_a_conflict(self):
        row = {"arm_observation_id": "O1", "outcome_name_reported": "SOC stock", "depth_basis": "fixed_depth",
            "measurement_method": "fixed-depth stock calculation", "extraction_notes": "Equivalent soil mass was not used."}
        self.assertEqual(self.check([row])["blockers"], [])

    def test_lsd_cannot_populate_sd_derived(self):
        row = {"arm_observation_id": "O1", "uncertainty_type": "LSD", "uncertainty_value": "2.5", "sd_derived": "2.5"}
        self.assertTrue(self.check([row])["blockers"])

    def test_lsd_in_arm_uncertainty_column_remains_pending(self):
        row = {"arm_observation_id": "O1", "uncertainty_type": "LSD", "uncertainty_value": "2.5", "sd_derived": ""}
        self.assertTrue(self.check([row])["blockers"])

    def test_texture_not_taxonomy(self):
        self.assertTrue(self.check(experiments=[{"experiment_id": "E1", "soil_classification_reported": "sandy loam"}])["blockers"])
        self.assertEqual(self.check(experiments=[{"experiment_id": "E1", "soil_classification_reported": "Typic Haplustept", "soil_texture_class": "sandy loam"}])["blockers"], [])

    def test_nt_name_alone_cannot_certify_exact_zero_depth(self):
        arm = {"arm_id": "T1", "tillage_name_reported": "NT", "tillage_depth_cm": "0"}
        self.assertTrue(self.check(arms=[arm])["blockers"])
        metadata = [{"table": "treatment_arms", "record_id": "T1", "field": "tillage_depth_cm", "reported_value": "NT"}]
        self.assertTrue(self.check(arms=[arm], sidecars={"metadata_evidence": metadata})["blockers"])

    def test_expanded_nt_label_is_still_not_depth_evidence(self):
        arm = {"arm_id": "T1", "tillage_name_reported": "No tillage (NT)", "tillage_depth_cm": "0"}
        metadata = [{"table": "treatment_arms", "record_id": "T1", "field": "tillage_depth_cm", "reported_value": "No tillage (NT)"}]
        self.assertTrue(self.check(arms=[arm], sidecars={"metadata_evidence": metadata})["blockers"])

    def test_zero_depth_decimal_spelling_cannot_bypass_evidence(self):
        arm = {"arm_id": "T1", "tillage_name_reported": "NT", "tillage_depth_cm": "0.00"}
        self.assertTrue(self.check(arms=[arm])["blockers"])

    def test_explicit_zero_depth_source_record_remains_possible(self):
        arm = {"arm_id": "T1", "tillage_name_reported": "NT", "tillage_depth_cm": "0"}
        metadata = [{"table": "treatment_arms", "record_id": "T1", "field": "tillage_depth_cm", "reported_value": "0 cm", "source_locator": "Methods operations", "review_status": "reviewed", "reviewer": "synthetic-reader"}]
        self.assertEqual(self.check(arms=[arm], sidecars={"metadata_evidence": metadata})["blockers"], [])

    def test_nonpuddled_does_not_prove_no_inversion(self):
        arm = {"arm_id": "T1", "tillage_name_reported": "non-puddled", "soil_inversion": "no"}
        self.assertTrue(self.check(arms=[arm])["blockers"])

    def test_nonpuddled_space_variant_does_not_prove_no_inversion(self):
        arm = {"arm_id": "T1", "tillage_name_reported": "non puddled", "soil_inversion": "no"}
        self.assertTrue(self.check(arms=[arm])["blockers"])

    def test_elapsed_time_is_not_a_crop_season(self):
        row = {"arm_observation_id": "O1", "season_label": "two years after treatment"}
        self.assertTrue(self.check([row])["blockers"])


if __name__ == "__main__":
    unittest.main()
