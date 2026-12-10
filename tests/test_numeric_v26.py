"""v2.6 parser regressions from the pilot; fixtures are not paper corrections."""
from __future__ import annotations

import copy
from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from numeric_contract import parse_printed_number, validate_numeric_contract, validate_printed_value
import test_visual_contract as visual_fixtures


def printed_fixture(raw, mean, uncertainty="", uncertainty_type="none"):
    core = dict(arm_observation_id="O1", value_raw=raw, mean_value=mean,
                unit_reported="kg ha-1", unit_standard="kg ha-1", unit_conversion_factor="1",
                uncertainty_value=uncertainty, uncertainty_type=uncertainty_type)
    evidence = dict(source_kind="table", value_scale="reported",
                    uncertainty_scale="reported" if uncertainty else "none")
    ledger = dict(value_raw=raw, value_reported=mean, unit_reported="kg ha-1", approximate="no")
    return core, evidence, ledger


class NumericV26Tests(unittest.TestCase):
    def assert_clean(self, result):
        self.assertEqual(result, {"errors": [], "blockers": []})

    def test_exact_thousands_grouping_is_read_without_changing_raw(self):
        for raw, expected in (("10,500", "10500"), ("1,234", "1234"),
                              ("1,234,567.890", "1234567.890"),
                              ("-10,500", "-10500"), ("+10,500.25", "10500.25"),
                              ("1,234e2", "123400"), ("10,500a", "10500")):
            with self.subTest(raw=raw):
                parsed = parse_printed_number(raw)
                self.assertEqual(parsed["status"], "parsed")
                self.assertEqual(parsed["mean"], Decimal(expected))
                inputs = printed_fixture(raw, expected)
                before = copy.deepcopy(inputs)
                self.assert_clean(validate_numeric_contract(*inputs))
                self.assertEqual(inputs, before)

    def test_pilot_superscript_letter_preserves_mean_and_uncertainty(self):
        raw = "2986 ± 206ᵃ"
        parsed = parse_printed_number(raw)
        self.assertEqual(parsed["status"], "parsed")
        self.assertEqual(parsed["mean"], Decimal("2986"))
        self.assertEqual(parsed["uncertainty"], Decimal("206"))
        inputs = printed_fixture(raw, "2986", "206", "SD")
        before = copy.deepcopy(inputs)
        self.assert_clean(validate_numeric_contract(*inputs))
        self.assertEqual(inputs, before)

    def test_recognized_superscript_letters_are_annotations_only(self):
        for suffix in ("ᵃ", "ᵇ", "ᶜ", "ᵈ", "ᵃᵇ", "ᴬ", "ᴮ", "ᴰ"):
            with self.subTest(suffix=suffix):
                parsed = parse_printed_number("2.5" + suffix)
                self.assertEqual(parsed["status"], "parsed")
                self.assertEqual(parsed["mean"], Decimal("2.5"))

    def test_grouped_uncertainty_scales_exactly(self):
        inputs = printed_fixture("10,500ᵃ ± 1,200ᵇ", "10.5", "1.2", "SE")
        core, evidence, ledger = inputs
        core.update(unit_standard="Mg/ha", unit_conversion_factor=".001")
        evidence.update(value_scale="standard", uncertainty_scale="standard")
        ledger["value_reported"] = "10500"
        self.assert_clean(validate_numeric_contract(*inputs))
        core["uncertainty_value"] = "1200"
        self.assertTrue(validate_numeric_contract(*inputs)["errors"])

    def test_grouping_does_not_hide_core_or_ledger_numeric_mismatch(self):
        core, evidence, ledger = printed_fixture("10,500", "10500")
        core["mean_value"] = "10.5"
        result = validate_numeric_contract(core, evidence, ledger)
        self.assertTrue(any("core value_raw" in x for x in result["errors"]), result)
        self.assertTrue(validate_printed_value("10,500", "10.5", "kg/ha")["errors"])
        core["mean_value"] = "10500"
        ledger["value_reported"] = "10501"
        result = validate_numeric_contract(core, evidence, ledger)
        self.assertTrue(any("ledger value_raw" in x for x in result["errors"]), result)

    def test_superscript_does_not_hide_uncertainty_mismatch(self):
        core, evidence, ledger = printed_fixture("2986 ± 206ᵃ", "2986", "206", "SD")
        core["uncertainty_value"] = "20.6"
        result = validate_numeric_contract(core, evidence, ledger)
        self.assertTrue(any("printed uncertainty disagrees" in x for x in result["errors"]), result)

    def test_superscript_does_not_name_or_discard_uncertainty(self):
        for kind, uncertainty in (("unclear", "206"), ("none", "")):
            with self.subTest(kind=kind):
                inputs = printed_fixture("2986 ± 206ᵃ", "2986", uncertainty, kind)
                self.assertTrue(validate_numeric_contract(*inputs)["blockers"])

    def test_decimal_comma_and_malformed_grouping_stay_unresolved(self):
        for raw in ("10,5", "1,23", "0,123", "12,34", "10,50", "1,2345", "1234,567",
                    "01,234", ",123", "1,,234", "1,234,56", "1,234,", "1, 234",
                    "1 234", "1.234,56", "10,500,25", "1,234.5,6", "1e1,000",
                    "10,500 ± 1,20"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_printed_number(raw)["status"], "unresolved")
                self.assertTrue(validate_printed_value(raw, "1234", "kg/ha")["blockers"])

    def test_only_letter_footnotes_are_supported_not_numerals_or_operators(self):
        for raw in ("206²", "206¹", "206⁻¹", "206⁺", "206ᵃ⁻", "206ᵃ²", "206ᵃ+",
                    "206ᵃ/2", "206ᵃ≤", "206ᵃᵉ", "206ᵃa", "206ᵃᵇᶜᵈᵃ", "206†",
                    "206ᵃ kg", "2⁴", "١٢٣", "２０６", "10,500²", "2986 ± 206ᵃ (SE)"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_printed_number(raw)["status"], "unresolved")

    def test_ranges_inequalities_and_ambiguous_source_not_repaired(self):
        for raw in ("10,500–11,000", "<10,500", "≤2986ᵃ", "2986 ± -206ᵃ",
                    "2986 or 298.6", "10,500 (206ᵃ)"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_printed_number(raw)["status"], "unresolved")
        # Syntax cannot determine whether a source's missing decimal is a typo.
        # It preserves 1135 exactly and rejects changing it to 11.35.
        self.assertEqual(parse_printed_number("1135c")["mean"], Decimal("1135"))
        self.assertTrue(validate_printed_value("1135c", "11.35", "kg/ha")["errors"])
        self.assertTrue(validate_printed_value("1135c", "", "kg/ha")["blockers"])


class NumericV26ValidatorIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fx = visual_fixtures.VisualContractTests()
        self.fx.setUp()

    def tearDown(self):
        self.fx.tearDown()

    def test_clear_grouped_printed_mean_passes_full_validator(self):
        for table, field, value in (("arm_observations", "value_raw", "10,500"),
                                   ("arm_observations", "mean_value", "10500"),
                                   ("source_result_ledger", "value_raw", "10,500"),
                                   ("source_result_ledger", "value_reported", "10500")):
            self.fx.edit(table, field, value)
        report = self.fx.report()
        self.assertTrue(report["extraction_complete"], report)
        self.assertFalse(report["analysis_ready"])

    def test_superscript_numeric_disagreement_still_fails_full_validator(self):
        for table, field, value in (("arm_observations", "value_raw", "2986ᵃ"),
                                   ("arm_observations", "mean_value", "298.6"),
                                   ("source_result_ledger", "value_raw", "2986ᵃ"),
                                   ("source_result_ledger", "value_reported", "298.6")):
            self.fx.edit(table, field, value)
        report = self.fx.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("printed original string" in x for x in report["errors"]), report)


if __name__ == "__main__":
    unittest.main()
