"""v2.5 direct Python pairing regressions, using synthetic in-memory inputs."""
from __future__ import annotations

import unittest

import test_pairing as fixtures


class PairingIntegrityV25Tests(unittest.TestCase):
    def pair(self, data):
        return fixtures.builder.build_pairs(*fixtures.classified_data(data))

    def assert_rejected(self, result, phrase):
        rows, audits = result
        self.assertTrue(rows, "blocked comparisons must remain in the review output")
        self.assertFalse(any(row["pairing_status"] == "matched" for row in rows), rows)
        for row in rows:
            for field in ("treatment_mean", "control_mean", "treatment_sd_derived", "control_sd_derived",
                          "treatment_arm_observation_id", "control_arm_observation_id",
                          "effect_size_raw", "sampling_variance"):
                self.assertEqual(row[field], "", (field, row))
        self.assertTrue(any(phrase in row["reason"] for row in audits), audits)

    def multiarm_fixture(self):
        data = fixtures.fixture()
        tables, evidence, metadata = data
        tables["treatment_arms"].append(dict(tables["treatment_arms"][0], arm_id="T2"))
        tables["arm_observations"].append(dict(tables["arm_observations"][0], arm_id="T2",
                                             arm_observation_id="OT2", mean_value="11", value_raw="11"))
        evidence.append(dict(evidence[0], arm_observation_id="OT2"))
        metadata.extend(dict(item, record_id="OT2") for item in list(metadata) if item["record_id"] == "OT1")
        tables["comparisons"].append(dict(tables["comparisons"][0], comparison_id="COMP2", treatment_arm_id="T2"))
        return data

    def runoff_fixture(self, code, unit):
        data = fixtures.fixture()
        names = {"WT07": ("surface_runoff_depth", "amount"),
                 "WT08": ("surface_runoff_coefficient", "ratio"),
                 "WT09": ("surface_runoff_volume", "amount"),
                 "WT10": ("surface_runoff_discharge", "rate")}
        name, metric = names[code]
        for row, evidence in zip(data[0]["arm_observations"], data[1]):
            row.update(outcome_id=code, outcome_name_standard=name, outcome_metric=metric,
                       measurement_method="source_reported_runoff", unit_reported=unit, unit_standard=unit,
                       uncertainty_value="", uncertainty_type="none")
            evidence.update(definition_id=name, uncertainty_scale="none", uncertainty_unit="")
        for item in data[2]:
            if item["field"] == "definition_id":
                item.update(normalized_value=name, reported_value=name,
                            definition=f"Source reported {name}; same event, catchment and measurement basis.")
        return data

    def test_raw_23_8_and_mean_23_6_cannot_enter_python_pairs(self):
        data = fixtures.fixture()
        data[0]["arm_observations"][0].update(value_raw="23.8", mean_value="23.6")
        self.assert_rejected(self.pair(data), "printed original string")

    def test_matching_printed_value_still_pairs(self):
        data = fixtures.fixture()
        data[0]["arm_observations"][0].update(value_raw="23.8", mean_value="23.8")
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_mean"], 23.8)
        self.assertEqual(rows[0]["analysis_readiness"], "not_ready")

    def test_same_unit_factor_1000_standard_scale_cannot_enter_python_pairs(self):
        data = fixtures.fixture()
        data[0]["arm_observations"][0].update(value_raw="1", mean_value="1000", unit_conversion_factor="1000",
                                               uncertainty_value="", uncertainty_type="none")
        data[1][0].update(value_scale="standard", uncertainty_scale="none", uncertainty_unit="")
        self.assert_rejected(self.pair(data), "factor=1")

    def test_whitelisted_conversion_still_pairs_at_both_scales(self):
        for scale in ("reported", "standard"):
            with self.subTest(scale=scale):
                data = fixtures.fixture()
                for row, ev, original, standard in zip(data[0]["arm_observations"], data[1], ("10000", "8000"), ("10", "8")):
                    row.update(unit_reported="kg/ha", unit_conversion_factor=".001", value_raw=original,
                               mean_value=original if scale == "reported" else standard,
                               uncertainty_value="", uncertainty_type="none")
                    ev.update(value_scale=scale, uncertainty_scale="none", uncertainty_unit="")
                rows, _ = self.pair(data)
                self.assertEqual(rows[0]["pairing_status"], "matched")
                self.assertEqual(rows[0]["treatment_mean"], 10)
                self.assertEqual(rows[0]["control_mean"], 8)

    def test_reused_control_conflicting_shared_labels_cannot_match(self):
        data = self.multiarm_fixture()
        data[0]["comparisons"][1]["shared_control_id"] = "SC2"
        self.assert_rejected(self.pair(data), "shared_control_id")

    def test_reused_control_conflicting_multiarm_labels_cannot_match(self):
        data = self.multiarm_fixture()
        data[0]["comparisons"][1]["multiarm_set_id"] = "MA2"
        self.assert_rejected(self.pair(data), "multiarm_set_id")

    def test_consistent_shared_control_labels_still_match_both_contrasts(self):
        rows, _ = self.pair(self.multiarm_fixture())
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["pairing_status"] == "matched" for row in rows), rows)
        self.assertEqual({row["shared_control_id"] for row in rows}, {"SC1"})
        self.assertEqual({row["control_arm_observation_id"] for row in rows}, {"OC1"})
        self.assertTrue(all(row["analysis_readiness"] == "not_ready" for row in rows))

    def test_registered_runoff_dimensions_and_aliases_still_match(self):
        for code, unit in (("WT07", "mm"), ("WT08", "proportion"), ("WT08", "fraction"),
                           ("WT08", "percent"), ("WT09", "mL"), ("WT10", "mL/s")):
            with self.subTest(code=code, unit=unit):
                data = self.runoff_fixture(code, unit)
                if code == "WT08" and unit in {"proportion", "fraction"}:
                    for row, value in zip(data[0]["arm_observations"], (".6", ".4")):
                        row.update(value_raw=value, mean_value=value)
                rows, _ = self.pair(data)
                self.assertEqual(rows[0]["pairing_status"], "matched", rows)
                self.assertEqual(rows[0]["outcome_id"], code)

    def test_runoff_millilitre_flow_conversion_still_matches_correct_numbers(self):
        data = self.runoff_fixture("WT10", "mL/s")
        for row, value in zip(data[0]["arm_observations"], ("1000", "800")):
            row.update(unit_standard="m3 s-1", unit_conversion_factor=".000001", mean_value=value, value_raw=value)
        rows, _ = self.pair(data)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertAlmostEqual(rows[0]["treatment_mean"], .001)
        self.assertAlmostEqual(rows[0]["control_mean"], .0008)

    def test_runoff_dimension_errors_and_prefix_case_cannot_match(self):
        for code, unit in (("WT07", "m3"), ("WT08", "mm"), ("WT09", "mL/s"),
                           ("WT10", "m3"), ("WT09", "ML"), ("WT10", "ML/s")):
            with self.subTest(code=code, unit=unit):
                self.assert_rejected(self.pair(self.runoff_fixture(code, unit)), "Runoff standard unit")


if __name__ == "__main__":
    unittest.main()
