"""Tests for the v3.1 scope rules, triage and lean pipeline helpers."""
import csv
import inspect
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import v3_scope  # noqa: E402
import v3_triage  # noqa: E402
import v3_pipeline  # noqa: E402
import metered_codex  # noqa: E402

A0339_FINAL = Path(r"D:\CA_meta_analysis\reports\v286_A0339_shared_review_20261104\trial\stages\final")


def write(path, rows, fields=None):
    fields = fields or list(rows[0].keys())
    with path.open("w", encoding="utf-8", newline="") as handle:
        w = csv.DictWriter(handle, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


class ScopeRuleTests(unittest.TestCase):
    def row(self, name, metric="amount", oid="", unit="kg ha-1"):
        return {"outcome_name_reported": name, "outcome_metric": metric, "outcome_id": oid, "unit_reported": unit}

    def test_seed_yield_maps_to_grain_yield(self):
        info = v3_scope.classify(self.row("Seed yield"))
        self.assertEqual((info["outcome_id"], info["source"], info["family"], info["scope"]), ("FP01", "rule", "Yield", "in_scope"))

    def test_straw_and_chaff_are_registry_only(self):
        for name in ("Straw yield", "Chaff yield", "Root mass", "C removal in seed"):
            self.assertEqual(v3_scope.classify(self.row(name))["scope"], "registry", name)

    def test_total_carbon_is_never_auto_mapped(self):
        info = v3_scope.classify(self.row("Total C", "concentration", unit="g kg-1"))
        self.assertEqual(info["outcome_id"], "")
        self.assertEqual(info["condition"], "requires_source_evidence")
        self.assertEqual(info["family"], "SOC")

    def test_som_kept_separate(self):
        info = v3_scope.classify(self.row("Soil organic matter", "concentration", unit="%"))
        self.assertEqual((info["outcome_id"], info["condition"]), ("", "separate_outcome"))

    def test_model_mapping_is_never_overwritten(self):
        info = v3_scope.classify(self.row("Mass of TOC", "stock", oid="SC02", unit="Mg C ha-1"))
        self.assertEqual((info["outcome_id"], info["source"], info["family"]), ("SC02", "model", "SOC"))

    def test_n2o_mapped_but_registry_only(self):
        info = v3_scope.classify(self.row("Cumulative N2O-N loss", "seasonal_cumulative", unit="g N ha-1"))
        self.assertEqual((info["outcome_id"], info["scope"]), ("GH01", "registry"))

    def test_ontology_metrics_are_legal_enums(self):
        allowed = set("amount|concentration|stock|instantaneous_flux|seasonal_cumulative|rate|ratio|index|depth".split("|"))
        bad = {k: v["outcome_metric"] for k, v in v3_scope.load_ontology().items() if v["outcome_metric"] not in allowed}
        self.assertEqual(bad, {})

    def test_plausible_ranges(self):
        self.assertTrue(v3_scope.plausible("FP01", "kg ha-1", "4493"))
        self.assertFalse(v3_scope.plausible("FP01", "kg ha-1", "449300"))
        self.assertIsNone(v3_scope.plausible("FP01", "bushel acre-1", "40"))


class TriageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "A9999"
        self.folder.mkdir()
        arms = [
            {"arm_id": "A9999_E01_A01", "paper_id": "A9999", "experiment_id": "A9999_E01", "tillage_category": "CT",
             "residue_management": "removed", "crop_diversity_category": "monoculture", "n_fertilizer_reported": "100"},
            {"arm_id": "A9999_E01_A02", "paper_id": "A9999", "experiment_id": "A9999_E01", "tillage_category": "NT",
             "residue_management": "retained_surface", "crop_diversity_category": "monoculture", "n_fertilizer_reported": "100"},
            {"arm_id": "A9999_E01_A03", "paper_id": "A9999", "experiment_id": "A9999_E01", "tillage_category": "NT",
             "residue_management": "retained_surface", "crop_diversity_category": "monoculture", "n_fertilizer_reported": "0"},
        ]
        write(self.folder / "treatment_arms.csv", arms)
        write(self.folder / "experiments.csv", [{"experiment_id": "A9999_E01", "paper_id": "A9999", "number_blocks": "4"}])
        base = {"paper_id": "A9999", "experiment_id": "A9999_E01", "outcome_id": "", "outcome_metric": "amount",
                "unit_reported": "kg ha-1", "crop_name": "wheat", "measurement_year": "2001", "season_label": "",
                "timepoint_within_year": "", "soil_depth_top_cm": "", "soil_depth_bottom_cm": "", "table_figure_id": "Table 1",
                "sampling_event_id": "E1_2001", "n": "", "source_pdf_page": "4", "data_location_type": "table",
                "parse_status": "parsed_ok", "effect_cluster_id": "A9999_E01_plots"}
        obs = [dict(base, arm_observation_id="A9999_O0001", arm_id="A9999_E01_A01", outcome_name_reported="Grain yield", mean_value="4000"),
               dict(base, arm_observation_id="A9999_O0002", arm_id="A9999_E01_A02", outcome_name_reported="Grain yield", mean_value="4200"),
               dict(base, arm_observation_id="A9999_O0003", arm_id="A9999_E01_A03", outcome_name_reported="Grain yield", mean_value="3000"),
               dict(base, arm_observation_id="A9999_O0004", arm_id="A9999_E01_A01", outcome_name_reported="Straw yield", mean_value="5000"),
               dict(base, arm_observation_id="A9999_O0005", arm_id="A9999_E01_A02", outcome_name_reported="Grain yield", mean_value="999999",
                    sampling_event_id="E1_2002", measurement_year="2002")]
        write(self.folder / "arm_observations.csv", obs)
        self.report = {"errors": [], "warnings": [], "blockers": [
            "A9999_O0001: outcome candidate requires ontology review; reported definition remains preserved",
            "A9999_O0004: outcome candidate requires ontology review; reported definition remains preserved",
            "management A9999_E01_A01////crop_protection: source_pending: Observation year is unspecified.",
            "management A9999_E01_A02////crop_protection: source_pending: Observation year is unspecified.",
            "management A9999_E01_A01////tillage_operations: source_pending: Observation year is unspecified.",
            "paper_review: pending items remain",
        ]}

    def tearDown(self):
        self.tmp.cleanup()

    def test_grades_pairs_registry_and_root_causes(self):
        result = v3_triage.triage(self.folder, self.report)
        obs = {r["arm_observation_id"]: r for r in result["observations"]}
        self.assertEqual(obs["A9999_O0001"]["v3_outcome_id"], "FP01")
        self.assertEqual(obs["A9999_O0001"]["v3_n"], "4")
        self.assertEqual(obs["A9999_O0001"]["v3_grade"], "B")  # n from blocks is a recorded flag
        self.assertEqual(obs["A9999_O0004"]["v3_scope"], "registry")
        self.assertEqual(obs["A9999_O0005"]["v3_grade"], "C")
        self.assertIn("implausible_value", obs["A9999_O0005"]["v3_c_reasons"])
        # The confounded N0 arm is not paired when a matched control exists.
        pairs = result["pairs"]
        self.assertEqual(len(pairs), 1)
        self.assertEqual((pairs[0]["treatment_obs_id"], pairs[0]["control_obs_id"], pairs[0]["component"]),
                         ("A9999_O0002", "A9999_O0001", "tillage+residue"))
        mgmt = [e for e in result["summary"]["root_causes"] if e["rule"] == "management_pending"]
        self.assertEqual(len(mgmt), 1)
        self.assertEqual(mgmt[0]["count"], 3)
        self.assertEqual(result["summary"]["paper_status"], "needs_patch")  # implausible value is fixable
        self.assertEqual([r["outcome_name_reported"] for r in result["registry"]], ["Straw yield"])

    def test_original_values_untouched_and_no_overwrite(self):
        result = v3_triage.triage(self.folder, self.report)
        with (self.folder / "arm_observations.csv").open(encoding="utf-8") as handle:
            original = list(csv.DictReader(handle))
        for before, after in zip(original, result["observations"]):
            self.assertEqual({k: after[k] for k in before}, before)
        out = Path(self.tmp.name) / "triage"
        v3_triage.write_outputs(result, out)
        self.assertTrue((out / "v3_pairs.csv").is_file())
        with self.assertRaises(FileExistsError):
            v3_triage.write_outputs(result, out)

    def test_unknown_record_message_is_conservative(self):
        report = dict(self.report, blockers=self.report["blockers"] + ["A9999_O0002: some brand new rule fired"])
        result = v3_triage.triage(self.folder, report)
        obs = {r["arm_observation_id"]: r for r in result["observations"]}
        self.assertEqual(obs["A9999_O0002"]["v3_grade"], "C")
        self.assertTrue(obs["A9999_O0002"]["v3_c_reasons"].startswith("unclassified:"))


@unittest.skipUnless((A0339_FINAL / "audit" / "full_validation.json").is_file(), "A0339 v2.8.6 delivery not available")
class A0339RegressionTests(unittest.TestCase):
    def test_a0339_root_causes_and_pairs(self):
        report = json.loads((A0339_FINAL / "audit" / "full_validation.json").read_text(encoding="utf-8"))
        result = v3_triage.triage(A0339_FINAL / "A0339", report)
        s = result["summary"]
        self.assertEqual(s["legacy_counts"]["blockers"], 873)
        self.assertLess(len(s["root_causes"]), 40)
        self.assertEqual(s["observations"]["by_family"]["Yield"], 73)
        self.assertGreater(s["pairs"]["total"], 0)
        self.assertEqual(s["paper_status"], "delivered_auto")


class PipelineHelperTests(unittest.TestCase):
    def test_page_selection(self):
        rows = {
            "p001r000": {"page": 1, "text": "Abstract of the paper", "y": 1, "cells": []},
            "p002r000": {"page": 2, "text": "2. Materials and methods", "y": 1, "cells": []},
            "p003r000": {"page": 3, "text": "Table 1 Grain yield", "y": 1, "cells": []},
            "p004r000": {"page": 4, "text": "Discussion text", "y": 1, "cells": []},
            "p005r000": {"page": 5, "text": "References", "y": 1, "cells": []},
            "p005r001": {"page": 5, "text": "Smith 2001 statistical analysis of soil sampling", "y": 2, "cells": []},
        }
        plan = v3_pipeline.select_image_pages({"rows": rows, "pages": 5})
        self.assertEqual(plan["image_pages"], [2, 3])
        self.assertEqual(plan["text_only_pages"], [1, 4, 5])

    def test_scope_protocol_renders_all_families(self):
        text = v3_pipeline.scope_protocol(v3_scope.load_config())
        for family in ("Yield", "SOC", "SWC", "CE/SCE/CO2", "MBC", "Cost", "NUE", "WUE", "Runoff"):
            self.assertIn(family, text)
        self.assertIn("outcome_registry", text)

    def test_prompts_format(self):
        extraction = (ROOT / "prompts/v3_extraction_zh.md").read_text(encoding="utf-8")
        extraction.format(image_pages="1", text_pages="2", page_count=2)
        patch = (ROOT / "prompts/v3_patch_zh.md").read_text(encoding="utf-8")
        self.assertIn('"review_kind":"model_targeted_patch"', patch.format(pages="3", input_plan_sha256="x"))

    def test_metered_run_supports_timeout_with_backward_default(self):
        params = inspect.signature(metered_codex.run).parameters
        self.assertIn("timeout_seconds", params)
        self.assertIsNone(params["timeout_seconds"].default)


if __name__ == "__main__":
    unittest.main()
