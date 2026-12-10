"""Synthetic v2.5 numeric regressions; no paper or project data are edited."""
from __future__ import annotations

import copy
from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from numeric_contract import (parse_printed_number, validate_printed_value,
    validate_conversion_contract, validate_numeric_contract)
from source_result_contract import contract_required
import test_visual_contract as visual_fixtures


def example():
    core = dict(arm_observation_id="O1", value_raw="23.8", mean_value="23.8",
                unit_reported="kg ha-1", unit_standard="kg ha-1", unit_conversion_factor="1",
                uncertainty_value="", uncertainty_type="none")
    evidence = dict(source_kind="table", value_scale="reported", uncertainty_scale="none")
    return core, evidence


def conversion_evidence():
    return dict(table="arm_observations", record_id="O1", field="unit_conversion_factor",
                reported_value="1 custom_source = 2 custom_target", normalized_value="2",
                definition="1 custom_source = 2 custom_target; source-specific reviewed scale.",
                source_pdf_page="2", source_locator="PDF 2 explicit scale", evidence_image="source/page_2.png",
                review_status="reviewed", reviewer="independent-reader")


class NumericContractTests(unittest.TestCase):
    def assert_clean(self, result):
        self.assertEqual(result, {"errors": [], "blockers": []})

    def test_pure_numbers_signs_scientific_and_significance(self):
        for text, value in (("0", "0"), ("-2.7", "-2.7"), ("−2.7", "-2.7"),
                            ("+.5", ".5"), ("2.38e1", "23.8"), ("1.2E-3", ".0012"),
                            ("23.8a", "23.8"), ("23.8 ab", "23.8"), ("23.8**", "23.8")):
            with self.subTest(text=text):
                parsed = parse_printed_number(text)
                self.assertEqual(parsed["status"], "parsed")
                self.assertEqual(parsed["mean"], Decimal(value))

    def test_printed_plus_minus_preserves_uncertainty(self):
        for text in ("23.8 ± 1.2", "23.8a +/- 1.2b"):
            parsed = parse_printed_number(text)
            self.assertEqual(parsed["mean"], Decimal("23.8"))
            self.assertEqual(parsed["uncertainty"], Decimal("1.2"))

    def test_percent_is_reported_percent_not_automatic_fraction(self):
        self.assert_clean(validate_printed_value("23.8%", "23.8", "%"))
        self.assertTrue(validate_printed_value("23.8%", ".238", "%")["errors"])
        self.assertTrue(validate_printed_value("23.8%", "23.8", "proportion")["errors"])

    def test_approximation_never_licenses_a_different_transcribed_number(self):
        for text in ("about 23.8", "approximately 23.8", "≈23.8", "~23.8", "约23.8"):
            with self.subTest(text=text):
                self.assert_clean(validate_printed_value(text, "23.8", "kg/ha", approximate="yes"))
                self.assertTrue(validate_printed_value(text, "23.6", "kg/ha", approximate="yes")["errors"])
                self.assertTrue(validate_printed_value(text, "23.8", "kg/ha", approximate="no")["errors"])

    def test_ranges_inequalities_decimal_ambiguities_and_prose_stay_pending(self):
        for text in ("5-7", "5–7", "between 5 and 7", "<5", "≤5", ">=5", "1,23",
                     "23.8 or 238", "23..8", "23.8 (1.2)", "mean was 23.8", "1e", "1e+", "NaN", "∞",
                     "12kg", "12cm", "12mg", "12mm"):
            with self.subTest(text=text):
                self.assertEqual(parse_printed_number(text)["status"], "unresolved")
                result = validate_printed_value(text, "6", "kg/ha")
                self.assertEqual(result["errors"], [])
                self.assertTrue(result["blockers"])

    def test_raw_string_mismatch_audit_probe(self):
        core, ev = example()
        core["mean_value"] = "23.6"
        ledger = dict(value_raw="23.8", value_reported="23.6", unit_reported="kg ha-1", approximate="no")
        result = validate_numeric_contract(core, ev, ledger)
        self.assertTrue(any("core value_raw" in x for x in result["errors"]))
        self.assertTrue(any("ledger value_raw" in x for x in result["errors"]))

    def test_standard_scale_same_unit_factor_audit_probe(self):
        core, ev = example()
        core.update(value_raw="1", mean_value="1000", unit_conversion_factor="1000")
        ev["value_scale"] = "standard"
        ledger = dict(value_raw="1", value_reported="1", unit_reported="kg ha-1", approximate="no")
        result = validate_numeric_contract(core, ev, ledger)
        self.assertTrue(any("require factor=1" in x for x in result["errors"]))

    def test_same_unit_factor_checked_at_both_declared_scales(self):
        for scale in ("reported", "standard"):
            core, ev = example()
            core["unit_conversion_factor"] = "1000"
            ev["value_scale"] = scale
            self.assertTrue(validate_numeric_contract(core, ev)["errors"])

    def test_unit_spelling_aliases_preserve_case(self):
        for a, b in (("kg/ha", "kg ha⁻¹"), ("kg ha^-1", "kg ha-1"), ("Mg/ha", "t ha-1")):
            self.assert_clean(validate_conversion_contract(a, b, "1"))
            self.assertTrue(validate_conversion_contract(a, b, "1000")["errors"])
        self.assert_clean(validate_conversion_contract("Mg/ha", "mg ha-1", "1000000000"))
        self.assertTrue(validate_conversion_contract("Mg/ha", "mg ha-1", "1")["errors"])

    def test_safe_original_to_standard_scales(self):
        for a, b, factor in (("kg/ha", "Mg ha-1", ".001"), ("g m-2", "kg ha-1", "10"),
                             ("g C kg-1 soil", "mg C kg-1 soil", "1000"),
                             ("mm", "cm", ".1"), ("%", "proportion", ".01"),
                             ("L", "m3", ".001"), ("mL/s", "m3 s-1", ".000001"),
                             ("kg ha-1 mm-1", "Mg ha-1 mm-1", ".001"),
                             ("mm h-1", "mm d-1", "24")):
            with self.subTest(a=a, b=b):
                self.assert_clean(validate_conversion_contract(a, b, factor))
                self.assertTrue(validate_conversion_contract(a, b, "9")["errors"])

    def test_valid_standard_mean_and_reported_uncertainty_remain_separate(self):
        core, ev = example()
        core.update(value_raw="23800 ± 1200", mean_value="23.8", unit_standard="Mg/ha",
                    unit_conversion_factor=".001", uncertainty_value="1200", uncertainty_type="SD")
        ev.update(value_scale="standard", uncertainty_scale="reported")
        self.assert_clean(validate_numeric_contract(core, ev))

    def test_standard_uncertainty_multiplies_once_for_sd_and_square_for_variance(self):
        for kind, original, standard in (("SD", "1200", "1.2"), ("SE", "1200", "1.2"),
                                         ("VARIANCE", "1440000", "1.44")):
            with self.subTest(kind=kind):
                core, ev = example()
                core.update(value_raw=f"23800 ± {original}", mean_value="23.8", unit_standard="Mg/ha",
                            unit_conversion_factor=".001", uncertainty_value=standard, uncertainty_type=kind)
                ev.update(value_scale="standard", uncertainty_scale="standard")
                self.assert_clean(validate_numeric_contract(core, ev))
                core["uncertainty_value"] = "1440"
                self.assertTrue(validate_numeric_contract(core, ev)["errors"])

    def test_printed_uncertainty_is_not_silently_discarded_or_named_sd(self):
        core, ev = example()
        core["value_raw"] = "23.8 ± 1.2"
        self.assertTrue(validate_numeric_contract(core, ev)["blockers"])
        core["uncertainty_value"] = "1.2"
        core["uncertainty_type"] = "unclear"
        ev["uncertainty_scale"] = "reported"
        self.assertTrue(validate_numeric_contract(core, ev)["blockers"])

    def test_ledger_plus_minus_uncertainty_cannot_disappear_from_core(self):
        core, ev = example()
        ledger = dict(value_raw="23.8 ± 1.2", value_reported="23.8", unit_reported="kg ha-1", approximate="no")
        self.assertTrue(validate_numeric_contract(core, ev, ledger)["blockers"])
        core.update(uncertainty_value="1.2", uncertainty_type="SD")
        ev.update(uncertainty_scale="reported")
        self.assert_clean(validate_numeric_contract(core, ev, ledger))

    def test_core_approximation_cannot_disappear_from_ledger(self):
        core, ev = example()
        core["value_raw"] = "about 23.8"
        ledger = dict(value_raw="23.8", value_reported="23.8", unit_reported="kg ha-1", approximate="no")
        self.assertTrue(validate_numeric_contract(core, ev, ledger)["errors"])
        ledger["approximate"] = "yes"
        self.assert_clean(validate_numeric_contract(core, ev, ledger))

    def test_zero_negative_and_ratio_values_are_preserved(self):
        for number in ("0", "-2.3", ".6"):
            core, ev = example()
            core.update(value_raw=number, mean_value=number)
            self.assert_clean(validate_numeric_contract(core, ev))
        core, ev = example()
        core.update(value_raw="60%", mean_value=".6", unit_reported="%", unit_standard="proportion", unit_conversion_factor=".01")
        ev["value_scale"] = "standard"
        self.assert_clean(validate_numeric_contract(core, ev))

    def test_graph_description_is_not_treated_as_printed_mean(self):
        core, ev = example()
        core["value_raw"] = "Digitized point P7; no printed number"
        ev["source_kind"] = "figure_digitized"
        self.assert_clean(validate_numeric_contract(core, ev))
        self.assertTrue(validate_numeric_contract(core, ev, raw_is_printed=True)["blockers"])

    def test_graph_standard_values_still_require_valid_factor(self):
        core, ev = example()
        core.update(value_raw="Digitized point P7", unit_conversion_factor="1000")
        ev.update(source_kind="figure_digitized", value_scale="standard")
        self.assertTrue(validate_numeric_contract(core, ev)["errors"])

    def test_carbon_species_and_measurement_units_are_not_silently_merged(self):
        for a, b in (("kg CO2-C ha-1", "kg CO2 ha-1"), ("g C kg-1 soil", "Mg C ha-1"),
                     ("%", "m3 m-3"), ("kg N ha-1", "kg ha-1"), ("mm", "mm season-1")):
            self.assertTrue(validate_conversion_contract(a, b, "1")["blockers"])

    def test_unknown_units_same_normalized_spelling_still_require_one(self):
        self.assert_clean(validate_conversion_contract("custom unit", "custom unit", "1"))
        self.assertTrue(validate_conversion_contract("custom unit", "custom unit", "2")["errors"])

    def test_unknown_conversion_requires_complete_matching_reviewed_evidence(self):
        source, target, factor = "custom_source", "custom_target", "2"
        self.assertTrue(validate_conversion_contract(source, target, factor)["blockers"])
        evidence = conversion_evidence()
        self.assert_clean(validate_conversion_contract(source, target, factor, evidence, "O1"))
        for field, value in (("review_status", "pending"), ("reviewer", ""), ("source_locator", ""),
                             ("source_pdf_page", ""), ("evidence_image", ""), ("record_id", "OTHER"),
                             ("normalized_value", "3"), ("definition", "unit conversion checked")):
            with self.subTest(field=field):
                changed = dict(evidence, **{field: value})
                self.assertTrue(validate_conversion_contract(source, target, factor, changed, "O1")["blockers"])
        self.assertTrue(validate_conversion_contract(source, target, factor, [evidence, evidence], "O1")["blockers"])

    def test_reviewed_evidence_does_not_override_known_wrong_factor(self):
        evidence = conversion_evidence()
        self.assertTrue(validate_conversion_contract("kg/ha", "Mg/ha", "2", evidence, "O1")["errors"])

    def test_invalid_conversion_numbers_and_units_fail(self):
        for factor in ("", "0", "-1", "NaN", "Infinity", "1e999999"):
            self.assertTrue(validate_conversion_contract("kg/ha", "kg/ha", factor)["errors"])
        self.assertTrue(validate_conversion_contract("", "kg/ha", "1")["blockers"])

    def test_validator_does_not_mutate_inputs(self):
        core, ev = example()
        original = copy.deepcopy((core, ev))
        validate_numeric_contract(core, ev)
        self.assertEqual((core, ev), original)

    def test_v25_marker_requires_result_contract(self):
        self.assertTrue(contract_required({"release_version": "2.5.0"}))
        self.assertTrue(contract_required({}, [{"release_version": "2.5.0"}]))


class NumericValidatorIntegrationTests(unittest.TestCase):
    """Repeat the two previous v2.4 probes through the full validator."""
    def setUp(self):
        self.fx = visual_fixtures.VisualContractTests()
        self.fx.setUp()

    def tearDown(self):
        self.fx.tearDown()

    def test_positive_complete_printed_fixture_stays_complete(self):
        report = self.fx.report()
        self.assertTrue(report["extraction_complete"], report)
        self.assertFalse(report["analysis_ready"])

    def test_printed_23_8_numeric_23_6_probe_is_rejected(self):
        for table, field, value in (("arm_observations", "value_raw", "23.8"),
                                   ("arm_observations", "mean_value", "23.6"),
                                   ("source_result_ledger", "value_raw", "23.8"),
                                   ("source_result_ledger", "value_reported", "23.6")):
            self.fx.edit(table, field, value)
        report = self.fx.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("printed original string" in x for x in report["errors"]), report)

    def test_same_units_factor_1000_standard_mean_probe_is_rejected(self):
        self.fx.edit("arm_observations", "unit_conversion_factor", "1000")
        self.fx.edit("arm_observations", "mean_value", "1000")
        self.fx.edit("observation_evidence", "value_scale", "standard")
        report = self.fx.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("require factor=1" in x for x in report["errors"]), report)


if __name__ == "__main__":
    unittest.main()
