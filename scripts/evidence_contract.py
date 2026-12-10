"""Versioned sidecar contract; the five v1.7 core CSV headers stay unchanged.

`reviewed` is an auditable declaration, never proof of source accuracy. All
evidence paths are relative to the individual paper folder. Semicolon separates
IDs and CI bounds. Raw source material is never modified by these helpers.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
from source_result_contract import RESULT_HEADERS, REVIEW_CONTRACT_VERSION
from visual_extraction_contract import VISUAL_HEADERS, VISUAL_CONTRACT_VERSION
from formula_contract import HEADERS as FORMULA_HEADERS

SCHEMA_VERSION = "2.2"
RELEASE_VERSION = "2.8.5"
INTEGRITY_CONTRACT_VERSION = "2.5"
TABLES = ("papers", "experiments", "treatment_arms", "comparisons", "arm_observations")
PRIMARY_KEYS = dict(zip(TABLES, ("paper_id", "experiment_id", "arm_id", "comparison_id", "arm_observation_id")))
SIDECAR_HEADERS = {
    "outcome_formula_evidence": FORMULA_HEADERS,
    **VISUAL_HEADERS,
    **RESULT_HEADERS,
    "observation_precision": "arm_observation_id,digitization_id,point_id,precision_flags,evidence_reference,precision_note,bounds_interpretation,review_status,reviewer".split(","),
    "observation_source_links": "source_id,arm_observation_id,source_role,reported_value,unit_reported,source_locator,evidence_image,review_status,reviewer,notes".split(","),
    "observation_digitization_links": "arm_observation_id,digitization_id,point_id,mean_source,uncertainty_source,graph_to_reported_factor,notes".split(","),
    "arm_scopes": "scope_id,paper_id,experiment_id,scope_type,scope_label,member_arm_ids,averaged_over_factors,statistic_level,source_definition,source_pdf_page,source_locator,evidence_image,dependency_group_id,review_status,reviewer".split(","),
    "observation_evidence": "arm_observation_id,paper_id,source_kind,source_locator,evidence_image,review_status,reviewer,value_scale,uncertainty_scale,uncertainty_unit,n_basis,statistic_level,definition_id,measurement_basis,study_setting,study_family_id,sampling_event_id,dependency_group_id,missing_reason_standard,cross_source_checked,digitization_id".split(","),
    "source_inventory": "source_id,paper_id,source_pdf_page,table_figure_id,source_kind,outcome_family,in_scope,expected_observation_count,arm_observation_ids,coverage_status,evidence_image,review_status,notes".split(","),
    "digitization_log": "digitization_id,paper_id,arm_observation_ids,tool,tool_version,source_pdf_page,table_figure_id,evidence_image,calibration_file,legend_mapping_file,data_file,error_bar_type,error_bar_notes,first_reader,independent_reader,independent_read_file,independent_review_status,tolerance_rule,review_status,notes".split(","),
    "metadata_evidence": "table,record_id,field,reported_value,normalized_value,definition,source_pdf_page,source_locator,evidence_image,review_status,reviewer".split(","),
}
OPTIONAL_SIDECARS = {"observation_source_links", "observation_precision", *RESULT_HEADERS, *VISUAL_HEADERS}
OPTIONAL_SIDECARS.add("outcome_formula_evidence")
CHANGE_LOG_HEADER = "source_version,table,record_id,field,old_value,new_value,source_pdf_page,table_figure_id,reason,review_status".split(",")
SIDECAR_HEADERS["change_log"] = CHANGE_LOG_HEADER
# Older batches remain inspectable. New 2.5 batches require both this CSV and
# the explicit manifest; presence of a legacy CSV still invokes its validation.
OPTIONAL_SIDECARS.add("change_log")
CHANGE_LOG_MANIFEST_TEMPLATE = {
    "contract_version": INTEGRITY_CONTRACT_VERSION,
    "mode": "initial_extraction",
    "source_version": "",
    "baseline": None,
}
SOURCE_KINDS = {"table", "text", "figure_printed", "figure_digitized", "figure_pending", "figure_reference"}
REVIEW_STATUSES = {"pending", "reviewed", "unresolved"}
SCOPE_TYPES = {"marginal_mean", "pooled_across_arms", "pooled_across_years", "overall_mean", "reported_contrast"}
COVERAGE_STATUSES = {"complete", "partial", "unextracted", "out_of_scope", "qualitative_only", "no_extractable_mean"}
MISSING_REASONS = {"not_reported", "not_applicable", "unclear", "figure_not_digitized", "not_extractable", "author_contact_pending"}
OBS_ENUMS = {
    "source_kind": SOURCE_KINDS - {"figure_reference"},
    "review_status": REVIEW_STATUSES,
    "value_scale": {"reported", "standard"},
    "uncertainty_scale": {"reported", "standard", "none"},
    "n_basis": {"independent_experimental_units", "observational_independent_units", "subsamples", "repeated_measurements", "not_reported", "unclear"},
    "statistic_level": {"arm_mean", "marginal_mean", "interaction_cell", "pooled_across_years", "pooled_across_arms", "overall_mean", "reported_contrast", "other", "unclear"},
    "study_setting": {"field_in_situ", "field_sampled_lab_analyzed", "ex_situ_lab", "mixed", "unclear"},
    "missing_reason_standard": MISSING_REASONS,
    "cross_source_checked": {"yes", "no"},
}
DESIGN_SETTINGS = {"field_experiment", "farmer_observation", "pot_or_simulation", "other", "unclear"}
METADATA_FIELDS = {
    "experiments": {"latitude", "longitude", "soil_classification_reported", "start_year", "end_year", "measurement_context", "experimental_unit", "experiment_family_id"},
    "treatment_arms": {"soil_inversion", "arm_established_year"},
    "arm_observations": {"n", "measurement_year", "years_since_adoption", "soil_depth_top_cm", "soil_depth_bottom_cm", "measurement_start_date", "measurement_end_date"},
}
METADATA_EXTRA_FIELDS = {"definition_id", "measurement_basis", "statistic_level", "study_setting", "n_basis", "study_family_id", "dependency_group_id", "study_design_setting", "unit_conversion_factor"}
PAPER_REVIEW_TEMPLATE = {
    "schema_version": SCHEMA_VERSION,
    "release_version": RELEASE_VERSION,
    "integrity_contract_version": INTEGRITY_CONTRACT_VERSION,
    "review_contract_version": REVIEW_CONTRACT_VERSION,
    "visual_contract_version": VISUAL_CONTRACT_VERSION,
    "visual_census_complete": False,
    "visual_positions_complete": False,
    "source_result_ledger_complete": False,
    "source_result_inventory_complete": False,
    "paper_id": "",
    "include_observational": False,
    "pdf_page_count": 0,
    "reviewed_pdf_pages": [],
    "inventory_complete": False,
    "full_text_crosscheck_complete": False,
    "metadata_review_complete": False,
    "review_status": "pending",
    "reviewer": "",
    "independent_review_status": "pending",
    "independent_reviewer": "",
    "scope_outcome_families": [],
    "pending_items": ["Populate the inventory and review source pages before claiming completion."],
    "analysis_policy_notes": [],
    "notes": "Completion statements are declarations; source_accuracy_verified and analysis_ready remain false.",
}


def integrity_contract_required(review, task_metadata=()):
    """A preparation marker prevents removing one review flag to bypass checks."""
    for record in (review, *task_metadata):
        if str(record.get("integrity_contract_version", "")) == INTEGRITY_CONTRACT_VERSION:
            return True
        parts = str(record.get("release_version", "")).split(".")
        if len(parts) >= 2 and all(part.isdigit() for part in parts[:2]):
            if tuple(map(int, parts[:2])) >= (2, 5):
                return True
    return False


def create_templates(destination: Path) -> None:
    """Create sidecar templates exclusively; never replace an existing file."""
    destination.mkdir(parents=True, exist_ok=True)
    for name, header in SIDECAR_HEADERS.items():
        with (destination / f"{name}.csv").open("x", encoding="utf-8", newline="") as handle:
            csv.writer(handle, lineterminator="\n").writerow(header)
    for name in ("baseline_source_evidence.json", "result_relation_unit_evidence.json", "nonmean_source_evidence.json"):
        with (destination / name).open("x", encoding="utf-8") as handle:
            json.dump({"version": "1", "records": []}, handle, ensure_ascii=False, indent=2)
    with (destination / "paper_review.json").open("x", encoding="utf-8") as handle:
        json.dump(PAPER_REVIEW_TEMPLATE, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with (destination / "change_log_manifest.json").open("x", encoding="utf-8") as handle:
        json.dump(CHANGE_LOG_MANIFEST_TEMPLATE, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


if __name__ == "__main__":
    import argparse
    from path_safety import new_directory
    parser = argparse.ArgumentParser(description="Create the v2.2 sidecar templates in a new directory.")
    parser.add_argument("--output-dir", type=Path, required=True)
    create_templates(new_directory(parser.parse_args().output_dir))
