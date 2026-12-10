"""Runoff categories cannot silently replace each other's dimensions."""
import csv
import sys
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))
from runoff_contract import validate_runoff
from numeric_contract import safe_unit_family, validate_conversion_contract


class RunoffContractTests(unittest.TestCase):
    def setUp(self):
        with (PACKAGE / "codebook/outcome_ontology.csv").open(encoding="utf-8-sig", newline="") as f:
            self.ontology = {row["outcome_id"]: row for row in csv.DictReader(f)}

    def row(self, code):
        spec = self.ontology[code]
        return {**spec, "arm_observation_id": "synthetic-runoff", "unit_standard": spec["suggested_standard_unit"]}

    def test_four_explicit_categories_are_registered(self):
        for code in ("WT07", "WT08", "WT09", "WT10"):
            with self.subTest(code=code):
                self.assertEqual(validate_runoff(self.row(code)), [])

    def test_volume_cannot_masquerade_as_depth(self):
        row = self.row("WT07")
        row["unit_standard"] = "m3"
        self.assertTrue(validate_runoff(row))

    def test_depth_cannot_masquerade_as_coefficient(self):
        row = self.row("WT08")
        row["unit_standard"] = "mm"
        self.assertTrue(validate_runoff(row))

    def test_discharge_requires_time_dimension(self):
        row = self.row("WT10")
        row["unit_standard"] = "m3"
        self.assertTrue(validate_runoff(row))

    def test_no_automatic_direction_decision(self):
        for code in ("WT07", "WT08", "WT09", "WT10"):
            self.assertEqual(self.ontology[code]["higher_is_beneficial"], "context_dependent")

    def test_unicode_volume_unit_is_recognized(self):
        row = self.row("WT09")
        row["unit_standard"] = "m³"
        self.assertEqual(validate_runoff(row), [])

    def test_coefficient_aliases_share_the_conversion_whitelist(self):
        for unit in ("proportion", "fraction", "percent", "percentage", "%", "dimensionless"):
            with self.subTest(unit=unit):
                row = self.row("WT08")
                row["unit_standard"] = unit
                self.assertEqual(validate_runoff(row), [])
                factor = "100" if unit in {"percent", "percentage", "%"} else "1"
                self.assertEqual(validate_conversion_contract("unitless", unit, factor), {"errors": [], "blockers": []})

    def test_discharge_aliases_share_the_conversion_whitelist(self):
        for unit in ("mL/s", "mL s-1", "cm³ s⁻¹", "L/h", "L h-1", "m3/d"):
            with self.subTest(unit=unit):
                row = self.row("WT10")
                row["unit_standard"] = unit
                self.assertEqual(validate_runoff(row), [])
                self.assertEqual(safe_unit_family(unit), "volume_per_day")
        self.assertEqual(validate_conversion_contract("mL/s", "m3 s-1", ".000001"), {"errors": [], "blockers": []})

    def test_prefix_case_is_preserved_and_ml_is_not_megalitre(self):
        for code, supported, unknown in (("WT09", "mL", "ML"), ("WT10", "mL/s", "ML/s")):
            with self.subTest(code=code):
                row = self.row(code)
                row["unit_standard"] = supported
                self.assertEqual(validate_runoff(row), [])
                row["unit_standard"] = unknown
                self.assertTrue(validate_runoff(row))
                self.assertIsNone(safe_unit_family(unknown))

    def test_matching_aliases_do_not_erase_dimension_boundaries(self):
        for code, invalid in (("WT07", "mL"), ("WT08", "m3/m3"),
                              ("WT09", "mL/s"), ("WT10", "mL"), ("WT07", "mm/day")):
            with self.subTest(code=code, invalid=invalid):
                row = self.row(code)
                row["unit_standard"] = invalid
                self.assertTrue(validate_runoff(row))
