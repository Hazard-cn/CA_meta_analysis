"""Synthetic regressions for delivery gates, not a source-value audit."""
from __future__ import annotations

import copy
import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "scripts"))
from evidence_contract import METADATA_FIELDS, PAPER_REVIEW_TEMPLATE, SCHEMA_VERSION, SIDECAR_HEADERS, TABLES
from merge_validate import merge
from validate_extraction import new_validation_report, read_csv, validate_paper, write_json_exclusive


def csv_write(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def modify(folder, table, field, value, row_index=0):
    header, rows, _ = read_csv(folder / f"{table}.csv")
    rows[row_index][field] = value
    csv_write(folder / f"{table}.csv", header, rows)


def complete_fixture(parent: Path, paper_id="A9999") -> Path:
    """Files only model declarations and relationships; no scientific claim."""
    folder = parent / paper_id
    (folder / "source" / "pages").mkdir(parents=True)
    (folder / "source" / "pages" / "page_0001.png").write_bytes(b"SYNTHETIC FILE-PRESENCE FIXTURE; NOT A REAL PDF IMAGE")
    image = "source/pages/page_0001.png"
    variables = read_csv(PACKAGE / "codebook" / "variable_codebook.csv")[1]
    headers = {table: read_csv(PACKAGE / "codebook" / f"{table}.csv")[0] for table in TABLES}
    rows = {table: {field: "" for field in headers[table]} for table in TABLES}
    for spec in variables:
        table, field = spec.get("table"), spec.get("variable")
        if table not in rows or spec.get("required") != "yes":
            continue
        dtype, allowed = spec.get("data_type"), spec.get("allowed_values_or_range", "")
        rows[table][field] = allowed.split("|")[0] if dtype == "categorical" and "|" in allowed else "2020-01-01" if dtype == "date" else "2020" if dtype == "integer" else "1" if dtype == "number" else "synthetic"
    for row in rows.values():
        row["paper_id"] = paper_id
    eid, tid, cid, oid = f"{paper_id}-E1", f"{paper_id}-T", f"{paper_id}-C", f"{paper_id}-O1"
    rows["papers"].update(extraction_completeness="complete", source_pdf_sha256="0" * 64)
    rows["experiments"].update(experiment_id=eid, site_id="S999999", experiment_family_id="F1")
    rows["treatment_arms"].update(experiment_id=eid, arm_id=tid)
    control = dict(rows["treatment_arms"], arm_id=cid, arm_role_default="comparator")
    rows["comparisons"].update(experiment_id=eid, comparison_id=f"{paper_id}-CMP1", treatment_arm_id=tid, control_arm_id=cid,
                               shared_control_id=f"{paper_id}-SC1", multiarm_set_id=f"{paper_id}-MA1")
    rows["arm_observations"].update(experiment_id=eid, arm_id=tid, arm_observation_id=oid,
        outcome_id="FP01", outcome_name_standard="grain_yield", outcome_name_reported="Grain yield",
        source_pdf_page="1", table_figure_id="Table 1", source_row_or_text="row 1",
        unit_reported="kg ha-1", unit_standard="kg ha-1", unit_conversion_factor="1",
        value_raw="1", row_context="Synthetic treatment", column_context="Synthetic year",
        sampling_event_id="S1", effect_cluster_id="D1", uncertainty_type="none")
    for table, row in rows.items():
        csv_write(folder / f"{table}.csv", headers[table], [row, control] if table == "treatment_arms" else [row])
    evidence = dict.fromkeys(SIDECAR_HEADERS["observation_evidence"], "")
    evidence.update(arm_observation_id=oid, paper_id=paper_id, source_kind="table", source_locator="PDF 1 Table 1 row 1", evidence_image=image,
        review_status="reviewed", reviewer="synthetic-reviewer", value_scale="reported", uncertainty_scale="none",
        n_basis="not_reported", statistic_level="arm_mean", definition_id="dry_grain_yield",
        measurement_basis="dry matter", study_setting="field_in_situ", study_family_id="F1",
        sampling_event_id="S1", dependency_group_id="D1", cross_source_checked="yes")
    csv_write(folder / "observation_evidence.csv", SIDECAR_HEADERS["observation_evidence"], [evidence])
    inventory = dict.fromkeys(SIDECAR_HEADERS["source_inventory"], "")
    inventory.update(source_id="SRC1", paper_id=paper_id, source_pdf_page="1", table_figure_id="Table 1",
        source_kind="table", outcome_family="grain_yield", in_scope="yes", expected_observation_count="1",
        arm_observation_ids=oid, coverage_status="complete", evidence_image=image, review_status="reviewed")
    csv_write(folder / "source_inventory.csv", SIDECAR_HEADERS["source_inventory"], [inventory])
    csv_write(folder / "digitization_log.csv", SIDECAR_HEADERS["digitization_log"], [])
    csv_write(folder / "arm_scopes.csv", SIDECAR_HEADERS["arm_scopes"], [])
    csv_write(folder / "observation_digitization_links.csv", SIDECAR_HEADERS["observation_digitization_links"], [])
    metadata = []
    keys = {"experiments": "experiment_id", "treatment_arms": "arm_id", "arm_observations": "arm_observation_id"}
    for table, fields in METADATA_FIELDS.items():
        all_rows = [rows[table], control] if table == "treatment_arms" else [rows[table]]
        for row in all_rows:
            values = {field: row[field] for field in fields if row.get(field)}
            if table == "experiments":
                values["study_design_setting"] = "field_experiment"
            if table == "arm_observations":
                values["definition_id"] = evidence["definition_id"]
            for field, value in values.items():
                metadata.append(dict(table=table, record_id=row[keys[table]], field=field, reported_value=value,
                    normalized_value=value, definition="Synthetic documented definition.", source_pdf_page="1",
                    source_locator="PDF 1 text", evidence_image=image, review_status="reviewed", reviewer="synthetic-reviewer"))
    csv_write(folder / "metadata_evidence.csv", SIDECAR_HEADERS["metadata_evidence"], metadata)
    review = copy.deepcopy(PAPER_REVIEW_TEMPLATE)
    # Existing regression fixtures represent legacy schema-2.2 input. New-run
    # source-result fixtures explicitly opt into the v2.3 contract separately.
    for field in ("release_version", "integrity_contract_version", "review_contract_version", "source_result_ledger_complete", "source_result_inventory_complete", "visual_contract_version", "visual_census_complete", "visual_positions_complete"):
        review.pop(field, None)
    review.update(paper_id=paper_id, pdf_page_count=1, reviewed_pdf_pages=[1], inventory_complete=True,
        full_text_crosscheck_complete=True, metadata_review_complete=True, review_status="reviewed",
        reviewer="synthetic-reviewer", scope_outcome_families=["grain_yield"], pending_items=[])
    (folder / "paper_review.json").write_text(json.dumps(review), encoding="utf-8")
    (folder / "source" / "render_manifest.json").write_text(json.dumps({"page_count": 1,
        "pdf_sha256": "0" * 64, "pages": [{"page": 1, "image": "pages/page_0001.png", "text": "text/page_0001.txt"}]}), encoding="utf-8")
    return folder


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="validation_test_", dir=PACKAGE / "tests")
        self.base = Path(self.temp.name)
        self.paper = complete_fixture(self.base / "papers")

    def tearDown(self):
        assert self.base.resolve().is_relative_to((PACKAGE / "tests").resolve())
        self.temp.cleanup()

    def report(self):
        return validate_paper(self.paper)

    def test_complete_declarations_never_imply_source_accuracy(self):
        report = self.report()
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["blockers"], [])
        self.assertTrue(report["extraction_complete"])
        self.assertFalse(report["source_accuracy_verified"])
        self.assertFalse(report["analysis_ready"])

    def test_old_structural_pass_with_missing_figure_is_incomplete(self):
        modify(self.paper, "arm_observations", "mean_value", "")
        modify(self.paper, "arm_observations", "missing_reason", "not_extractable")
        modify(self.paper, "arm_observations", "data_location_type", "figure")
        modify(self.paper, "observation_evidence", "source_kind", "figure_pending")
        modify(self.paper, "observation_evidence", "missing_reason_standard", "figure_not_digitized")
        modify(self.paper, "source_inventory", "source_kind", "figure_pending")
        report = self.report()
        self.assertTrue(report["structure_valid"], report["errors"])
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("digitization pending" in value for value in report["blockers"]))

    def test_printed_figure_numbers_can_complete_without_digitization(self):
        modify(self.paper, "arm_observations", "data_location_type", "figure")
        modify(self.paper, "arm_observations", "extraction_method", "direct_text")
        modify(self.paper, "observation_evidence", "source_kind", "figure_printed")
        modify(self.paper, "source_inventory", "source_kind", "figure_printed")
        report = self.report()
        self.assertTrue(report["extraction_complete"], report)

    def test_digitized_figure_requires_files_and_independent_reread(self):
        modify(self.paper, "arm_observations", "data_location_type", "figure")
        modify(self.paper, "arm_observations", "extraction_method", "digitized_figure")
        modify(self.paper, "observation_evidence", "source_kind", "figure_digitized")
        modify(self.paper, "observation_evidence", "digitization_id", "DG1")
        modify(self.paper, "source_inventory", "source_kind", "figure_digitized")
        self.assertFalse(self.report()["extraction_complete"])
        record = dict.fromkeys(SIDECAR_HEADERS["digitization_log"], "synthetic")
        record.update(digitization_id="DG1", paper_id="A9999", arm_observation_ids="A9999-O1", source_pdf_page="1",
            table_figure_id="Table 1", evidence_image="source/pages/page_0001.png", error_bar_type="none",
            first_reader="reader1", independent_reader="reader2", review_status="reviewed", independent_review_status="reviewed")
        for field in ("calibration_file", "legend_mapping_file", "data_file", "independent_read_file"):
            record[field] = f"{field}.txt"
            (self.paper / record[field]).write_text("synthetic separate evidence", encoding="utf-8")
        csv_write(self.paper / "digitization_log.csv", SIDECAR_HEADERS["digitization_log"], [record])
        report = self.report()
        self.assertFalse(report["extraction_complete"], report)
        self.assertTrue(any("coordinate bundle" in issue for issue in report["blockers"]))
        modify(self.paper, "digitization_log", "independent_reader", "reader1")
        self.assertFalse(self.report()["extraction_complete"])

    def test_nan_and_infinite_numbers_rejected(self):
        for val in ("NaN", "Inf", "-Infinity"):
            with self.subTest(val=val):
                modify(self.paper, "arm_observations", "mean_value", val)
                self.assertFalse(self.report()["structure_valid"])

    def test_wrong_foreign_key_and_cross_experiment_links_rejected(self):
        modify(self.paper, "comparisons", "experiment_id", "unknown")
        self.assertTrue(any("foreign key" in error for error in self.report()["errors"]))

    def test_coordinate_range_and_raw_dms_rejected(self):
        modify(self.paper, "experiments", "latitude", "91")
        self.assertTrue(any("outside -90..90" in error for error in self.report()["errors"]))
        modify(self.paper, "experiments", "latitude", "30")
        header, rows, _ = read_csv(self.paper / "metadata_evidence.csv")
        entry = dict(rows[0], table="experiments", record_id="A9999-E1", field="latitude",
            reported_value="30°70′ N", normalized_value="30")
        csv_write(self.paper / "metadata_evidence.csv", header, rows + [entry])
        self.assertTrue(any("DMS" in error for error in self.report()["errors"]))

    def test_empty_duplicate_headers_and_ragged_rows_rejected(self):
        for content in ("", "paper_id,paper_id\nA9999,A9999\n", "paper_id,\nA9999,x\n", "paper_id\nA9999,x\n"):
            with self.subTest(content=content):
                (self.paper / "papers.csv").write_text(content, encoding="utf-8")
                self.assertFalse(self.report()["structure_valid"])

    def test_required_field_and_noninteger_n_rejected(self):
        modify(self.paper, "papers", "title", "")
        modify(self.paper, "arm_observations", "n", "3.5")
        errors = self.report()["errors"]
        self.assertTrue(any("required field" in issue for issue in errors))
        self.assertTrue(any("positive integer" in issue for issue in errors))

    def test_missing_sidecar_is_a_delivery_blocker(self):
        (self.paper / "observation_evidence.csv").unlink()
        report = self.report()
        self.assertTrue(report["structure_valid"], report["errors"])
        self.assertFalse(report["extraction_complete"])

    def test_inventory_counts_and_orphan_rows_block_completion(self):
        modify(self.paper, "source_inventory", "expected_observation_count", "2")
        self.assertFalse(self.report()["extraction_complete"])
        modify(self.paper, "source_inventory", "arm_observation_ids", "")
        self.assertTrue(any("no in-scope inventory" in issue for issue in self.report()["blockers"]))

    def test_true_zero_is_preserved_and_not_treated_as_missing(self):
        modify(self.paper, "arm_observations", "mean_value", "0")
        modify(self.paper, "arm_observations", "value_raw", "0")
        self.assertTrue(self.report()["extraction_complete"])
        modify(self.paper, "arm_observations", "missing_reason", "not_reported")
        modify(self.paper, "observation_evidence", "missing_reason_standard", "not_reported")
        self.assertFalse(self.report()["structure_valid"])

    def test_missing_evidence_and_false_review_claim_do_not_pass(self):
        (self.paper / "source" / "pages" / "page_0001.png").unlink()
        self.assertFalse(self.report()["extraction_complete"])
        self.assertFalse(self.report()["source_accuracy_verified"])

    def test_no_overwrite_and_input_overlap(self):
        output = self.base / "report.json"
        write_json_exclusive(output, {"first": True})
        with self.assertRaises(FileExistsError):
            write_json_exclusive(output, {"changed": True})
        self.assertEqual(json.loads(output.read_text()), {"first": True})
        with self.assertRaises(ValueError):
            merge(self.paper.parent, self.paper.parent / "merged", PACKAGE / "codebook")

    def test_incomplete_merge_needs_flag_and_still_returns_three(self):
        modify(self.paper, "observation_evidence", "review_status", "pending")
        report = merge(self.paper.parent, self.base / "report_only", PACKAGE / "codebook")
        self.assertFalse(report["exported"])
        self.assertFalse((self.base / "report_only" / "arm_observations.csv").exists())
        output = self.base / "draft_export"
        proc = subprocess.run([sys.executable, str(PACKAGE / "scripts" / "merge_validate.py"),
            "--input-dir", str(self.paper.parent), "--output-dir", str(output), "--allow-incomplete"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertTrue(json.loads((output / "validation_report.json").read_text())["draft"])
        self.assertTrue((output / "arm_observations.csv").exists())

    def test_existing_empty_output_directory_is_rejected(self):
        output = self.base / "existing"
        output.mkdir()
        with self.assertRaises(FileExistsError):
            merge(self.paper.parent, output, PACKAGE / "codebook")

    def test_negative_uncertainty_and_invalid_depth_rejected(self):
        modify(self.paper, "arm_observations", "uncertainty_type", "SD")
        modify(self.paper, "arm_observations", "uncertainty_value", "-1")
        modify(self.paper, "arm_observations", "soil_depth_top_cm", "20")
        modify(self.paper, "arm_observations", "soil_depth_bottom_cm", "10")
        errors = self.report()["errors"]
        self.assertTrue(any("uncertainty cannot be negative" in issue for issue in errors))
        self.assertTrue(any("invalid soil depth" in issue for issue in errors))

    def test_header_only_tables_cannot_be_complete(self):
        for table in TABLES:
            headers = read_csv(PACKAGE / "codebook" / f"{table}.csv")[0]
            csv_write(self.paper / f"{table}.csv", headers, [])
        report = self.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("no data rows" in issue for issue in report["blockers"]))

    def test_variance_must_use_squared_units(self):
        modify(self.paper, "arm_observations", "uncertainty_type", "variance")
        modify(self.paper, "arm_observations", "uncertainty_value", "4")
        modify(self.paper, "observation_evidence", "uncertainty_scale", "reported")
        modify(self.paper, "observation_evidence", "uncertainty_unit", "kg ha-1")
        self.assertTrue(any("squared unit" in issue for issue in self.report()["errors"]))
        modify(self.paper, "observation_evidence", "uncertainty_unit", "(kg ha-1)^2")
        self.assertTrue(self.report()["extraction_complete"], self.report())

    def test_wrong_source_page_is_not_accepted_as_reviewed(self):
        modify(self.paper, "arm_observations", "source_pdf_page", "2")
        modify(self.paper, "source_inventory", "source_pdf_page", "2")
        self.assertTrue(any("one-based PDF page" in issue for issue in self.report()["errors"]))

    def test_duplicate_primary_key_is_rejected(self):
        header, rows, _ = read_csv(self.paper / "arm_observations.csv")
        csv_write(self.paper / "arm_observations.csv", header, rows + rows)
        self.assertTrue(any("duplicate primary" in issue for issue in self.report()["errors"]))

    def test_cross_paper_primary_key_collision_is_rejected_by_merge(self):
        second = complete_fixture(self.paper.parent, "A9998")
        for table in ("experiments", "treatment_arms", "comparisons", "arm_observations"):
            header, rows, _ = read_csv(second / f"{table}.csv")
            for row in rows:
                row["experiment_id"] = "A9999-E1"
            csv_write(second / f"{table}.csv", header, rows)
        header, rows, _ = read_csv(second / "metadata_evidence.csv")
        for row in rows:
            if row["table"] == "experiments":
                row["record_id"] = "A9999-E1"
        csv_write(second / "metadata_evidence.csv", header, rows)
        report = merge(self.paper.parent, self.base / "collision", PACKAGE / "codebook")
        self.assertFalse(report["exported"])
        self.assertTrue(any("duplicate primary" in issue for issue in report["errors"]))

    def test_observational_scope_requires_explicit_opt_in(self):
        header, rows, _ = read_csv(self.paper / "metadata_evidence.csv")
        for row in rows:
            if row["field"] == "study_design_setting":
                row["normalized_value"] = row["reported_value"] = "farmer_observation"
        csv_write(self.paper / "metadata_evidence.csv", header, rows)
        self.assertFalse(self.report()["extraction_complete"])
        review = json.loads((self.paper / "paper_review.json").read_text())
        review["include_observational"] = True
        (self.paper / "paper_review.json").write_text(json.dumps(review), encoding="utf-8")
        self.assertTrue(self.report()["extraction_complete"], self.report())

    def test_malformed_review_boolean_is_not_truthy_pass(self):
        review = json.loads((self.paper / "paper_review.json").read_text())
        review["inventory_complete"] = "true"
        (self.paper / "paper_review.json").write_text(json.dumps(review), encoding="utf-8")
        self.assertFalse(self.report()["structure_valid"])

    def test_partial_date_and_lsd_not_treated_as_sd(self):
        modify(self.paper, "arm_observations", "measurement_start_date", "2020-09")
        modify(self.paper, "arm_observations", "uncertainty_type", "LSD")
        modify(self.paper, "arm_observations", "uncertainty_value", "1")
        modify(self.paper, "arm_observations", "sd_derived", "1")
        report = self.report()
        self.assertTrue(any("full ISO date" in issue for issue in report["errors"]))
        self.assertTrue(any("usable SD" in issue for issue in report["blockers"]))

    def test_empty_paper_folder_cannot_disappear_from_batch(self):
        (self.paper.parent / "A9998").mkdir()
        report = merge(self.paper.parent, self.base / "empty_paper", PACKAGE / "codebook")
        self.assertIn("A9998", report["paper_ids"])
        self.assertFalse(report["extraction_complete"])
        self.assertFalse(report["exported"])

    def test_missing_expected_paper_cannot_disappear_from_batch(self):
        (self.paper.parent / "batch_preparation.json").write_text(json.dumps({"schema_version": SCHEMA_VERSION,
            "papers": [{"paper_id": "A9999", "folder": "A9999"}, {"paper_id": "A9998", "folder": "A9998"}]}), encoding="utf-8")
        report = merge(self.paper.parent, self.base / "missing_paper", PACKAGE / "codebook")
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("Expected paper folder is missing" in issue for issue in report["errors"]))

    def test_pooled_mean_can_leave_years_inapplicable_with_field_evidence(self):
        modify(self.paper, "arm_observations", "measurement_year", "")
        modify(self.paper, "arm_observations", "years_since_adoption", "")
        modify(self.paper, "arm_observations", "missing_reason", "not_applicable")
        modify(self.paper, "observation_evidence", "statistic_level", "pooled_across_years")
        header, rows, _ = read_csv(self.paper / "metadata_evidence.csv")
        for row in rows:
            if row["table"] == "arm_observations" and row["field"] in {"measurement_year", "years_since_adoption"}:
                row.update(normalized_value="", reported_value="Pooled across two years; not applicable to a single year",
                           definition="This published pooled mean has no unique measurement year or adoption duration.")
        csv_write(self.paper / "metadata_evidence.csv", header, rows)
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertTrue(report["extraction_complete"], report)

    def test_non_mean_core_missing_reason_needs_explanation_not_structural_error(self):
        modify(self.paper, "arm_observations", "missing_reason", "not_reported")
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertFalse(report["extraction_complete"])
        header, rows, _ = read_csv(self.paper / "metadata_evidence.csv")
        entry = dict(rows[-1], table="arm_observations", record_id="A9999-O1", field="uncertainty_value",
                     normalized_value="", reported_value="Uncertainty not reported", definition="The paper reports this mean without dispersion.")
        csv_write(self.paper / "metadata_evidence.csv", header, rows + [entry])
        self.assertTrue(self.report()["extraction_complete"], self.report())

    def test_ontology_id_name_domain_mismatch_is_structural_error(self):
        modify(self.paper, "arm_observations", "outcome_name_standard", "soil_respiration")
        report = self.report()
        self.assertFalse(report["structure_valid"])
        self.assertTrue(any("conflicts with outcome_id" in issue for issue in report["errors"]))

    def test_unknown_outcome_or_metric_requires_mapping_review(self):
        modify(self.paper, "arm_observations", "outcome_metric", "concentration")
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertFalse(report["extraction_complete"])
        modify(self.paper, "arm_observations", "outcome_id", "NEW01")
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertTrue(any("ontology extension" in issue for issue in report["blockers"]))

    def test_candidate_triple_blank_is_a_structural_draft(self):
        for field in ("outcome_id", "outcome_domain", "outcome_name_standard"):
            modify(self.paper, "arm_observations", field, "")
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertTrue(any("candidate requires ontology" in issue for issue in report["blockers"]))

    def test_pending_figure_can_leave_unperformed_method_quality_blank(self):
        for field, value in (("mean_value", ""), ("extraction_method", ""), ("data_quality_code", ""),
                             ("missing_reason", "not_extractable"), ("data_location_type", "figure")):
            modify(self.paper, "arm_observations", field, value)
        modify(self.paper, "observation_evidence", "source_kind", "figure_pending")
        modify(self.paper, "observation_evidence", "missing_reason_standard", "figure_not_digitized")
        modify(self.paper, "source_inventory", "source_kind", "figure_pending")
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertFalse(report["extraction_complete"])
        modify(self.paper, "arm_observations", "mean_value", "3")
        self.assertFalse(self.report()["structure_valid"])

    def test_unknown_start_year_needs_field_specific_source_evidence(self):
        modify(self.paper, "experiments", "start_year", "")
        header, rows, _ = read_csv(self.paper / "metadata_evidence.csv")
        entry = next(row for row in rows if row["table"] == "experiments" and row["field"] == "start_year")
        entry.update(normalized_value="", reported_value="not reported", definition="The paper gives relative trial years, not a calendar establishment year.")
        csv_write(self.paper / "metadata_evidence.csv", header, rows)
        self.assertTrue(self.report()["extraction_complete"], self.report())
        csv_write(self.paper / "metadata_evidence.csv", header, [row for row in rows if row is not entry])
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertTrue(any("start_year: traceable" in issue for issue in report["blockers"]))

    def test_unknown_numeric_count_cannot_be_declared_complete(self):
        modify(self.paper, "source_inventory", "expected_observation_count", "unknown")
        modify(self.paper, "source_inventory", "notes", "The source does not enumerate the number of unshown results.")
        report = self.report()
        self.assertTrue(report["structure_valid"], report)
        self.assertTrue(any("unknown expected observation count" in issue for issue in report["blockers"]))

    def test_qualitative_coverage_is_reviewable_but_cannot_hide_linked_values(self):
        header, rows, _ = read_csv(self.paper / "source_inventory.csv")
        extra = dict(rows[0], source_id="SRC2", expected_observation_count="unknown", arm_observation_ids="",
                     coverage_status="qualitative_only", notes="Text reports direction only, explicitly says values are not shown.")
        csv_write(self.paper / "source_inventory.csv", header, rows + [extra])
        self.assertTrue(self.report()["extraction_complete"], self.report())
        modify(self.paper, "source_inventory", "arm_observation_ids", "A9999-O1", 1)
        self.assertTrue(any("zero linked" in issue for issue in self.report()["errors"]))

    def scope_fixture(self, scope_type="marginal_mean"):
        sid = "A9999-SCOPE1"
        members = ["A9999-T"] if scope_type == "pooled_across_years" else ["A9999-T", "A9999-C"]
        scope = dict(scope_id=sid, paper_id="A9999", experiment_id="A9999-E1", scope_type=scope_type,
                     scope_label="Explicit published aggregate", member_arm_ids=json.dumps(members),
                     averaged_over_factors=json.dumps(["year" if scope_type == "pooled_across_years" else "residue"]),
                     statistic_level=scope_type, source_definition="Source averages over the listed factor levels; not a complete treatment cell.",
                     source_pdf_page="1", source_locator="Table 1", evidence_image="source/pages/page_0001.png",
                     dependency_group_id="D1", review_status="reviewed", reviewer="synthetic-reviewer")
        csv_write(self.paper / "arm_scopes.csv", SIDECAR_HEADERS["arm_scopes"], [scope])
        modify(self.paper, "arm_observations", "arm_id", sid)
        modify(self.paper, "observation_evidence", "statistic_level", scope_type)
        return sid

    def test_scope_observation_enters_core_without_fake_arm_and_merges(self):
        sid = self.scope_fixture()
        report = self.report()
        self.assertTrue(report["extraction_complete"], report)
        self.assertNotIn(sid, {row["arm_id"] for row in read_csv(self.paper / "treatment_arms.csv")[1]})
        batch = merge(self.paper.parent, self.base / "scoped_merge", PACKAGE / "codebook")
        self.assertTrue(batch["exported"], batch)
        self.assertEqual(read_csv(self.base / "scoped_merge" / "arm_scopes.csv")[1][0]["scope_id"], sid)

    def test_scope_rejects_bad_members_comparison_reference_and_dependency(self):
        sid = self.scope_fixture()
        modify(self.paper, "arm_scopes", "member_arm_ids", '["A9999-T","A9998-C"]')
        self.assertTrue(any("same paper/experiment" in issue for issue in self.report()["errors"]))
        self.scope_fixture()
        modify(self.paper, "comparisons", "treatment_arm_id", sid)
        self.assertTrue(any("invalid foreign key" in issue for issue in self.report()["errors"]))
        modify(self.paper, "comparisons", "treatment_arm_id", "A9999-T")
        modify(self.paper, "arm_scopes", "dependency_group_id", "different")
        self.assertTrue(any("differs from referenced scope" in issue for issue in self.report()["errors"]))

    def test_scope_pooled_single_arm_and_collision(self):
        self.scope_fixture("pooled_across_years")
        self.assertTrue(self.report()["extraction_complete"], self.report())
        modify(self.paper, "arm_scopes", "scope_id", "A9999-T")
        modify(self.paper, "arm_observations", "arm_id", "A9999-T")
        self.assertTrue(any("collides" in issue for issue in self.report()["errors"]))

    def test_safe_selfcheck_only_allows_new_named_root_json(self):
        safe = new_validation_report(self.paper / "validation_selfcheck01.json", self.paper, PACKAGE / "codebook")
        write_json_exclusive(safe, {"synthetic": True})
        with self.assertRaises(FileExistsError):
            new_validation_report(safe, self.paper, PACKAGE / "codebook")
        for path in (self.paper / "source" / "validation_selfcheck.json", self.paper / "arm_observations.csv",
                     self.paper / "paper_review.json", self.paper / "validation_after_run.json"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                new_validation_report(path, self.paper, PACKAGE / "codebook")

    def test_model_review_does_not_set_independent_review(self):
        report = self.report()
        self.assertEqual(report["model_review_status"], "reviewed")
        self.assertEqual(report["independent_review_status"], "pending")
        self.assertFalse(report["source_accuracy_verified"])
        review = json.loads((self.paper / "paper_review.json").read_text())
        review.update(independent_review_status="reviewed", independent_reviewer=review["reviewer"])
        (self.paper / "paper_review.json").write_text(json.dumps(review), encoding="utf-8")
        self.assertFalse(self.report()["structure_valid"])

    def digitization_fixture(self, printed_mean=False, second_upper="78"):
        from digitize_from_points import POINT_FIELDS, create_bundle, digest
        raw = self.base / "synthetic_coordinates"
        raw.mkdir()
        (raw / "panel.png").write_bytes(b"SYNTHETIC COORDINATE GEOMETRY FIXTURE; NOT SOURCE PIXELS")
        panel = dict(panel_id="P1", image="panel.png", sha256=digest(raw / "panel.png"),
                     width=200, height=200, anchors=[{"x": 0, "y": 100, "value": 0},
                     {"x": 100, "y": 100, "value": 0}, {"x": 0, "y": 0, "value": 100}],
                     legend=[{"series_id": "S1"}], crop="synthetic", outcome="grain_yield", unit="kg ha-1",
                     source_pdf_page="1", table_figure_id="Figure 1", pixel_error=1)
        cal = {"paper_id": "A9999", "source_pdf_sha256": "0" * 64, "panels": [panel]}
        for name in ("first.json", "second.json"):
            (raw / name).write_text(json.dumps(cal), encoding="utf-8")
        first = dict.fromkeys(POINT_FIELDS, "")
        first.update(panel_id="P1", series_id="S1", year="2020", reader_id="reader1", x="50", mean_y="80",
                     upper_y="78", mean_status="readable", error_status="readable", error_bar_type="SD")
        csv_write(raw / "first.csv", POINT_FIELDS, [first])
        csv_write(raw / "second.csv", POINT_FIELDS, [dict(first, reader_id="reader2", upper_y=second_upper)])
        bundle = self.paper / "figure_bundle"
        create_bundle(raw / "first.json", raw / "first.csv", bundle, raw / "second.csv", raw / "second.json")
        values = read_csv(bundle / "digitized_values.csv")[1][0]
        for field, value in (("mean_value", "23" if printed_mean else values["mean_value"]),
                             ("value_raw", "23" if printed_mean else values["mean_value"]),
                             ("uncertainty_type", "SD"), ("uncertainty_value", values["sd_value"]),
                             ("data_location_type", "text" if printed_mean else "figure"),
                             ("table_figure_id", "Text paragraph" if printed_mean else "Figure 1"),
                             ("extraction_method", "direct_text" if printed_mean else "digitized_figure")):
            modify(self.paper, "arm_observations", field, value)
        for field, value in (("source_kind", "text" if printed_mean else "figure_digitized"), ("digitization_id", "DG1"),
                             ("uncertainty_scale", "reported"), ("uncertainty_unit", "kg ha-1")):
            modify(self.paper, "observation_evidence", field, value)
        modify(self.paper, "source_inventory", "source_kind", "text" if printed_mean else "figure_digitized")
        modify(self.paper, "source_inventory", "table_figure_id", "Text paragraph" if printed_mean else "Figure 1")
        log = dict.fromkeys(SIDECAR_HEADERS["digitization_log"], "")
        log.update(digitization_id="DG1", paper_id="A9999", arm_observation_ids="A9999-O1", tool="calibrated-pixel-reader",
                   tool_version="2.2.0", source_pdf_page="1", table_figure_id="Figure 1", evidence_image="figure_bundle/panel.png",
                   calibration_file="figure_bundle/calibration.json", legend_mapping_file="figure_bundle/calibration.json",
                   data_file="figure_bundle/digitized_values.csv", error_bar_type="SD", error_bar_notes="Synthetic SD cap minus bar top",
                   first_reader="reader1", independent_reader="reader2", independent_read_file="figure_bundle/raw_points_independent.csv",
                   independent_review_status="reviewed", tolerance_rule="Frozen pixel error tolerance", review_status="reviewed")
        csv_write(self.paper / "digitization_log.csv", SIDECAR_HEADERS["digitization_log"], [log])
        link = dict(arm_observation_id="A9999-O1", digitization_id="DG1", point_id=values["point_id"],
                    mean_source="printed" if printed_mean else "digitized", uncertainty_source="digitized",
                    graph_to_reported_factor="1", notes="Synthetic correspondence, never a source-accuracy claim")
        csv_write(self.paper / "observation_digitization_links.csv", SIDECAR_HEADERS["observation_digitization_links"], [link])
        return bundle

    def test_actual_coordinate_bundle_is_recomputed_and_core_numbers_checked(self):
        bundle = self.digitization_fixture()
        self.assertTrue(self.report()["extraction_complete"], self.report())
        modify(self.paper, "arm_observations", "mean_value", "999")
        self.assertTrue(any("core mean_value differs" in issue for issue in self.report()["errors"]))
        modify(self.paper, "arm_observations", "mean_value", "20")
        with (bundle / "raw_points_independent.csv").open("a", encoding="utf-8") as handle:
            handle.write("changed")
        report = self.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("changed bundle file" in issue for issue in report["blockers"]))

    def test_printed_mean_kept_while_graph_sd_uses_graph_bar_top(self):
        self.digitization_fixture(printed_mean=True)
        report = self.report()
        self.assertTrue(report["extraction_complete"], report)
        row = read_csv(self.paper / "arm_observations.csv")[1][0]
        self.assertEqual(row["mean_value"], "23")
        self.assertEqual(row["uncertainty_value"], "2")
        modify(self.paper, "arm_observations", "uncertainty_value", "5")
        self.assertTrue(any("core uncertainty_value differs" in issue for issue in self.report()["errors"]))

    def test_disagreeing_graph_sd_cannot_be_passed_by_reviewed_labels(self):
        self.digitization_fixture(second_upper="50")
        report = self.report()
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("agreed independent coordinate" in issue for issue in report["blockers"]))

    def test_single_year_graph_sd_does_not_describe_pooled_mean(self):
        self.digitization_fixture(printed_mean=True)
        modify(self.paper, "observation_evidence", "statistic_level", "pooled_across_years")
        self.assertTrue(any("single-year graph" in issue for issue in self.report()["blockers"]))

    def test_graph_year_and_scale_factor_are_checked(self):
        self.digitization_fixture()
        modify(self.paper, "arm_observations", "measurement_year", "2021")
        self.assertTrue(any("graph year differs" in issue for issue in self.report()["errors"]))
        modify(self.paper, "arm_observations", "measurement_year", "2020")
        modify(self.paper, "observation_digitization_links", "graph_to_reported_factor", "100")
        self.assertTrue(any("core mean_value differs" in issue for issue in self.report()["errors"]))
        modify(self.paper, "arm_observations", "mean_value", "2000")
        modify(self.paper, "arm_observations", "uncertainty_value", "200")
        self.assertTrue(self.report()["extraction_complete"], self.report())


if __name__ == "__main__":
    unittest.main()
