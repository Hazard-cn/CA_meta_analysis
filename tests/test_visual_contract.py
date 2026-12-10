"""Synthetic visual-coverage regressions; no project extraction is performed."""
import copy
import csv
import hashlib
import json
from pathlib import Path
import unittest

import test_validation as fixtures
import test_result_contract as result_fixtures
import test_digitize_xy_points as xy_fixtures
from evidence_contract import SIDECAR_HEADERS
from source_result_contract import IDENTITY_FIELDS
from validate_extraction import validate_paper
from visual_extraction_contract import VISUAL_HEADERS, visual_contract_required
import digitize_xy_points as xy


class VisualContractTests(unittest.TestCase):
    def setUp(self):
        self.fx = result_fixtures.ResultContractTests()
        self.fx.setUp()
        self.paper = self.fx.paper
        self.oid = self.fx.rows("arm_observations")[0]["arm_observation_id"]
        self.image = "source/pages/page_0001.png"
        self.identity = {k: self.fx.rows("source_result_ledger")[0][k] for k in IDENTITY_FIELDS}
        self.review(visual_contract_version="1", visual_census_complete=True, visual_positions_complete=True, release_version="2.4.0")
        self.fx.edit("arm_observations", "data_location_type", "figure")
        self.fx.edit("arm_observations", "extraction_method", "direct_text")
        self.fx.edit("arm_observations", "crop_name", "wheat")
        self.fx.edit("arm_observations", "table_figure_id", "Figure 1")
        self.fx.edit("observation_evidence", "source_kind", "figure_printed")
        self.fx.edit("source_inventory", "source_kind", "figure_printed")
        self.fx.edit("source_inventory", "table_figure_id", "Figure 1")
        self.put("visual_page_review", [dict(paper_id=self.paper.name, source_pdf_page="1", evidence_image=self.image,
            panel_ids='["P1"]', review_status="reviewed", reviewer="reader", notes="One declared panel.")])
        self.put("visual_panels", [dict(panel_id="P1", paper_id=self.paper.name, source_pdf_page="1", figure_label="Figure 1",
            panel_label="a", source_id="SRC1", panel_kind="quantitative", outcome_family="grain_yield",
            axis_unit_reported="kg ha-1", axis_direction="x", axis_scale="linear", legend_mapping='{"T":"Treatment"}',
            statistic_level="arm_mean", expected_position_count="1", position_ids='["V1"]', coverage_status="complete",
            source_locator="PDF 1 Figure 1 a", evidence_image=self.image, review_status="reviewed", reviewer="reader", notes="Synthetic source.")])
        row = dict.fromkeys(VISUAL_HEADERS["visual_value_positions"], "")
        row.update(position_id="V1", panel_id="P1", series_id="T", context_id="harvest2020", measurement_identity=json.dumps(self.identity),
            route="graph_only", mean_capture="printed", mean_result_id="R1", arm_observation_id=self.oid, candidate_result_ids="[]",
            identity_evidence="Source explicitly identifies the sampled dry-grain treatment and harvest.",
            uncertainty_capture="not_reported", uncertainty_type="none", source_locator="PDF 1 Figure 1 a point 1",
            evidence_image=self.image, review_status="reviewed", reviewer="reader", notes="Synthetic position.")
        self.put("visual_value_positions", [row])

    def tearDown(self):
        self.fx.tearDown()

    def rows(self, name):
        return self.fx.rows(name)

    def put(self, name, rows):
        fixtures.csv_write(self.paper / (name + ".csv"), SIDECAR_HEADERS.get(name) or VISUAL_HEADERS[name], rows)

    def edit(self, name, key, value, index=0):
        self.fx.edit(name, key, value, index)

    def review(self, **fields):
        p = self.paper / "paper_review.json"
        obj = json.loads(p.read_text())
        obj.update(fields)
        p.write_text(json.dumps(obj))

    def report(self):
        return validate_paper(self.paper)

    def assert_issue(self, phrase, errors=False):
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertTrue(any(phrase in x for x in report["errors" if errors else "blockers"]), report)

    def direct(self):
        self.edit("arm_observations", "data_location_type", "table")
        self.edit("arm_observations", "table_figure_id", "Table 1")
        self.edit("observation_evidence", "source_kind", "table")
        inv = self.rows("source_inventory")
        inv[0]["source_kind"] = "figure_reference"
        inv.append(dict(inv[0], source_id="SRC_DIRECT", source_kind="table", table_figure_id="Table 1"))
        self.put("source_inventory", inv)
        self.edit("source_result_ledger", "source_id", "SRC_DIRECT")
        self.edit("visual_value_positions", "route", "text_table_direct")

    def generic(self, kind="SD", printed_mean=False, missing_identity=False, unreadable=False, unit_unknown=False, precision=False):
        if printed_mean:
            self.direct()
        else:
            self.edit("source_inventory", "source_kind", "figure_digitized")
            self.edit("observation_evidence", "source_kind", "figure_digitized")
            self.edit("arm_observations", "extraction_method", "digitized_figure")
            self.edit("visual_value_positions", "mean_capture", "digitized")
        inp = self.fx.base / "xy_inputs"
        inp.mkdir()
        (inp / "panels").mkdir()
        image = inp / "panels/source.png"
        image.write_bytes(xy_fixtures.synthetic_png())
        p = xy_fixtures.panel()
        p.update(source_pdf_page=1, table_figure_id="Figure 1", axis_unit_raw="kg ha-1", output_unit="kg ha-1",
                 sha256=hashlib.sha256(image.read_bytes()).hexdigest(), outcome="grain_yield", crop=self.rows("arm_observations")[0]["crop_name"],
                 legend=[dict(series_id="T", source_label="Treatment", visual_mapping="circle")],
                 contexts=[dict(context_id="harvest2020", definition="Harvest season 2020", positions=[dict(position_id="V1", definition="Treatment grain yield", measurement_identity=self.identity)])])
        if missing_identity:
            p["contexts"][0]["positions"][0].pop("measurement_identity")
        if unit_unknown:
            p.update(unit_status="unresolved", unit_factor="", unit_kind="unknown", output_unit="", output_unit_kind="unknown")
        first = xy_fixtures.point(kind=kind, lower=30 if kind == "CI95_lower_upper" else None)
        first.update(series_id="T", context_id="harvest2020", position_id="V1")
        if unreadable:
            first.update(uncertainty_status="unreadable", upper_x="", upper_y="", lower_x="", lower_y="")
        if precision:
            first["notes"] = "[precision:cap_grid_overlap]"
        cal = dict(paper_id=self.paper.name, source_pdf_sha256="0"*64, panels=[p])
        for name in ("calibration.json", "independent_calibration.json"):
            (inp / name).write_text(json.dumps(cal))
        for name, point in (("raw_points_first.csv", first), ("raw_points_independent.csv", dict(first, reader_id="reader2"))):
            fixtures.csv_write(inp / name, xy.POINT_FIELDS, [point])
        bundle = self.paper / "figure_bundle"
        xy.create_bundle(inp / "calibration.json", inp / "raw_points_first.csv", bundle,
                         inp / "raw_points_independent.csv", inp / "independent_calibration.json")
        value = xy.load_values(bundle)[0]
        self.edit("visual_value_positions", "bundle_dir", "figure_bundle")
        self.edit("visual_value_positions", "point_id", value["point_id"])
        self.edit("visual_value_positions", "graph_to_reported_factor", "1")
        mean = "42" if printed_mean else value["mean_value"]
        self.edit("arm_observations", "mean_value", mean)
        self.edit("arm_observations", "value_raw", mean)
        self.edit("source_result_ledger", "value_reported", mean)
        self.edit("source_result_ledger", "value_raw", mean or "Unresolved unit")
        self.edit("arm_observations", "uncertainty_type", kind)
        self.edit("arm_observations", "uncertainty_value", value["uncertainty_value"])
        self.edit("visual_value_positions", "uncertainty_type", kind)
        capture = "not_reported" if kind == "none" else "unavailable" if unreadable or unit_unknown or kind == "unclear" else "digitized"
        self.edit("visual_value_positions", "uncertainty_capture", capture)
        self.edit("visual_value_positions", "uncertainty_source_id", "SRC1" if kind != "none" else "")
        self.edit("visual_value_positions", "uncertainty_value_reported", value["uncertainty_value"])
        if value["uncertainty_value"]:
            self.edit("visual_value_positions", "uncertainty_unit_reported", "kg ha-1")
            self.edit("observation_evidence", "uncertainty_unit", "kg ha-1")
            self.edit("observation_evidence", "uncertainty_scale", "reported")
        return value

    def test_printed_graph_value_needs_no_digitization(self):
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertFalse(r["source_accuracy_verified"])
        self.assertEqual(r["visual_counts"]["positions"], 1)

    def test_every_rendered_page_requires_a_review_row(self):
        self.put("visual_page_review", [])
        self.assert_issue("each rendered PDF page")

    def test_page_image_must_be_the_correct_manifest_page(self):
        self.edit("visual_page_review", "evidence_image", "wrong.png")
        self.assert_issue("rendered manifest page", True)

    def test_panel_claim_cannot_disappear(self):
        self.put("visual_panels", [])
        self.assert_issue("panel P1 is missing", True)

    def test_panel_must_be_declared_by_page(self):
        self.edit("visual_page_review", "panel_ids", "[]")
        self.assert_issue("exactly one page")

    def test_declared_legend_series_cannot_disappear_from_positions(self):
        self.edit("visual_panels", "legend_mapping", '{"T":"Treatment","C":"Control"}')
        self.assert_issue("every declared legend series")

    def test_position_cannot_silently_point_at_other_image(self):
        self.edit("visual_value_positions", "evidence_image", "another.png")
        self.assert_issue("owning panel evidence", True)

    def test_figure_inventory_without_panel_blocks(self):
        inv = self.rows("source_inventory")
        inv.append(dict(inv[0], source_id="LOST_FIG", table_figure_id="Figure 2"))
        self.put("source_inventory", inv)
        self.assert_issue("LOST_FIG has no registered panel")

    def test_position_count_is_not_core_observation_count(self):
        self.edit("visual_panels", "expected_position_count", "2")
        self.assert_issue("expected 2 value positions")

    def test_unlisted_position_rejected_in_reverse_direction(self):
        self.edit("visual_panels", "position_ids", "[]")
        self.assert_issue("exactly one owning panel", True)

    def test_unknown_count_cannot_claim_complete(self):
        self.edit("visual_panels", "expected_position_count", "unknown")
        self.assert_issue("unknown expected_position_count")

    def test_reusing_one_ao_twice_does_not_prove_two_positions_extracted(self):
        rows = self.rows("visual_value_positions")
        rows.append(dict(rows[0], position_id="V2", context_id="secondtime"))
        self.put("visual_value_positions", rows)
        self.edit("visual_panels", "position_ids", '["V1","V2"]')
        self.edit("visual_panels", "expected_position_count", "2")
        self.assert_issue("multiple positions reuse one result")

    def test_printed_route_with_blank_core_mean_is_incomplete(self):
        self.edit("arm_observations", "mean_value", "")
        self.assert_issue("core mean has not actually")

    def test_direct_text_table_identity_can_account_for_graph_without_fake_reading(self):
        self.direct()
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertEqual(r["row_counts"]["arm_observations"], 1)

    def test_direct_numeric_similarity_cannot_replace_different_measurement(self):
        self.direct()
        identity = dict(self.identity, measurement_basis="different sampled material")
        self.edit("visual_value_positions", "measurement_identity", json.dumps(identity))
        self.assert_issue("measurement_basis identity differs", True)

    def test_unknown_identity_is_not_a_cross_source_wildcard(self):
        self.direct()
        identity = dict(self.identity, depth_basis="unknown")
        self.edit("source_result_ledger", "depth_basis", "unknown")
        self.edit("visual_value_positions", "measurement_identity", json.dumps(identity))
        self.assert_issue("depth_basis identity unknown")

    def test_figure_reference_cannot_be_primary_mean(self):
        self.edit("observation_evidence", "source_kind", "figure_reference")
        self.assert_issue("inventory-only", True)

    def test_unresolved_route_cannot_use_live_numeric_mean(self):
        self.edit("visual_value_positions", "route", "conflict")
        self.edit("visual_value_positions", "mean_capture", "unavailable")
        self.edit("visual_value_positions", "mean_result_id", "")
        self.assert_issue("cannot claim an active numeric core", True)

    def test_conflict_does_not_complete_even_without_a_core_mean(self):
        self.edit("arm_observations", "mean_value", "")
        self.edit("visual_value_positions", "route", "conflict")
        self.edit("visual_value_positions", "mean_capture", "unavailable")
        self.edit("visual_value_positions", "mean_result_id", "")
        self.assert_issue("conflict mean remains unresolved")

    def test_qualitative_panel_cannot_hide_numeric_positions(self):
        self.edit("visual_panels", "panel_kind", "qualitative")
        self.assert_issue("qualitative disposition requires zero")

    def test_deleting_review_version_does_not_bypass_frozen_marker(self):
        self.review(visual_contract_version="", release_version="2.3.1")
        (self.paper / "task_paths.json").write_text(json.dumps({"visual_contract_version": "1"}))
        self.assert_issue("this run requires 1", True)

    def test_release_alone_enforces_new_contract(self):
        self.assertTrue(visual_contract_required({"release_version": "2.4.0"}))
        self.assertTrue(visual_contract_required({}, [{"release_version": "3.0.0"}]))
        self.assertFalse(visual_contract_required({"release_version": "2.3.1"}))

    def test_declared_no_figure_document_can_complete(self):
        self.edit("arm_observations", "data_location_type", "table")
        self.edit("observation_evidence", "source_kind", "table")
        self.edit("source_inventory", "source_kind", "table")
        self.edit("visual_page_review", "panel_ids", "[]")
        self.put("visual_panels", [])
        self.put("visual_value_positions", [])
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertTrue(any("do not discover unlisted" in w for w in r["warnings"]))

    def test_duplicate_headers_are_not_silently_collapsed(self):
        p = self.paper / "visual_panels.csv"
        p.write_text("panel_id,panel_id\nP1,P1\n")
        self.assert_issue("duplicate", True)

    def test_verified_xy_mean_and_se_use_typed_chain_without_old_sd_log(self):
        self.generic(kind="SE")
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertEqual(self.rows("arm_observations")[0]["uncertainty_type"], "SE")
        self.assertEqual(self.rows("arm_observations")[0]["sd_derived"], "")

    def test_xy_ci_absolute_endpoints_stay_ci(self):
        self.generic(kind="CI95_lower_upper")
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)

    def test_xy_none_does_not_require_fake_error_bars(self):
        self.generic(kind="none")
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)

    def test_text_mean_and_graph_sd_stay_one_observation(self):
        self.generic(printed_mean=True)
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)
        self.assertEqual(self.rows("arm_observations")[0]["mean_value"], "42")
        self.assertEqual(self.rows("arm_observations")[0]["uncertainty_value"], "10")

    def test_generic_identity_missing_stays_candidate(self):
        self.generic(missing_identity=True)
        self.assert_issue("same complete known measurement_identity")

    def test_generic_point_position_mismatch_cannot_bypass_old_gate(self):
        self.generic()
        self.edit("visual_value_positions", "context_id", "other")
        self.assert_issue("generic point context_id mismatch", True)

    def test_generic_outcome_family_cannot_be_swapped_between_compatible_units(self):
        self.generic()
        self.edit("visual_panels", "outcome_family", "other_soil_concentration")
        self.assert_issue("generic outcome differs", True)

    def test_generic_crop_must_match_core_context(self):
        self.generic()
        self.edit("arm_observations", "crop_name", "different crop")
        self.assert_issue("generic crop differs", True)

    def test_generic_core_value_must_match_verified_coordinate(self):
        self.generic()
        self.edit("arm_observations", "mean_value", "40.001")
        self.assert_issue("differs from generic point", True)

    def test_generic_bundle_tamper_fails_closed(self):
        self.generic()
        p = self.paper / "figure_bundle" / "generic_values.csv"
        p.write_text(p.read_text().replace(",40,", ",41,", 1))
        self.assert_issue("generic bundle")

    def test_unreadable_sd_retains_type_and_blocks_without_guessed_sd(self):
        self.generic(unreadable=True)
        r = self.report()
        self.assertFalse(r["extraction_complete"])
        self.assertEqual(r["errors"], [], r)
        self.assertEqual(self.rows("arm_observations")[0]["uncertainty_type"], "SD")
        self.assertEqual(self.rows("arm_observations")[0]["uncertainty_value"], "")

    def test_known_graph_error_cannot_be_relabelled_not_reported(self):
        self.generic(unreadable=True)
        self.edit("visual_value_positions", "uncertainty_capture", "not_reported")
        self.edit("visual_value_positions", "uncertainty_type", "none")
        self.assert_issue("known uncertainty type was changed", True)

    def test_specific_xy_precision_flags_must_reach_core_notes(self):
        self.generic(precision=True)
        self.assert_issue("concrete precision flag [cap_grid_overlap]")

    def test_xy_precision_can_be_retained_without_treating_bounds_as_ci(self):
        value = self.generic(precision=True)
        notes = " ".join("[" + flag + "]" for flag in json.loads(value["precision_flags"]))
        self.edit("arm_observations", "extraction_notes", notes)
        notes += " pixel_reading_sensitivity_not_statistical_ci " + " ".join(json.loads(value["evidence_reference"]))
        self.edit("visual_value_positions", "notes", notes)
        r = self.report()
        self.assertTrue(r["extraction_complete"], r)

    def test_xy_unit_unresolved_preserves_axis_only_and_blocks_core(self):
        self.generic(unit_unknown=True)
        self.assert_issue("not usable after units/independent reads")

    def test_generic_factor_cannot_apply_unit_conversion_twice(self):
        self.generic()
        self.edit("visual_value_positions", "graph_to_reported_factor", "100")
        self.assert_issue("bundle already applied unit_factor", True)


if __name__ == "__main__":
    unittest.main()
