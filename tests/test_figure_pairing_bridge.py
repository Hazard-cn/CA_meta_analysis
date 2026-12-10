"""Current-contract synthetic validation -> merge -> pairing integration."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_visual_contract as visual_fixtures
import test_validation as fixtures
import test_pairing as pairing
from change_log_contract import INITIAL_CHANGE_LOG_MANIFEST, CHANGE_LOG_HEADER
from evidence_contract import TABLES
from merge_validate import merge
from validate_extraction import read_csv, validate_paper

PACKAGE = Path(__file__).resolve().parents[1]
builder = pairing.builder


class FigurePairingBridgeTests(unittest.TestCase):
    def setUp(self):
        self.fx = visual_fixtures.VisualContractTests()
        self.fx.setUp()
        self.paper = self.fx.paper
        self.base = self.fx.fx.base
        self.output_temp = tempfile.TemporaryDirectory(prefix="figure_pairing_output_", dir=PACKAGE / "tests")
        self.output_base = Path(self.output_temp.name)

    def tearDown(self):
        self.fx.tearDown()
        assert self.output_base.resolve().is_relative_to((PACKAGE / "tests").resolve())
        self.output_temp.cleanup()

    def fixture(self, kind="SD", unreadable=False, precision=False, printed_mean=False):
        point = self.fx.generic(kind=kind, unreadable=unreadable, precision=precision, printed_mean=printed_mean)
        # Use the latest full visual/result/change-log contracts explicitly.
        self.fx.review(release_version="2.5.0", integrity_contract_version="2.5")
        fixtures.csv_write(self.paper / "change_log.csv", CHANGE_LOG_HEADER, [])
        (self.paper / "change_log_manifest.json").write_text(json.dumps(INITIAL_CHANGE_LOG_MANIFEST))
        manifest_path = self.paper / "source/render_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        for page in manifest["pages"]:
            page["image_sha256"] = hashlib.sha256((self.paper / "source" / page["image"]).read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        flags = json.loads(point["precision_flags"])
        if flags:
            notes = " ".join("[" + f + "]" for f in flags) + " pixel_reading_sensitivity_not_statistical_ci "
            notes += " ".join(json.loads(point["evidence_reference"]))
            self.fx.edit("visual_value_positions", "notes", notes)
            self.fx.edit("arm_observations", "extraction_notes", notes)
        # Independent comparator mean is printed, with identical scientific
        # context and definition. The treatment uses the verified XY bundle.
        rows = self.fx.rows("arm_observations")
        oid = self.paper.name + "-O2"
        rows.append(dict(rows[0], arm_observation_id=oid, arm_id=self.paper.name + "-C",
            mean_value="30", value_raw="30", uncertainty_value="", uncertainty_type="none",
            table_figure_id="Table 2", data_location_type="table", extraction_method="direct_text", extraction_notes=""))
        self.fx.fx.put("arm_observations", rows)
        evs = self.fx.rows("observation_evidence")
        evs.append(dict(evs[0], arm_observation_id=oid, source_kind="table", uncertainty_scale="none",
            uncertainty_unit="", source_locator="PDF 1 Table 2 row control", digitization_id=""))
        self.fx.put("observation_evidence", evs)
        inv = self.fx.rows("source_inventory")
        inv.append(dict(inv[0], source_id="SRC_C", source_kind="table", table_figure_id="Table 2", arm_observation_ids=oid))
        self.fx.put("source_inventory", inv)
        ledger = self.fx.rows("source_result_ledger")
        ledger.append(dict(ledger[0], result_id="R_C", source_id="SRC_C", arm_observation_id=oid,
            treatment_scope_id=self.paper.name + "-C", value_raw="30", value_reported="30", source_locator="PDF 1 Table 2 row control"))
        self.fx.put("source_result_ledger", ledger)
        types = self.fx.rows("observation_result_types")
        types.append(dict(types[0], arm_observation_id=oid, source_locator="PDF 1 Table 2 row control"))
        self.fx.put("observation_result_types", types)
        metadata = self.fx.rows("metadata_evidence")
        metadata.extend(dict(r, record_id=oid) for r in list(metadata) if r["record_id"] == rows[0]["arm_observation_id"])
        self.fx.put("metadata_evidence", metadata)
        return point

    def data(self, folder=None):
        folder = folder or self.paper
        tables = {name: read_csv(folder / (name + ".csv"))[1] for name in TABLES}
        return (tables, *[read_csv(folder / (name + ".csv"))[1] for name in
                         ("observation_evidence", "metadata_evidence", "arm_scopes", "observation_result_types")])

    def merged(self, allow_incomplete=False):
        out = self.output_base / "merged"
        # Input discovery must only see the paper, not the standalone bundle
        # construction input directory, which has no core CSVs.
        report = merge(self.base, out, PACKAGE / "codebook", allow_incomplete=allow_incomplete)
        self.assertTrue(report["exported"], report)
        return out

    def test_full_current_contract_validation_merge_and_cli_pair(self):
        self.fixture(precision=True)
        report = validate_paper(self.paper)
        self.assertEqual(report["errors"], [], report)
        self.assertTrue(report["extraction_complete"], report)
        merged = self.merged()
        output = self.output_base / "pairs"
        run = subprocess.run([sys.executable, str(pairing.SCRIPT), "--input-dir", str(merged), "--output-dir", str(output)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        pair = read_csv(output / "observations.csv")[1][0]
        self.assertEqual(pair["pairing_status"], "matched")
        self.assertEqual(pair["treatment_mean"], "40.0")
        self.assertEqual(pair["treatment_sd_derived"], "10.0")
        self.assertEqual(pair["effect_size_raw"], "")
        self.assertEqual(pair["sampling_variance"], "")
        self.assertEqual(pair["analysis_readiness"], "not_ready")
        self.assertIn("cap_grid_overlap", pair["generation_notes"])
        proof = json.loads(read_csv(output / "pairing_review.csv")[1][0]["treatment_provenance_json"])[0]["figure_pairing_provenance"]
        self.assertIn("_evidence", proof["paper_root"])
        self.assertTrue(proof["bundle_manifest_sha256"])
        self.assertFalse(json.loads((output / "build_summary.json").read_text())["analysis_ready"])
        self.assertTrue((merged / "merged_change_log_manifest.json").is_file())

    def test_python_api_revalidates_current_source(self):
        self.fixture()
        rows, review = builder.build_pairs(*self.data(), source_dir=self.paper)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        data = self.data()
        data[0]["arm_observations"][0]["mean_value"] = "999"
        with self.assertRaisesRegex(ValueError, "differs from current source"):
            builder.build_pairs(*data, source_dir=self.paper)

    def test_forged_review_declarations_without_source_do_not_grant_pair(self):
        self.fixture()
        data = self.data()
        data[1][0]["review_status"] = "reviewed"
        data[1][0]["digitization_id"] = "pretend-verified-token"
        rows, _ = builder.build_pairs(*data)
        self.assertNotEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_mean"], "")

    def test_unreadable_uncertainty_allows_verified_mean_only_candidate(self):
        self.fixture(unreadable=True)
        report = validate_paper(self.paper)
        self.assertFalse(report["extraction_complete"])
        merged = self.merged(allow_incomplete=True)
        rows, _ = builder.build_pairs(*self.data(merged), source_dir=merged)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_mean"], 40)
        self.assertEqual(rows[0]["treatment_sd_derived"], "")
        self.assertIn("mean-only", rows[0]["generation_notes"])

    def test_not_reported_uncertainty_remains_absent(self):
        self.fixture(kind="none")
        rows, _ = builder.build_pairs(*self.data(), source_dir=self.paper)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_sd_derived"], "")

    def test_ci_preserved_but_never_used_as_sd(self):
        self.fixture(kind="CI95_lower_upper")
        rows, audit = builder.build_pairs(*self.data(), source_dir=self.paper)
        self.assertNotEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_sd_derived"], "")
        self.assertIn("CI endpoints preserved", rows[0]["generation_notes"])
        self.assertIn("20;50", audit[0]["treatment_provenance_json"])

    def test_merged_source_image_tamper_rejected_even_with_old_pass_report(self):
        self.fixture()
        merged = self.merged()
        image = merged / "_evidence" / self.paper.name / "figure_bundle/panels/source.png"
        image.write_bytes(image.read_bytes() + b"tampered")
        with self.assertRaisesRegex(ValueError, "Frozen evidence file changed"):
            builder.build_pairs(*self.data(merged), source_dir=merged)

    def test_current_bundle_numeric_tamper_rejected(self):
        self.fixture()
        path = self.paper / "figure_bundle/generic_values.csv"
        path.write_text(path.read_text().replace(",40,10,", ",99,10,"))
        with self.assertRaises(ValueError):
            builder.build_pairs(*self.data(), source_dir=self.paper)

    def test_current_page_tamper_rejected(self):
        self.fixture()
        (self.paper / self.fx.image).write_bytes(b"changed source page")
        with self.assertRaisesRegex(ValueError, "rendered source image hash"):
            builder.build_pairs(*self.data(), source_dir=self.paper)

    def test_missing_evidence_and_external_bundle_path_fail_closed(self):
        self.fixture()
        self.fx.edit("visual_value_positions", "bundle_dir", str(self.paper / "figure_bundle"))
        with self.assertRaisesRegex(ValueError, "internal and relative"):
            builder.build_pairs(*self.data(), source_dir=self.paper)

    def test_merged_origin_map_cannot_redirect_to_external_directory(self):
        self.fixture()
        merged = self.merged()
        (merged / "pairing_evidence_manifest.json").unlink()
        with self.assertRaisesRegex(ValueError, "internal frozen evidence"):
            builder.build_pairs(*self.data(merged), source_dir=merged)

    def test_duplicate_ao_position_and_wrong_units_are_rejected(self):
        self.fixture()
        positions = self.fx.rows("visual_value_positions")
        positions.append(dict(positions[0], position_id="V2"))
        self.fx.put("visual_value_positions", positions)
        with self.assertRaisesRegex(ValueError, "one AO/visual-position"):
            builder.build_pairs(*self.data(), source_dir=self.paper)

    def test_mixed_printed_mean_graphical_error_uses_same_bridge(self):
        self.fixture(printed_mean=True)
        rows, _ = builder.build_pairs(*self.data(), source_dir=self.paper)
        self.assertEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_mean"], 42)
        self.assertEqual(rows[0]["treatment_sd_derived"], 10)

    def test_merged_visual_sidecar_tampering_is_not_ignored(self):
        self.fixture()
        merged = self.merged()
        fixtures.modify(merged, "visual_value_positions", "graph_to_reported_factor", "10")
        with self.assertRaisesRegex(ValueError, "differs from current source.*visual_value_positions"):
            builder.build_pairs(*self.data(merged), source_dir=merged)

    def test_known_mean_cannot_waive_unrelated_review_blocker(self):
        self.fixture(unreadable=True)
        self.fx.review(metadata_review_complete=False)
        with self.assertRaisesRegex(ValueError, "metadata_review_complete"):
            builder.build_pairs(*self.data(), source_dir=self.paper)

    def test_unknown_conversion_cannot_use_in_memory_review_labels(self):
        data = pairing.fixture()
        for row in data[0]["arm_observations"]:
            row.update(unit_reported="custom source", unit_standard="custom target", unit_conversion_factor="2")
        for ev in data[1]:
            ev["uncertainty_unit"] = "custom source"
        for row in data[0]["arm_observations"]:
            data[2].append(dict(table="arm_observations", record_id=row["arm_observation_id"], field="unit_conversion_factor",
                reported_value="source-confirmed factor 2", normalized_value="2", definition="custom source * 2 = custom target", source_pdf_page="1", source_locator="Methods",
                evidence_image="pretend-existing.png", review_status="reviewed", reviewer="reader"))
        rows, _ = builder.build_pairs(*pairing.classified_data(data))
        self.assertNotEqual(rows[0]["pairing_status"], "matched")
        self.assertEqual(rows[0]["treatment_mean"], "")

    def test_runoff_direct_api_preserves_distinct_quantity(self):
        data = pairing.fixture()
        for row in data[0]["arm_observations"]:
            row.update(outcome_id="WT07", outcome_name_standard="surface_runoff_depth", outcome_metric="amount",
                       unit_reported="kg/ha", unit_standard="kg/ha")
        for ev in data[1]:
            ev["uncertainty_unit"] = "kg/ha"
        rows, _ = builder.build_pairs(*pairing.classified_data(data))
        self.assertNotEqual(rows[0]["pairing_status"], "matched")
        self.assertIn("Runoff standard unit", rows[0]["generation_notes"])

    def test_source_comparison_preserves_format_only_correction_difference(self):
        from figure_pairing_bridge import _same_rows
        with self.assertRaisesRegex(ValueError, "differs from current source"):
            _same_rows([{"old_value": " 1", "new_value": "1"}],
                       [{"old_value": "1", "new_value": "1"}], "change_log")


if __name__ == "__main__":
    unittest.main()
