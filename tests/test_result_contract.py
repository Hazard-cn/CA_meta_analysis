"""Source-result regression fixtures; no actual paper extraction or source claim."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import test_validation as fixtures
from evidence_contract import SIDECAR_HEADERS, TABLES
from source_result_contract import RESULT_HEADERS, rounding_matches, scaled_equal, validate_result_contract
from validate_extraction import read_csv, validate_paper

PACKAGE = Path(__file__).resolve().parents[1]
DEV = PACKAGE / "tests" / "result_contract_temp"


class ResultContractTests(unittest.TestCase):
    def setUp(self):
        # Parent-authorized fallback applies only to this new package, never old
        # results or reports/data currently undergoing migration.
        try:
            DEV.mkdir(parents=True, exist_ok=True)
            self.temp = tempfile.TemporaryDirectory(prefix="ledger_", dir=DEV)
        except PermissionError:
            self.temp = tempfile.TemporaryDirectory(prefix="ledger_", dir=PACKAGE / "tests")
        self.base = Path(self.temp.name)
        self.paper = fixtures.complete_fixture(self.base)
        self.activate()

    def tearDown(self):
        path = self.base.resolve()
        assert path.is_relative_to(DEV.resolve()) or path.is_relative_to((PACKAGE / "tests").resolve())
        self.temp.cleanup()

    def rows(self, name):
        return read_csv(self.paper / f"{name}.csv")[1]

    def put(self, name, rows):
        header = SIDECAR_HEADERS.get(name) or read_csv(self.paper / f"{name}.csv")[0]
        fixtures.csv_write(self.paper / f"{name}.csv", header, rows)

    def edit(self, name, field, value, index=0):
        fixtures.modify(self.paper, name, field, value, index)

    def activate(self):
        review = json.loads((self.paper / "paper_review.json").read_text())
        review.update(release_version="2.3.1", review_contract_version="2.3",
                      source_result_ledger_complete=True, source_result_inventory_complete=True)
        (self.paper / "paper_review.json").write_text(json.dumps(review), encoding="utf-8")
        core, ev = self.rows("arm_observations")[0], self.rows("observation_evidence")[0]
        core["measurement_method"] = "weighed dry grain harvest"
        self.put("arm_observations", [core])
        types = dict.fromkeys(RESULT_HEADERS["observation_result_types"], "")
        types.update(arm_observation_id=core["arm_observation_id"], result_type="mean", approximate="no",
                     denominator="per hectare of sampled plot", definition="Source-specific dry grain yield measured per hectare.",
                     source_locator="PDF1 Table1 measured yield", evidence_image=ev["evidence_image"],
                     review_status="reviewed", reviewer="synthetic-reviewer")
        ledger = dict.fromkeys(RESULT_HEADERS["source_result_ledger"], "")
        ledger.update(result_id="R1", source_id="SRC1", paper_id=self.paper.name, source_locator="PDF1 Table1 measured yield",
                      evidence_image=ev["evidence_image"], value_raw=core["value_raw"], value_reported=core["mean_value"],
                      unit_reported=core["unit_reported"], result_type="mean", approximate="no", denominator=types["denominator"],
                      definition_id=ev["definition_id"], measurement_basis=ev["measurement_basis"],
                      measurement_method=core["measurement_method"], treatment_scope_id=core["arm_id"],
                      time_basis="named harvest season 2020", depth_basis="not_applicable: grain harvest",
                      statistic_level=ev["statistic_level"], disposition="core", arm_observation_id=core["arm_observation_id"],
                      review_status="reviewed", reviewer="synthetic-reviewer")
        self.put("source_result_ledger", [ledger])
        self.put("observation_result_types", [types])
        self.put("source_result_relations", [])

    def duplicate(self, value="1", kind="exact_duplicate", increment="", factor="1", unit=None):
        inv = self.rows("source_inventory")
        inv.append(dict(inv[0], source_id="SRC2", source_kind="text", table_figure_id="Abstract"))
        self.put("source_inventory", inv)
        ledger = self.rows("source_result_ledger")
        ledger.append(dict(ledger[0], result_id="R2", source_id="SRC2", source_locator="PDF1 Abstract exact cross-reference",
                           value_reported=value, value_raw=value, unit_reported=unit or ledger[0]["unit_reported"],
                           disposition="duplicate", reference_result_id="R1", relation_id="REL1"))
        self.put("source_result_ledger", ledger)
        relation = dict.fromkeys(RESULT_HEADERS["source_result_relations"], "")
        relation.update(relation_id="REL1", result_id="R2", reference_result_id="R1", relation_type=kind,
                        value_scale_factor=factor, rounding_increment=increment,
                        rounding_mode="nearest_half_up" if increment else "",
                        precision_evidence="Source explicitly reports this precision and original-unit conversion.",
                        identity_evidence="Source explicitly refers to the same table row, time, depth and measurement procedure.",
                        source_locator="PDF1 Abstract cross-reference", evidence_image=ledger[0]["evidence_image"],
                        review_status="reviewed", reviewer="synthetic-reviewer")
        self.put("source_result_relations", [relation])

    def report(self):
        return validate_paper(self.paper)

    def contract_only(self):
        errors, blockers, warnings = [], [], []
        sidecars = {name: self.rows(name) for name in SIDECAR_HEADERS}
        def check_file(value, label):
            if not value or not (self.paper / value).is_file():
                blockers.append(label + ": missing evidence")
                return False
            return True
        pairs = validate_result_contract(self.paper, {name: self.rows(name) for name in TABLES}, sidecars,
                                         json.loads((self.paper / "paper_review.json").read_text()), True,
                                         errors, blockers, warnings, check_file)
        return errors, blockers, pairs

    def test_complete_current_result_has_bidirectional_accounting(self):
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertEqual(r["review_contract_version"], "2.3")
        self.assertFalse(r["analysis_ready"])

    def test_missing_ledger_does_not_complete(self):
        (self.paper / "source_result_ledger.csv").unlink()
        r = self.report()
        self.assertFalse(r["extraction_complete"])
        self.assertTrue(any("primary ledger" in x for x in r["blockers"]))

    def test_frozen_task_marker_prevents_review_version_downgrade(self):
        review = json.loads((self.paper / "paper_review.json").read_text())
        for key in ("release_version", "review_contract_version"):
            review.pop(key)
        (self.paper / "paper_review.json").write_text(json.dumps(review))
        (self.paper / "task_paths.json").write_text(json.dumps({"release_version": "2.3.1", "review_contract_version": "2.3"}))
        self.assertTrue(any("new v2.3 run" in x for x in self.report()["errors"]))

    def test_false_review_declaration_blocks_completion(self):
        review = json.loads((self.paper / "paper_review.json").read_text())
        review["source_result_inventory_complete"] = False
        (self.paper / "paper_review.json").write_text(json.dumps(review))
        self.assertFalse(self.report()["extraction_complete"])

    def test_exact_duplicate_accepts_secondary_source_without_old_sidecar(self):
        self.duplicate()
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertEqual(r["row_counts"]["arm_observations"], 1)

    def test_valid_rounded_duplicate_preserves_source_approximation(self):
        self.edit("arm_observations", "mean_value", "1.04")
        self.edit("arm_observations", "value_raw", "1.04")
        self.edit("source_result_ledger", "value_reported", "1.04")
        self.edit("source_result_ledger", "value_raw", "1.04")
        self.duplicate(value="1.0", kind="rounded_duplicate", increment="0.1")
        self.edit("source_result_ledger", "value_raw", "about 1.0", 1)
        self.edit("source_result_ledger", "approximate", "yes", 1)
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)

    def test_different_units_need_complete_identity_not_just_conversion(self):
        self.duplicate(value="0.1", factor="0.1", unit="g m-2")
        self.edit("source_result_ledger", "measurement_basis", "separate one-square-metre plant sampling", 1)
        r = self.report()
        self.assertFalse(r["extraction_complete"])
        self.assertTrue(any("different measurement_basis" in x for x in r["blockers"]))

    def test_explicit_compatible_unit_conversion_can_link_same_measurement(self):
        self.duplicate(value="0.1", factor="0.1", unit="g m-2")
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)

    def test_unknown_depth_is_not_wildcard(self):
        self.duplicate()
        self.edit("source_result_ledger", "depth_basis", "unknown", 1)
        self.assertTrue(any("unknown depth_basis" in x for x in self.report()["blockers"]))

    def test_unknown_both_sides_still_not_duplicate_proof(self):
        self.duplicate()
        self.edit("source_result_ledger", "time_basis", "not_reported", 0)
        self.edit("source_result_ledger", "time_basis", "not_reported", 1)
        self.assertTrue(any("unknown time_basis" in x for x in self.report()["blockers"]))

    def test_exact_duplicate_has_no_relative_tolerance(self):
        self.duplicate(value="1.00000000001")
        self.assertTrue(any("exact values differ" in x for x in self.report()["blockers"]))

    def test_rounding_without_source_precision_is_not_complete(self):
        self.duplicate(kind="rounded_duplicate", increment="0.1")
        self.edit("source_result_relations", "precision_evidence", "")
        self.assertTrue(any("precision_evidence" in x for x in self.report()["blockers"]))

    def test_rounding_outside_finite_interval_rejected(self):
        self.duplicate(value="1.2", kind="rounded_duplicate", increment="0.1")
        self.assertTrue(any("finite rounding interval" in x for x in self.report()["blockers"]))

    def test_invalid_rounding_increment_is_not_a_tolerance(self):
        for bad in ("0", "-1", "NaN", "Infinity", ""):
            with self.subTest(bad=bad):
                self.assertFalse(rounding_matches("1.04", "1", "1", bad))

    def test_half_up_ties_for_positive_negative_and_zero(self):
        self.assertTrue(rounding_matches("1.05", "1", "1.1", "0.1"))
        self.assertFalse(rounding_matches("1.05", "1", "1.0", "0.1"))
        self.assertTrue(rounding_matches("-1.05", "1", "-1.1", "0.1"))
        self.assertFalse(rounding_matches("-1.05", "1", "-1.0", "0.1"))
        self.assertFalse(rounding_matches("0.05", "1", "0", "0.1"))
        self.assertTrue(rounding_matches("0.049", "1", "0", "0.1"))

    def test_nonfinite_ledger_value_is_structure_error(self):
        self.edit("source_result_ledger", "value_reported", "NaN")
        self.assertTrue(any("must be finite" in x for x in self.report()["errors"]))

    def test_zero_is_a_value_not_missing(self):
        self.edit("arm_observations", "mean_value", "0")
        self.edit("arm_observations", "value_raw", "0")
        self.edit("source_result_ledger", "value_reported", "0")
        self.edit("source_result_ledger", "value_raw", "0")
        self.assertTrue(self.report()["extraction_complete"], self.report())

    def test_duplicate_chain_is_rejected(self):
        self.duplicate()
        self.edit("source_result_ledger", "disposition", "duplicate")
        self.assertTrue(any("chains/cycles" in x for x in self.report()["errors"]))

    def test_orphan_relation_rejected(self):
        self.duplicate()
        self.edit("source_result_relations", "reference_result_id", "MISSING")
        self.assertTrue(any("orphan relation" in x for x in self.report()["errors"]))

    def test_result_relation_requires_actual_source_review(self):
        self.duplicate()
        self.edit("source_result_relations", "review_status", "pending")
        self.assertFalse(self.report()["extraction_complete"])

    def test_duplicate_ledger_pk_rejected(self):
        self.put("source_result_ledger", self.rows("source_result_ledger") * 2)
        self.assertTrue(any("duplicate result_id" in x for x in self.report()["errors"]))

    def test_core_cannot_lose_approximate_marker(self):
        self.edit("source_result_ledger", "value_raw", "about 1")
        self.assertTrue(any("qualifier was lost" in x for x in self.report()["errors"]))

    def make_ratio(self, kind="composition_ratio"):
        for name in ("source_result_ledger", "observation_result_types"):
            self.edit(name, "result_type", kind)
            self.edit(name, "approximate", "yes")
            self.edit(name, "denominator", "total reported pool in the same treatment and depth")
        self.edit("source_result_ledger", "value_raw", "about 1")

    def test_composition_ratio_is_retained_as_core_with_denominator(self):
        self.make_ratio()
        errors, blockers, pairs = self.contract_only()
        self.assertEqual(errors, [])
        self.assertEqual(blockers, [])
        self.assertEqual(len(self.rows("arm_observations")), 1)

    def test_ratio_cannot_be_disposed_as_auxiliary(self):
        self.make_ratio()
        self.edit("source_result_ledger", "disposition", "auxiliary")
        self.assertTrue(any("disposition must be" in x for x in self.report()["errors"]))

    def test_numeric_ratio_cannot_use_no_extractable_mean(self):
        self.make_ratio()
        self.edit("source_inventory", "coverage_status", "no_extractable_mean")
        self.assertTrue(any("contradicts no-numeric" in x for x in self.report()["blockers"]))

    def test_ratio_denominator_unknown_blocks_completion(self):
        self.make_ratio()
        self.edit("source_result_ledger", "denominator", "unknown")
        self.edit("observation_result_types", "denominator", "unknown")
        self.assertTrue(any("denominator must be" in x for x in self.report()["blockers"]))

    def test_relative_contrast_cannot_pretend_to_be_single_arm_mean(self):
        self.make_ratio("relative_contrast")
        self.assertTrue(any("reported_contrast scope" in x for x in self.report()["errors"]))

    def test_relative_contrast_scope_does_not_invent_averaging(self):
        self.make_ratio("relative_contrast")
        scope = dict.fromkeys(SIDECAR_HEADERS["arm_scopes"], "")
        scope.update(scope_id="SCOPE-RATIO", paper_id=self.paper.name, experiment_id="A9999-E1",
                     scope_type="reported_contrast", statistic_level="reported_contrast", scope_label="Source reported relative comparison",
                     member_arm_ids=json.dumps(["A9999-T", "A9999-C"]), averaged_over_factors="[]",
                     source_definition="Reported treatment relative to comparator; denominator is comparator pool; no averaging invented.",
                     source_pdf_page="1", source_locator="PDF1 result ratio", evidence_image="source/pages/page_0001.png",
                     dependency_group_id="D1", review_status="reviewed", reviewer="synthetic-reviewer")
        self.put("arm_scopes", [scope])
        self.edit("arm_observations", "arm_id", "SCOPE-RATIO")
        self.edit("source_result_ledger", "treatment_scope_id", "SCOPE-RATIO")
        for name in ("source_result_ledger", "observation_evidence"):
            self.edit(name, "statistic_level", "reported_contrast")
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)

    def test_same_arm_temporal_contrast_needs_no_invented_second_arm(self):
        self.test_relative_contrast_scope_does_not_invent_averaging()
        self.edit("arm_scopes", "member_arm_ids", json.dumps(["A9999-T"]))
        self.edit("arm_scopes", "source_definition", "Same treatment measured at current time relative to an explicitly identified earlier baseline.")
        self.edit("source_result_ledger", "time_basis", "current harvest 2020 versus explicitly reported baseline 2018")
        for name in ("source_result_ledger", "observation_result_types"):
            self.edit(name, "denominator", "same treatment measured baseline value in 2018")
        self.edit("observation_result_types", "definition", "Relative change of the same treatment's value in 2020 against its reported 2018 baseline.")
        self.assertTrue(self.report()["extraction_complete"], self.report())

    def test_unknown_temporal_contrast_baseline_stays_pending(self):
        self.test_same_arm_temporal_contrast_needs_no_invented_second_arm()
        self.edit("source_result_ledger", "time_basis", "baseline time unknown")
        self.assertTrue(any("comparison time/baseline" in x for x in self.report()["blockers"]))

    def test_each_duplicate_result_needs_its_own_relation(self):
        self.duplicate()
        ledger = self.rows("source_result_ledger")
        ledger.append(dict(ledger[1], result_id="R3", relation_id="REL_MISSING"))
        self.put("source_result_ledger", ledger)
        self.assertTrue(any("result R3: duplicate disposition lacks" in x for x in self.report()["blockers"]))

    def test_exact_conversion_does_not_round_at_default_decimal_precision(self):
        self.assertTrue(scaled_equal("1.00000000000000000000000000001", "10", "10.0000000000000000000000000001"))
        self.assertFalse(scaled_equal("1.00000000000000000000000000001", "10", "10"))

    def printed_mean_graph_sd(self):
        bundle = fixtures.ValidationTests.digitization_fixture(self, printed_mean=True)
        self.activate()
        inventory = self.rows("source_inventory")
        inventory.append(dict(inventory[0], source_id="SRC-SD", source_kind="figure_digitized",
                              table_figure_id="Figure 1", evidence_image="figure_bundle/panel.png"))
        self.put("source_inventory", inventory)
        return bundle

    def test_v23_precision_flags_must_reach_core_and_sidecar(self):
        self.printed_mean_graph_sd()
        r = self.report()
        self.assertEqual(r["errors"], [])
        self.assertTrue(any("precision" in x for x in r["blockers"]), r)
        self.assertFalse(any("SRC-SD: in-scope numeric source" in x for x in r["blockers"]), r)

    def test_reviewed_sd_precision_does_not_require_inventing_second_mean(self):
        from graph_precision import BOUNDS_INTERPRETATION, derive_precision_records, required_flags_for_link
        bundle = self.printed_mean_graph_sd()
        expected = derive_precision_records(bundle)[0]
        link = self.rows("observation_digitization_links")[0]
        flags = required_flags_for_link(expected, link)
        self.assertTrue(flags)
        note = " ".join("[" + flag + "]" for flag in flags)
        self.edit("arm_observations", "extraction_notes", note)
        precision = dict(arm_observation_id=link["arm_observation_id"], digitization_id=link["digitization_id"],
                         point_id=link["point_id"], precision_flags=json.dumps(flags), evidence_reference=expected["evidence_reference"],
                         precision_note=note, bounds_interpretation=BOUNDS_INTERPRETATION, review_status="reviewed", reviewer="synthetic-reviewer")
        self.put("observation_precision", [precision])
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertEqual(len(self.rows("source_result_ledger")), 1)
        self.assertEqual(len(self.rows("arm_observations")), 1)

    def test_distinct_measurements_can_both_be_core(self):
        core = self.rows("arm_observations")
        core.append(dict(core[0], arm_observation_id="A9999-O2", measurement_method="independent quadrat harvest"))
        self.put("arm_observations", core)
        ev = self.rows("observation_evidence")
        ev.append(dict(ev[0], arm_observation_id="A9999-O2", measurement_basis="quadrat sample"))
        self.put("observation_evidence", ev)
        types = self.rows("observation_result_types")
        types.append(dict(types[0], arm_observation_id="A9999-O2"))
        self.put("observation_result_types", types)
        ledger = self.rows("source_result_ledger")
        ledger.append(dict(ledger[0], result_id="R2", arm_observation_id="A9999-O2", measurement_basis="quadrat sample", measurement_method="independent quadrat harvest"))
        self.put("source_result_ledger", ledger)
        self.edit("source_inventory", "arm_observation_ids", "A9999-O1;A9999-O2")
        errors, blockers, _ = self.contract_only()
        self.assertEqual(errors, [])
        self.assertEqual(blockers, [])

    def test_identical_measurement_cannot_be_counted_twice_as_core(self):
        self.test_distinct_measurements_can_both_be_core()
        self.edit("source_result_ledger", "measurement_basis", "dry matter", 1)
        self.edit("source_result_ledger", "measurement_method", self.rows("arm_observations")[0]["measurement_method"], 1)
        self.assertTrue(any("multiple core results" in x for x in self.contract_only()[1]))

    def test_pending_result_remains_incomplete_without_structure_error(self):
        self.edit("source_result_ledger", "disposition", "pending")
        self.assertFalse(self.report()["extraction_complete"])
        self.assertTrue(any("numeric result remains pending" in x for x in self.report()["blockers"]))

    def test_explicit_unknown_method_spellings_never_establish_duplicate_identity(self):
        self.duplicate()
        aliases = ["unknown", "not_reported", "not reported", "not explicitly reported", "not-clearly-reported",
                   "unreported", "not available", "not specified", "not known", "not provided", "not stated",
                   "not determined", "undetermined", "NR", "N/R", "N.R.", "NA", "N/A", "N.A.",
                   "未报告", "未说明", "未提供", "未记载", "未知", "不明", "未決", "未决", "method_unspecified"]
        for alias in aliases:
            with self.subTest(alias=alias):
                self.edit("arm_observations", "measurement_method", alias)
                for index in (0, 1):
                    self.edit("source_result_ledger", "measurement_method", alias, index)
                errors, blockers, accepted = self.contract_only()
                self.assertEqual(errors, [])
                self.assertEqual(accepted, set())
                self.assertTrue(any("unknown measurement_method" in x for x in blockers), blockers)

    def test_core_blank_method_and_explicit_unknown_ledger_is_valid_draft(self):
        self.edit("arm_observations", "measurement_method", "")
        self.edit("source_result_ledger", "measurement_method", "not explicitly reported")
        r = self.report()
        self.assertEqual(r["errors"], [])
        self.assertTrue(r["structure_valid"])
        self.assertFalse(r["extraction_complete"])
        self.assertTrue(any("measurement_method identity is explicitly unknown" in x for x in r["blockers"]))

    def test_core_unknown_method_and_blank_ledger_does_not_force_fabrication(self):
        self.edit("arm_observations", "measurement_method", "NR")
        self.edit("source_result_ledger", "measurement_method", "")
        r = self.report()
        self.assertEqual(r["errors"], [])
        self.assertTrue(any("measurement_method identity missing" in x for x in r["blockers"]))

    def test_unknown_primary_method_alone_remains_incomplete(self):
        self.edit("arm_observations", "measurement_method", "unknown")
        self.edit("source_result_ledger", "measurement_method", "unknown")
        r = self.report()
        self.assertEqual(r["errors"], [])
        self.assertFalse(r["extraction_complete"])

    def test_known_method_disagreement_is_still_structure_error(self):
        self.edit("source_result_ledger", "measurement_method", "independent quadrat harvest")
        self.assertTrue(any("primary measurement basis/method" in x for x in self.report()["errors"]))

    def test_unknown_method_cannot_hide_a_known_method_conflict(self):
        self.edit("source_result_ledger", "measurement_method", "not reported")
        self.assertTrue(any("primary measurement basis/method" in x for x in self.report()["errors"]))

    def test_justified_not_applicable_is_not_an_unknown_wildcard(self):
        self.duplicate()
        # The fixture records depth as explicitly not applicable to grain harvest.
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)

    def test_range_without_reported_point_value_remains_valid_pending_draft(self):
        self.edit("source_result_ledger", "value_raw", "between 5 and 7")
        self.edit("source_result_ledger", "value_reported", "")
        self.edit("source_result_ledger", "disposition", "pending")
        r = self.report()
        self.assertEqual(r["errors"], [])
        self.assertFalse(r["extraction_complete"])
        self.assertTrue(any("numeric result remains pending" in x for x in r["blockers"]))


if __name__ == "__main__":
    unittest.main()
