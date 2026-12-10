"""Source-bound annotation checks, including unresolved means and separate cells."""
from __future__ import annotations
import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from numeric_contract import (normalize_significance_marker, parse_printed_number,
    validate_numeric_contract, validate_significance_contract)
import test_visual_contract as visual_fixtures


def fixture(raw="23.8a", marker="a", mean="23.8"):
    core = dict(arm_observation_id="O1", value_raw=raw, mean_value=mean,
        unit_reported="kg ha-1", unit_standard="kg ha-1", unit_conversion_factor="1",
        uncertainty_value="", uncertainty_type="none", significance_letter=marker,
        row_context="Zero tillage", column_context="Yield 2010")
    ev = dict(source_kind="table", value_scale="reported", uncertainty_scale="none")
    ledger = dict(value_raw=raw, value_reported=mean, unit_reported="kg ha-1", approximate="no")
    return core, ev, ledger


def separate_evidence(core, role="separate_column"):
    marker = core["significance_letter"]
    binding = {key: core[key] for key in ("value_raw", "row_context", "column_context")}
    binding.update(marker_role=role, significance_cell_raw=marker,
        significance_cell_locator="Table 2, zero tillage row, grouping column",
        source_quote="Letters in the adjacent column group the yield means.")
    return dict(table="arm_observations", record_id=core["arm_observation_id"],
        field="significance_letter", reported_value=marker, normalized_value=marker,
        definition=json.dumps(binding), source_pdf_page="3", source_locator="Table 2",
        evidence_image="source/page_3.png", review_status="reviewed", reviewer="reader")


class SignificanceContractTests(unittest.TestCase):
    def assert_clean(self, result):
        self.assertEqual(result, {"errors": [], "blockers": []})

    def test_audit_probe_letter_mismatch_fails(self):
        self.assertTrue(validate_numeric_contract(*fixture(marker="b"))["blockers"])

    def test_same_letter_is_clean(self):
        self.assert_clean(validate_numeric_contract(*fixture()))

    def test_case_is_not_erased(self):
        self.assertTrue(validate_numeric_contract(*fixture(marker="A"))["blockers"])

    def test_superscript_maps_letters_only(self):
        for raw, marker in (("23.8ᵃ", "a"), ("23.8ᴬ", "A"), ("23.8ᵃᵇ", "ab")):
            with self.subTest(raw=raw):
                self.assert_clean(validate_numeric_contract(*fixture(raw, marker)))
        self.assertIsNone(normalize_significance_marker("a²"))

    def test_superscript_numeral_never_becomes_numeric_or_letter(self):
        for raw in ("23.8²", "23.8ᵃ²", "23.8⁻¹"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_printed_number(raw)["status"], "unresolved")
                self.assertTrue(validate_numeric_contract(*fixture(raw, "", ""))["blockers"])

    def test_stars_preserved_not_inferred_as_variance(self):
        for raw, marker in (("23.8*", "*"), ("23.8***", "***"), ("23.8a*", "a*"), ("23.8ᵃ**", "a**")):
            with self.subTest(raw=raw):
                self.assert_clean(validate_numeric_contract(*fixture(raw, marker)))
        self.assertTrue(validate_numeric_contract(*fixture("23.8a*", "a"))["blockers"])

    def test_scientific_e_not_a_group(self):
        self.assert_clean(validate_numeric_contract(*fixture("2.38e1", "")))
        self.assert_clean(validate_numeric_contract(*fixture("2.38e1a", "a")))
        for raw in ("23.8e", "23.8e+", "23.8e-", "23.8f", "23.8ᵉ", "23.8†"):
            with self.subTest(raw=raw):
                self.assertTrue(validate_numeric_contract(*fixture(raw, "", ""))["blockers"])

    def test_original_letters_not_sorted_or_collapsed(self):
        self.assertTrue(validate_numeric_contract(*fixture("23.8ab", "ba"))["blockers"])
        self.assertTrue(validate_numeric_contract(*fixture("23.8Aa", "aa"))["blockers"])

    def test_missing_mean_does_not_disable_letter_consistency(self):
        for mean in ("", "NaN"):
            with self.subTest(mean=mean):
                result = validate_numeric_contract(*fixture(marker="b", mean=mean))
                self.assertTrue(any("annotation disagrees" in issue for issue in result["blockers"]))

    def test_missing_letter_is_pending_even_if_mean_missing(self):
        for mean in ("", "23.8"):
            result = validate_numeric_contract(*fixture(marker="", mean=mean))
            self.assertTrue(any("significance_letter is blank" in issue for issue in result["blockers"]))

    def test_annotation_after_uncertainty_is_preserved(self):
        core, ev, ledger = fixture("23.8 ± 1.2ᵃ")
        core.update(uncertainty_value="1.2", uncertainty_type="SD")
        ev["uncertainty_scale"] = "reported"
        self.assert_clean(validate_numeric_contract(core, ev, ledger))
        core["significance_letter"] = "b"
        self.assertTrue(validate_numeric_contract(core, ev, ledger)["blockers"])

    def test_different_annotations_are_not_combined_or_selected(self):
        for marker in ("", "a", "b", "ab"):
            core, ev, ledger = fixture("23.8a ± 1.2b", marker)
            self.assertTrue(validate_significance_contract(core, ev, ledger)["blockers"])

    def test_different_annotations_can_be_source_role_bound(self):
        core, ev, ledger = fixture("23.8a ± 1.2b", "a")
        evrow = separate_evidence(core, "mean_annotation")
        self.assert_clean(validate_significance_contract(core, ev, ledger, significance_evidence=evrow))
        core["significance_letter"] = "b"
        self.assertTrue(validate_significance_contract(core, ev, ledger, significance_evidence=evrow)["blockers"])

    def test_identical_annotations_on_mean_and_error_allowed(self):
        core, ev, ledger = fixture("23.8a ± 1.2a")
        self.assert_clean(validate_significance_contract(core, ev, ledger))

    def test_separate_column_needs_bound_evidence(self):
        core, ev, ledger = fixture("23.8")
        self.assertTrue(validate_significance_contract(core, ev, ledger)["blockers"])
        self.assert_clean(validate_significance_contract(core, ev, ledger,
            significance_evidence=separate_evidence(core)))

    def test_bare_reviewed_status_is_not_source_evidence(self):
        core, ev, ledger = fixture("23.8")
        for row in ({"review_status": "reviewed"}, {"teacher_approved": True}):
            self.assertTrue(validate_significance_contract(core, ev, ledger, significance_evidence=row)["blockers"])

    def test_evidence_requires_each_source_field(self):
        core, ev, ledger = fixture("23.8")
        original = separate_evidence(core)
        for field in original:
            with self.subTest(field=field):
                modified = dict(original)
                modified.pop(field)
                self.assertTrue(validate_significance_contract(core, ev, ledger,
                    significance_evidence=modified)["blockers"])

    def test_wrong_source_cell_binding_and_duplicate_evidence_fail(self):
        core, ev, ledger = fixture("23.8")
        original = separate_evidence(core)
        for field, changed in (("value_raw", "23.6"), ("row_context", "Conventional tillage"),
                ("column_context", "Yield 2011"), ("significance_cell_raw", "b"),
                ("source_quote", ""), ("significance_cell_locator", ""), ("marker_role", "teacher_approved")):
            with self.subTest(field=field):
                binding = json.loads(original["definition"])
                binding[field] = changed
                row = dict(original, definition=json.dumps(binding))
                self.assertTrue(validate_significance_contract(core, ev, ledger,
                    significance_evidence=row)["blockers"])
        self.assertTrue(validate_significance_contract(core, ev, ledger,
            significance_evidence=[original, original])["blockers"])

    def test_reviewed_row_cannot_override_direct_mismatch(self):
        core, ev, ledger = fixture(marker="b")
        self.assertTrue(validate_significance_contract(core, ev, ledger,
            significance_evidence=separate_evidence(core))["blockers"])

    def test_ledger_disagreement_detected(self):
        core, ev, ledger = fixture()
        ledger["value_raw"] = "23.8b"
        self.assertTrue(validate_significance_contract(core, ev, ledger)["blockers"])
        ledger["value_raw"] = "23.8"
        self.assertTrue(validate_significance_contract(core, ev, ledger)["blockers"])

    def test_annotations_cannot_shift_position_between_core_and_ledger(self):
        core, ev, ledger = fixture("23.8a ± 1.2")
        ledger["value_raw"] = "23.8 ± 1.2a"
        self.assertTrue(validate_significance_contract(core, ev, ledger)["blockers"])

    def test_source_role_evidence_cannot_erase_ledger_marker_conflict(self):
        core, ev, ledger = fixture("23.8a ± 1.2b")
        ledger["value_raw"] = "23.8a ± 1.2c"
        self.assertTrue(validate_significance_contract(core, ev, ledger,
            significance_evidence=separate_evidence(core, "mean_annotation"))["blockers"])

    def test_nonprinted_mean_not_parsed_as_printed_value(self):
        core, ev, ledger = fixture("Digitized curve point P7", "")
        ev["source_kind"] = "figure_digitized"
        self.assert_clean(validate_numeric_contract(core, ev, ledger))
        core["significance_letter"] = "a"
        self.assertTrue(validate_significance_contract(core, ev, ledger)["blockers"])
        self.assert_clean(validate_significance_contract(core, ev, ledger,
            significance_evidence=separate_evidence(core, "figure_label")))

    def test_missing_value_prose_not_treated_as_printed_annotation(self):
        core, ev, _ = fixture("not reported", "", "")
        self.assert_clean(validate_significance_contract(core, ev))

    def test_unsupported_approximate_annotation_stays_pending_without_mean_or_ledger(self):
        for raw in ("~23.8e", "approximately 23.8ᵉ", "约23.8²"):
            core, ev, _ = fixture(raw, "", "")
            self.assertTrue(validate_significance_contract(core, ev)["blockers"])

    def test_source_footnote_is_preserved_without_inventing_significance_group(self):
        core, ev, ledger = fixture("2986 ± 206ᵃ", "", "2986")
        row = separate_evidence(core, "source_footnote")
        binding = json.loads(row["definition"])
        binding.update(significance_cell_raw="ᵃ", source_quote="The ± values reported in the table represent one standard deviation.")
        row.update(reported_value="ᵃ", normalized_value="", definition=json.dumps(binding))
        self.assert_clean(validate_significance_contract(core, ev, ledger, significance_evidence=row))
        self.assertEqual(core["value_raw"], "2986 ± 206ᵃ")
        core["significance_letter"] = "a"
        self.assertTrue(validate_significance_contract(core, ev, ledger, significance_evidence=row)["blockers"])

    def test_footnote_evidence_cannot_remove_a_different_raw_marker(self):
        core, ev, ledger = fixture("2986 ± 206ᵇ", "", "2986")
        row = separate_evidence(core, "source_footnote")
        binding = json.loads(row["definition"])
        binding.update(significance_cell_raw="ᵃ", source_quote="a defines a standard deviation.")
        row.update(reported_value="ᵃ", normalized_value="", definition=json.dumps(binding))
        self.assertTrue(validate_significance_contract(core, ev, ledger, significance_evidence=row)["blockers"])

    def test_checked_evidence_does_not_mutate_raw(self):
        items = fixture("23.8")
        row = separate_evidence(items[0])
        before = copy.deepcopy((items, row))
        validate_numeric_contract(*items, significance_evidence=row)
        self.assertEqual((items, row), before)


class SignificanceValidatorIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fx = visual_fixtures.VisualContractTests()
        self.fx.setUp()

    def tearDown(self):
        self.fx.tearDown()

    def test_original_a_separate_b_cannot_complete(self):
        for table, field, value in (("arm_observations", "value_raw", "1a"),
                ("source_result_ledger", "value_raw", "1a"),
                ("arm_observations", "significance_letter", "b")):
            self.fx.edit(table, field, value)
        report = self.fx.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("annotation disagrees" in issue for issue in report["blockers"]))

    def test_original_a_separate_a_can_complete(self):
        for table, field, value in (("arm_observations", "value_raw", "1a"),
                ("source_result_ledger", "value_raw", "1a"),
                ("arm_observations", "significance_letter", "a")):
            self.fx.edit(table, field, value)
        report = self.fx.report()
        self.assertTrue(report["extraction_complete"], report)

    def add_bound_metadata(self, role="separate_column", raw_marker=None):
        core = self.fx.rows("arm_observations")[0]
        row = separate_evidence(core, role)
        row.update(source_pdf_page="1", source_locator="Figure 1 annotation cell", evidence_image=self.fx.image)
        if raw_marker is not None:
            binding = json.loads(row["definition"])
            binding["significance_cell_raw"] = raw_marker
            row.update(reported_value=raw_marker, definition=json.dumps(binding))
        self.fx.put("metadata_evidence", self.fx.rows("metadata_evidence") + [row])

    def test_separate_source_cell_evidence_reaches_all_numeric_call_sites(self):
        self.fx.edit("arm_observations", "significance_letter", "a")
        self.add_bound_metadata()
        report = self.fx.report()
        self.assertTrue(report["extraction_complete"], report)

    def test_footnote_evidence_reaches_all_numeric_call_sites(self):
        self.fx.edit("arm_observations", "value_raw", "1a")
        self.fx.edit("source_result_ledger", "value_raw", "1a")
        self.add_bound_metadata("source_footnote", "a")
        report = self.fx.report()
        self.assertTrue(report["extraction_complete"], report)

    def test_missing_mean_still_checks_marker_in_full_validator(self):
        self.fx.edit("arm_observations", "mean_value", "")
        self.fx.edit("arm_observations", "value_raw", "1a")
        self.fx.edit("source_result_ledger", "value_raw", "1a")
        self.fx.edit("arm_observations", "significance_letter", "b")
        report = self.fx.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("annotation disagrees" in issue for issue in report["blockers"]), report)


if __name__ == "__main__":
    unittest.main()
