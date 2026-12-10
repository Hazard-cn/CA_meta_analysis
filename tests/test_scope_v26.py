"""Synthetic explicit-scope regressions; no research source data are edited."""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from scope_contract import canonicalize_families, inventory_families, validate_scope_contract


class ScopeV26Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name) / "ATEST"
        self.folder.mkdir()
        (self.folder / "source").mkdir()
        (self.folder / "source" / "page.png").write_bytes(b"synthetic-file-presence-fixture")
        self.manifest = dict(format="ca_outcome_scope_1", mode="listed",
                             outcome_families=["Yield", "SOC", "SWC", "Cost"],
                             result_basis="current_observed", include_observational=False,
                             source_accuracy_verified=False, analysis_ready=False)
        self.write("scope_manifest.json", self.manifest)
        self.write("paper_review.json", dict(scope_contract_version="1", include_observational=False))
        self.write("source_scope_decisions.json", dict(format="ca_source_scope_decisions_1", decisions=[]))
        self.inventory([])

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name, obj):
        path = self.folder / name
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

    def inventory(self, rows):
        header = "source_id,paper_id,source_pdf_page,table_figure_id,source_kind,outcome_family,in_scope,expected_observation_count,arm_observation_ids,coverage_status,evidence_image,review_status,notes".split(",")
        with (self.folder / "source_inventory.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)

    def source(self, **changes):
        row = dict(source_id="S1", paper_id="ATEST", source_pdf_page="2", table_figure_id="Table 1",
                   source_kind="table", outcome_family="SOC baseline", in_scope="no",
                   expected_observation_count="3", arm_observation_ids="", coverage_status="out_of_scope",
                   evidence_image="source/page.png", review_status="reviewed",
                   notes="Pretreatment soil characterization, retained as auxiliary context.")
        row.update(changes)
        return row

    def decision(self, **changes):
        row = dict(source_id="S1", outcome_families=["SOC"], exclusion_basis="baseline",
                   source_pdf_page="2", source_locator="Table 1 heading and sampling paragraph",
                   source_quote="Initial soil properties before treatment.", evidence_image="source/page.png",
                   review_status="reviewed", reviewer="independent source reader", notes="Synthetic fixture.")
        row.update(changes)
        return row

    def decisions(self, rows):
        self.write("source_scope_decisions.json", dict(format="ca_source_scope_decisions_1", decisions=rows))

    def result(self):
        return validate_scope_contract(self.folder)

    def assert_clean(self):
        self.assertEqual(self.result(), {"errors": [], "blockers": []})

    def test_canonicalization_is_exact_case_insensitive_and_deduplicated(self):
        self.assertEqual(canonicalize_families(["yield", "SOC", "CE/SCE", "CO2", "生产总Cost", "cost"]),
                         ["Yield", "SOC", "CE/SCE/CO2", "Cost"])
        self.assertEqual(canonicalize_families(()), [])
        self.assertEqual(canonicalize_families("Runoff"), ["Runoff"])
        for invalid in (["COST_COMPONENTS"], ["WPI"], [None], None, 1):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                canonicalize_families(invalid)

    def test_inventory_family_detection_cannot_hide_target_in_context_label(self):
        for label in ("yield", "Yield", "Historical_secondary_yield", "Yield model output"):
            self.assertEqual(inventory_families(label), {"Yield"})
        self.assertEqual(inventory_families("SOC;Yield;regional context"), {"SOC", "Yield"})
        self.assertEqual(inventory_families("Cost_components"), set())
        self.assertEqual(inventory_families("crop establishment"), set())
        for label, family in (("soil organic carbon baseline", "SOC"), ("Soil_water_content", "SWC"),
                              ("Water use efficiency", "WUE"), ("Nitrogen use efficiency", "NUE"),
                              ("microbial biomass carbon", "MBC"), ("Carbon emissions", "CE/SCE/CO2")):
            self.assertEqual(inventory_families(label), {family})

    def test_old_delivery_without_scope_sidecars_is_compatible(self):
        (self.folder / "scope_manifest.json").unlink()
        (self.folder / "source_scope_decisions.json").unlink()
        self.write("paper_review.json", dict(release_version="2.5.0"))
        self.inventory([self.source()])
        self.assert_clean()

    def test_new_review_marker_requires_scope_manifest(self):
        (self.folder / "scope_manifest.json").unlink()
        self.assertTrue(self.result()["blockers"])

    def test_task_marker_prevents_deleting_review_marker_to_downgrade(self):
        self.write("paper_review.json", {})
        self.write("task_paths.json", dict(scope_contract_version="1"))
        (self.folder / "scope_manifest.json").unlink()
        self.assertTrue(self.result()["blockers"])

    def test_new_release_cannot_delete_both_marker_and_scope_files(self):
        (self.folder / "scope_manifest.json").unlink()
        (self.folder / "source_scope_decisions.json").unlink()
        for version in ("2.6.0", "2.6", "2.10.0", "3.0.0", "v2.6.1"):
            with self.subTest(version=version):
                self.write("paper_review.json", dict(release_version=version))
                result = self.result()
                self.assertTrue(any("scope_contract_version" in x for x in result["errors"]), result)
                self.assertTrue(any("scope_manifest" in x for x in result["blockers"]), result)

    def test_new_task_release_cannot_fall_back_to_legacy_review(self):
        self.write("paper_review.json", dict(release_version="2.5.0"))
        self.write("task_paths.json", dict(release_version="2.6.0"))
        (self.folder / "scope_manifest.json").unlink()
        (self.folder / "source_scope_decisions.json").unlink()
        result = self.result()
        self.assertTrue(result["errors"])
        self.assertTrue(result["blockers"])

    def test_scope_files_do_not_excuse_missing_or_downgraded_new_marker(self):
        for marker in (None, "", "0", "legacy"):
            with self.subTest(marker=marker):
                self.write("paper_review.json", dict(release_version="2.6.0", scope_contract_version=marker))
                self.assertTrue(any("scope_contract_version" in x for x in self.result()["errors"]))

    def test_new_scope_requires_empty_or_populated_decisions_file(self):
        (self.folder / "source_scope_decisions.json").unlink()
        self.assertTrue(any("source_scope_decisions" in x for x in self.result()["blockers"]))

    def test_default_full_scope_does_not_restrict_active_family(self):
        self.manifest.update(mode="full", outcome_families=[])
        self.write("scope_manifest.json", self.manifest)
        self.inventory([self.source(outcome_family="Aboveground biomass", in_scope="yes", coverage_status="complete")])
        self.assert_clean()

    def test_full_scope_cannot_exclude_by_family_alone(self):
        self.manifest.update(mode="full", outcome_families=[])
        self.write("scope_manifest.json", self.manifest)
        self.inventory([self.source(outcome_family="Rainfall")])
        self.assertTrue(self.result()["blockers"])
        self.decisions([self.decision(outcome_families=[], exclusion_basis="environmental_context",
                                      source_quote="Daily rainfall and weather observations.")])
        self.assert_clean()

    def test_manifest_invalid_types_labels_modes_and_approval_flags_fail(self):
        for field, value in (("format", "other"), ("mode", "partial"), ("mode", []),
                             ("outcome_families", "Yield"), ("outcome_families", []),
                             ("outcome_families", ["Yield", "yield"]), ("outcome_families", ["other"]),
                             ("result_basis", "simulated"), ("include_observational", "false"),
                             ("analysis_ready", True), ("analysis_ready", 0),
                             ("source_accuracy_verified", True)):
            with self.subTest(field=field, value=value):
                self.write("scope_manifest.json", dict(self.manifest, **{field: value}))
                self.assertTrue(self.result()["errors"])
        self.write("scope_manifest.json", dict(self.manifest, mode="full"))
        self.assertTrue(self.result()["errors"])

    def test_frozen_task_scope_cannot_be_changed(self):
        self.write("task_paths.json", dict(scope_contract_version="1", outcome_scope=self.manifest))
        changed = dict(self.manifest, outcome_families=["Yield"])
        self.write("scope_manifest.json", changed)
        self.assertTrue(any("frozen" in x for x in self.result()["errors"]))

    def test_frozen_batch_hash_is_checked(self):
        self.write("../batch_preparation.json", dict(scope_contract_version="1", outcome_scope=self.manifest,
                   papers=[dict(paper_id="ATEST", scope_contract_version="1", scope_manifest_sha256="bad")]))
        self.assertTrue(any("SHA-256" in x for x in self.result()["errors"]))
        digest = hashlib.sha256((self.folder / "scope_manifest.json").read_bytes()).hexdigest()
        self.write("../batch_preparation.json", dict(scope_contract_version="1", outcome_scope=self.manifest,
                   papers=[dict(paper_id="ATEST", scope_contract_version="1", scope_manifest_sha256=digest)]))
        self.assert_clean()

    def test_target_cannot_be_excluded_by_reason_only(self):
        for label in ("Yield", "yield", "Historical_secondary_yield", "SOC baseline"):
            with self.subTest(label=label):
                self.inventory([self.source(outcome_family=label, notes="The model says this is outside scope.")])
                self.assertTrue(any("context record" in x for x in self.result()["blockers"]))

    def test_clear_non_target_family_can_be_excluded_without_decision(self):
        for label in ("Weather", "Cost_components", "Residue_cover", "Plant_establishment", "bulk_density"):
            with self.subTest(label=label):
                self.inventory([self.source(outcome_family=label, notes="Specific measurement outside the selected endpoint list.")])
                self.assert_clean()

    def test_misspelled_or_unknown_label_cannot_disappear_as_non_target(self):
        for label in ("Yeld", "SWCC", "unexpected_endpoint", "Cost_componentz", "leaf area index"):
            with self.subTest(label=label):
                self.inventory([self.source(outcome_family=label, notes="Outside target; reviewer says to ignore.")])
                self.assertTrue(any("unrecognized source" in x for x in self.result()["blockers"]))

    def test_unknown_non_target_needs_explicit_source_measurement_and_scope_comparison(self):
        self.inventory([self.source(outcome_family="leaf area index")])
        decision = self.decision(outcome_families=[], exclusion_basis="non_target_outcome",
                                 source_quote="Leaf area index was measured at flowering.",
                                 source_measurement="Leaf area index",
                                 scope_comparison="Leaf area index measures canopy area per land area; it is outside the frozen grain yield, SOC, SWC and total Cost endpoints.")
        self.decisions([decision])
        self.assert_clean()
        for field, value in (("source_measurement", ""), ("source_measurement", "grain yield"),
                             ("source_measurement", "12"), ("source_quote", ""), ("scope_comparison", "")):
            with self.subTest(field=field, value=value):
                self.decisions([dict(decision, **{field: value})])
                self.assertTrue(self.result()["blockers"])

    def test_non_target_decision_cannot_hide_recognized_target(self):
        self.inventory([self.source(outcome_family="Yield")])
        self.decisions([self.decision(outcome_families=["Yield"], exclusion_basis="non_target_outcome",
                                      source_measurement="grain yield", source_quote="Grain yield was measured.",
                                      scope_comparison="Outside target.")])
        self.assertTrue(any("recognized target" in x for x in self.result()["errors"]))

    def test_non_target_family_judgment_cannot_shrink_full_scope(self):
        self.manifest.update(mode="full", outcome_families=[])
        self.write("scope_manifest.json", self.manifest)
        self.inventory([self.source(outcome_family="leaf area index")])
        self.decisions([self.decision(outcome_families=[], exclusion_basis="non_target_outcome",
                                      source_measurement="leaf area index", source_quote="Leaf area index was measured.",
                                      scope_comparison="Outside selected target.")])
        self.assertTrue(any("full scope cannot exclude" in x for x in self.result()["blockers"]))

    def test_generic_exclusion_label_is_not_a_measurement(self):
        for label in ("Other", "non_target_outcomes", "out_of_scope", "unknown", "范围外"):
            with self.subTest(label=label):
                self.inventory([self.source(outcome_family=label)])
                self.assertTrue(any("actual measurement" in x for x in self.result()["blockers"]))

    def test_active_source_must_belong_to_whole_listed_scope(self):
        for label in ("Runoff", "Yield;Runoff", "Rainfall"):
            with self.subTest(label=label):
                self.inventory([self.source(outcome_family=label, in_scope="yes", coverage_status="complete")])
                self.assertTrue(any("listed scope" in x for x in self.result()["blockers"]))

    def test_reviewed_baseline_context_passes_with_preserved_evidence(self):
        self.inventory([self.source()])
        self.decisions([self.decision()])
        before = {p: p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        self.assert_clean()
        self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_arbitrary_reason_cannot_replace_quote_with_context(self):
        self.inventory([self.source(notes="baseline")])
        self.decisions([self.decision(source_quote="Yield was 10500 kg/ha.", notes="baseline")])
        self.assertTrue(any("source_quote lacks" in x for x in self.result()["blockers"]))
        self.decisions([self.decision(source_quote="")])
        self.assertTrue(self.result()["blockers"])

    def test_unclear_unit_missing_sd_and_identity_are_not_exclusion_bases(self):
        self.inventory([self.source()])
        for basis in ("unit_unresolved", "unknown", "missing_sd", "pending", "unidentified_treatment", []):
            with self.subTest(basis=basis):
                self.decisions([self.decision(exclusion_basis=basis)])
                self.assertTrue(self.result()["errors"])

    def test_context_decision_requires_matching_identity_and_actual_evidence(self):
        self.inventory([self.source()])
        for field, value in (("source_pdf_page", "3"), ("evidence_image", "source/missing.png"),
                             ("evidence_image", "../outside.png"), ("outcome_families", ["Yield"]),
                             ("outcome_families", "SOC"), ("source_id", "UNKNOWN")):
            with self.subTest(field=field):
                self.decisions([self.decision(**{field: value})])
                self.assertTrue(self.result()["errors"])

    def test_pending_review_or_missing_locator_does_not_justify_exclusion(self):
        self.inventory([self.source()])
        for field, value in (("reviewer", ""), ("review_status", "pending"), ("source_locator", "")):
            with self.subTest(field=field):
                self.decisions([self.decision(**{field: value})])
                self.assertTrue(self.result()["blockers"])

    def test_historical_secondary_requires_cited_year_and_context(self):
        self.inventory([self.source(outcome_family="Historical_secondary_yield")])
        decision = self.decision(outcome_families=["Yield"], exclusion_basis="historical_secondary",
                                 source_quote="Previous work reported higher yields.")
        self.decisions([decision])
        self.assertTrue(any("cited source year" in x for x in self.result()["blockers"]))
        decision["source_quote"] = "Griffith et al. (1990) reported higher yields."
        self.decisions([decision])
        self.assert_clean()

    def test_simulated_target_context_requires_explicit_simulated_quote(self):
        self.inventory([self.source(outcome_family="Yield model output")])
        self.decisions([self.decision(outcome_families=["Yield"], exclusion_basis="simulated",
                                      source_quote="The simulated yield was 3318 kg/ha.")])
        self.assert_clean()

    def test_observational_exclusion_cannot_override_inclusion_scope(self):
        self.manifest["include_observational"] = True
        self.write("scope_manifest.json", self.manifest)
        self.write("paper_review.json", dict(scope_contract_version="1", include_observational=True))
        self.inventory([self.source(outcome_family="Yield")])
        self.decisions([self.decision(outcome_families=["Yield"], exclusion_basis="observational_excluded",
                                      source_quote="A farmer survey recorded yield.")])
        self.assertTrue(any("included by the frozen scope" in x for x in self.result()["errors"]))

    def test_orphan_duplicate_and_active_source_decisions_are_rejected(self):
        self.inventory([self.source()])
        self.decisions([self.decision(), self.decision()])
        self.assertTrue(self.result()["errors"])
        self.decisions([self.decision()])
        self.inventory([self.source(in_scope="yes", coverage_status="complete")])
        self.assertTrue(self.result()["errors"])

    def test_exclusion_never_retains_active_core_observation_links(self):
        self.inventory([self.source(arm_observation_ids="AO1")])
        self.decisions([self.decision()])
        self.assertTrue(any("core observation" in x for x in self.result()["errors"]))

    def test_malformed_json_and_decision_structure_return_errors(self):
        (self.folder / "scope_manifest.json").write_text("{", encoding="utf-8")
        self.assertTrue(self.result()["errors"])
        self.write("scope_manifest.json", self.manifest)
        self.write("source_scope_decisions.json", dict(format="wrong", decisions={}))
        self.assertTrue(self.result()["errors"])
        self.decisions(["not-an-object"])
        self.assertTrue(self.result()["errors"])


if __name__ == "__main__":
    unittest.main()
