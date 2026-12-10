#!/usr/bin/env python3
"""v2.8.0: build auditable, review-only pairs; never estimate effects.

Usage:
  python build_observations_from_arm_observations.py --input-dir INPUT --output-dir NEW_DIR

INPUT contains the five v1.7 core tables, observation_evidence.csv,
observation_result_types.csv, and optional
metadata_evidence.csv, plus arm_scopes.csv when aggregate scopes are present.
Scope observations are retained in a separate pairing exclusion ledger and are
never candidates for pair construction in this version.
--review-delivery preserves structurally valid pending sources and excludes
each pending paper from all numeric pair selection. The default remains strict.
Definition/n provenance is required before those values
can be used. NEW_DIR must not exist. All source files are opened read-only.
The legacy three-positional-argument interface intentionally fails closed.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from path_safety import check_output_location
from figure_pairing_bridge import validate_figure_pairing, validate_review_delivery
from numeric_contract import validate_numeric_contract
from dependency_contract import dependency_issues_by_comparison
from runoff_contract import validate_runoff
from formula_contract import formula_family, identity as formula_identity, normalized as formula_normalized, validate_formula_contract
from management_contract import validate_management_contract

OBSERVATIONS_HEADER = [
    "observation_id", "paper_id", "experiment_id", "comparison_id",
    "treatment_arm_id", "control_arm_id",
    "treatment_arm_observation_id", "control_arm_observation_id",
    "effect_cluster_id", "shared_control_id", "sampling_event_id",
    "outcome_id", "outcome_domain", "outcome_name_standard", "outcome_name_reported", "outcome_metric",
    "higher_is_beneficial", "direction_multiplier",
    "crop_name", "crop_stage", "measurement_year", "years_since_adoption",
    "season_label", "timepoint_within_year", "measurement_start_date", "measurement_end_date",
    "soil_depth_top_cm", "soil_depth_bottom_cm", "depth_basis",
    "unit_reported", "unit_standard",
    "treatment_mean", "treatment_uncertainty_value", "treatment_uncertainty_type",
    "treatment_significance_letter", "treatment_n", "treatment_sd_derived",
    "control_mean", "control_uncertainty_value", "control_uncertainty_type",
    "control_significance_letter", "control_n", "control_sd_derived",
    "paired_or_repeated", "within_pair_correlation", "zero_or_negative_flag",
    "effect_size_method", "effect_size_raw", "effect_size_benefit_direction", "sampling_variance",
    "pairing_status", "match_confidence", "analysis_readiness", "synthesis_scope",
    "human_verification_status", "generation_notes",
]
CORE_MATCH_FIELDS = [
    "paper_id", "experiment_id", "outcome_id", "outcome_metric", "crop_name",
    "crop_stage", "measurement_year", "season_label", "timepoint_within_year",
    "measurement_start_date", "measurement_end_date", "soil_depth_top_cm",
    "soil_depth_bottom_cm", "depth_basis", "measurement_method", "unit_standard",
]
EVIDENCE_MATCH_FIELDS = [
    "definition_id", "statistic_level", "measurement_basis", "study_setting",
    "study_family_id", "sampling_event_id", "dependency_group_id",
]
EVIDENCE_FIELDS = [
    "arm_observation_id", "paper_id", "source_kind", "source_locator", "evidence_image",
    "review_status", "reviewer", "value_scale", "uncertainty_scale", "uncertainty_unit",
    "n_basis", "statistic_level", "definition_id", "measurement_basis", "study_setting",
    "study_family_id", "sampling_event_id", "dependency_group_id",
    "missing_reason_standard", "cross_source_checked", "digitization_id",
]
REVIEW_HEADER = [
    "observation_id", "paper_id", "experiment_id", "comparison_id", "pairing_status", "reason",
    "treatment_candidate_ids", "control_candidate_ids", "match_context_json",
    "treatment_provenance_json", "control_provenance_json", "shared_control_id", "multiarm_set_id",
]
SCOPE_FIELDS = [
    "scope_id", "paper_id", "experiment_id", "scope_type", "scope_label", "member_arm_ids",
    "averaged_over_factors", "statistic_level", "source_definition", "source_pdf_page",
    "source_locator", "evidence_image", "dependency_group_id", "review_status", "reviewer",
]
SCOPE_STATISTIC_LEVELS = {"marginal_mean", "pooled_across_arms", "pooled_across_years", "overall_mean", "reported_contrast"}
RESULT_TYPE_FIELDS = "arm_observation_id,result_type,approximate,denominator,definition,source_locator,evidence_image,review_status,reviewer".split(",")
RESULT_TYPES = {"mean", "composition_ratio", "relative_contrast"}
EXCLUSION_HEADER = [
    "arm_observation_id", "paper_id", "experiment_id", "scope_id", "statistic_level", "result_type",
    "pairing_status", "reason", "comparison_ids", "scope_provenance_json", "observation_provenance_json",
]
CORE_REQUIRED = {
    "papers": ["paper_id"],
    "experiments": ["experiment_id", "paper_id", "experiment_family_id", "experimental_unit"],
    "treatment_arms": ["arm_id", "paper_id", "experiment_id", "arm_role_default"],
    "comparisons": ["comparison_id", "paper_id", "experiment_id", "treatment_arm_id", "control_arm_id",
                    "comparator_eligible", "shared_control_id", "multiarm_set_id"],
    "arm_observations": list(dict.fromkeys([
        "arm_observation_id", "arm_id", *CORE_MATCH_FIELDS, "unit_reported", "unit_conversion_factor",
        "mean_value", "uncertainty_value", "uncertainty_type", "n", "effect_cluster_id", "sampling_event_id",
    ])),
}
PKS = {"papers": "paper_id", "experiments": "experiment_id", "treatment_arms": "arm_id",
       "comparisons": "comparison_id", "arm_observations": "arm_observation_id"}
UNSPECIFIED = {"", "unclear", "unknown", "not_reported", "pending", "na", "n/a"}


def clean(value):
    return str(value if value is not None else "").strip()


def number(value, field):
    """Reject non-finite input instead of letting NaN silently pass comparisons."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field}: expected a finite number") from None
    if not math.isfinite(result):
        raise ValueError(f"{field}: expected a finite number")
    return result


def read_csv(path, required=()):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        if len(header) != len(set(header)):
            raise ValueError(f"{path}: duplicate column names")
        missing = sorted(set(required) - set(header))
        if missing:
            raise ValueError(f"{path}: missing columns: {', '.join(missing)}")
        rows = []
        for line, row in enumerate(reader, 2):
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f"{path}:{line}: malformed CSV row")
            if any(clean(v) for v in row.values()):
                # Preserve original strings for comparison against frozen
                # sources, including format-only correction-log changes.
                rows.append(dict(row))
        return rows


def unique_index(rows, field, table):
    result = {}
    for row in rows:
        key = row.get(field, "")
        if not key or key in result:
            raise ValueError(f"{table}: missing or duplicate {field}: {key!r}; merge/reconcile first")
        result[key] = row
    return result


def metadata_index(rows):
    result = defaultdict(list)
    for row in rows:
        result[(row.get("table"), row.get("record_id"), row.get("field"))].append(row)
    return result


def scope_index(rows, indexes):
    """Resolve scope membership without manufacturing experimental treatment arms.

    This checks referential structure only. Source definitions and image paths
    remain declarations requiring the separate source review/validation workflow.
    """
    scopes = unique_index(rows, "scope_id", "arm_scopes")
    collision = set(scopes) & set(indexes["treatment_arms"])
    if collision:
        raise ValueError("scope IDs must not overlap real arm IDs: " + ", ".join(sorted(collision)))
    for sid, scope in scopes.items():
        pid, eid = scope.get("paper_id"), scope.get("experiment_id")
        experiment = indexes["experiments"].get(eid)
        if pid not in indexes["papers"] or not experiment or experiment.get("paper_id") != pid:
            raise ValueError(f"arm_scopes {sid}: invalid paper/experiment reference")
        for field in ("member_arm_ids", "averaged_over_factors"):
            try:
                entries = json.loads(scope.get(field, ""))
            except (TypeError, ValueError):
                raise ValueError(f"arm_scopes {sid}: {field} must be a JSON array") from None
            may_be_empty = field == "averaged_over_factors" and scope.get("scope_type") == "reported_contrast"
            if (not isinstance(entries, list) or (not entries and not may_be_empty) or
                    any(not isinstance(item, str) or not item.strip() or item != item.strip() for item in entries)
                    or len(entries) != len(set(entries))):
                raise ValueError(f"arm_scopes {sid}: {field} requires distinct nonblank JSON strings")
            if field == "member_arm_ids":
                # A reported contrast can compare one real arm across time;
                # its source definition and denominator identify the baseline.
                # Do not invent a second arm to represent that baseline.
                for aid in entries:
                    arm = indexes["treatment_arms"].get(aid)
                    if not arm or (arm.get("paper_id"), arm.get("experiment_id")) != (pid, eid):
                        raise ValueError(f"arm_scopes {sid}: member {aid} is not a real arm in the same paper/experiment")
        if (scope.get("scope_type") not in SCOPE_STATISTIC_LEVELS or
                scope.get("statistic_level") != scope.get("scope_type")):
            raise ValueError(f"arm_scopes {sid}: scope_type/statistic_level must identify the same aggregate level")
    return scopes


def result_type_index(rows, indexes):
    """Require complete explicit classification for Python and CLI callers.

    Missing classification must never turn a ratio into an arm mean. A
    non-mean value remains a source observation, but cannot enter pairing or
    arm-level SD/n derivation. Older Python calls fail with an actionable error.
    """
    if rows is None:
        raise ValueError("observation_result_types is required for all Python and CLI calls; implicit mean classification is disabled")
    result = unique_index(rows, "arm_observation_id", "observation_result_types")
    if set(result) != set(indexes["arm_observations"]):
        raise ValueError("observation_result_types must classify every core observation exactly once; no orphan IDs")
    for oid, record in result.items():
        if record.get("result_type") not in RESULT_TYPES:
            raise ValueError(f"observation_result_types {oid}: unknown result_type")
        if record["result_type"] == "relative_contrast":
            row = indexes["arm_observations"][oid]
            scope = indexes["arm_scopes"].get(row.get("arm_id"))
            if not scope or scope.get("scope_type") != "reported_contrast":
                raise ValueError(f"observation_result_types {oid}: relative_contrast requires a reported_contrast scope, not an invented arm mean")
    return result


def reviewed_metadata(meta, row_id, field, expected, numeric=False):
    """An agreed identifier alone is not evidence; preserve the complete definition."""
    candidates = meta.get(("arm_observations", row_id, field), [])
    accepted = []
    for item in candidates:
        if (item.get("review_status") != "reviewed" or not item.get("reviewer")
                or not item.get("definition") or not item.get("source_locator")
                or not item.get("source_pdf_page")):
            continue
        value = item.get("normalized_value", "")
        if numeric:
            try:
                matches = number(value, field) == number(expected, field)
            except ValueError:
                matches = False
        else:
            matches = value == expected
        if matches:
            accepted.append(item)
    # Multiple independently recorded sources are acceptable only if definitions agree.
    definitions = {item["definition"] for item in accepted}
    if len(definitions) != 1:
        return None
    # Unresolved metadata must never be silently ignored in favour of a convenient source.
    if len(accepted) != len(candidates):
        return None
    return accepted[0] if accepted else None


def standardize(row, evidence, meta, *, source_verified=False):
    """Return standard-scale values and notes. Never trust precomputed sd_derived."""
    numeric = validate_numeric_contract(row, evidence,
        conversion_evidence=meta.get(("arm_observations", row.get("arm_observation_id"), "unit_conversion_factor"), []) if source_verified else [],
        significance_evidence=meta.get(("arm_observations", row.get("arm_observation_id"), "significance_letter"), []) if source_verified else [])
    if numeric["errors"] or numeric["blockers"]:
        raise ValueError("; ".join(numeric["errors"] + numeric["blockers"]))
    runoff_issues = validate_runoff(row)
    if runoff_issues:
        raise ValueError("; ".join(runoff_issues))
    mean = number(row.get("mean_value"), "mean_value")
    scale = evidence.get("value_scale")
    unc_scale = evidence.get("uncertainty_scale")
    if scale not in {"reported", "standard"}:
        raise ValueError("value_scale must explicitly be reported or standard")
    if unc_scale not in {"reported", "standard", "none"}:
        raise ValueError("uncertainty_scale must explicitly be reported, standard or none")
    reported, standard = row.get("unit_reported", ""), row.get("unit_standard", "")
    if not standard or (scale == "reported" and not reported):
        raise ValueError("missing value unit")
    needs_factor = scale == "reported" or (row.get("uncertainty_value") and unc_scale == "reported")
    factor = number(row.get("unit_conversion_factor"), "unit_conversion_factor") if needs_factor else 1.0
    if factor <= 0:
        raise ValueError("unit_conversion_factor must be positive")
    if needs_factor and reported == standard and factor != 1:
        raise ValueError("same reported/standard units require factor=1")
    result = {"mean": mean * (factor if scale == "reported" else 1), "uncertainty_value": "",
              "uncertainty_type": "", "n": "", "sd_derived": ""}
    notes = []
    raw_n = row.get("n", "")
    n_evidence = None
    if raw_n:
        n = number(raw_n, "n")
        if n < 1 or not n.is_integer():
            raise ValueError("n must be a positive integer of independent experimental units")
        n_evidence = reviewed_metadata(meta, row["arm_observation_id"], "n", raw_n, numeric=True)
        if evidence.get("n_basis") == "independent_experimental_units" and n_evidence:
            result["n"] = n
        else:
            notes.append("n withheld: independent experimental-unit source not verified")
    raw_unc = row.get("uncertainty_value", "")
    kind = row.get("uncertainty_type", "").upper()
    if not raw_unc:
        if unc_scale != "none":
            raise ValueError("blank uncertainty requires uncertainty_scale=none")
        notes.append("uncertainty not reported; no imputation")
    else:
        unc = number(raw_unc, "uncertainty_value")
        if unc < 0:
            raise ValueError("uncertainty_value must not be negative")
        if kind in {"LSD", "BLSD"}:
            notes.append(f"{kind} is a comparison statistic; omitted from arm-level uncertainty")
        else:
            if kind not in {"SD", "SE", "SEM", "VARIANCE"}:
                raise ValueError("uncertainty type is not supported as arm-level uncertainty")
            if unc_scale not in {"reported", "standard"}:
                raise ValueError("reported uncertainty needs an explicit scale")
            source_unit = reported if unc_scale == "reported" else standard
            acceptable_units = {f"({source_unit})^2", f"{source_unit}^2"} if kind == "VARIANCE" else {source_unit}
            if not source_unit or evidence.get("uncertainty_unit") not in acceptable_units:
                raise ValueError("uncertainty_unit incompatible with its explicit scale/type")
            factor_unc = factor if unc_scale == "reported" else 1
            unc *= factor_unc ** (2 if kind == "VARIANCE" else 1)
            result["uncertainty_value"] = unc
            result["uncertainty_type"] = kind
            if kind == "SD":
                result["sd_derived"] = unc
            elif kind == "VARIANCE":
                result["sd_derived"] = math.sqrt(unc)
            elif result["n"] != "":
                result["sd_derived"] = unc * math.sqrt(result["n"])
            else:
                notes.append("SE-to-SD conversion withheld: independent n source not verified")
    if any(isinstance(v, float) and not math.isfinite(v) for v in result.values()):
        raise ValueError("standardization overflowed; inspect original value and conversion factor")
    return result, notes


def prepare(row, ev, meta, indexes):
    reasons = []
    figure_proof = indexes.get("figure_pairing_provenance", {}).get(row["arm_observation_id"])
    pid, eid, aid = row.get("paper_id"), row.get("experiment_id"), row.get("arm_id")
    source_pending = indexes.get("source_pending", {}).get(pid)
    analysis_pending = indexes.get("analysis_pending", {}).get(pid)
    if source_pending:
        reasons.append("source_pending: entire paper withheld from numeric pairing; see source_validation.json and pending_review.json")
    if analysis_pending:
        reasons.append("analysis_pending: source evidence retained; numeric pairing awaits separate analysis decisions; see analysis_pending.json")
    experiment, arm = indexes["experiments"].get(eid), indexes["treatment_arms"].get(aid)
    scope = indexes.get("arm_scopes", {}).get(aid)
    result_record = indexes["observation_result_types"][row["arm_observation_id"]]
    result_type = result_record["result_type"]
    if result_record:
        if (result_record.get("review_status") != "reviewed" or not result_record.get("reviewer") or
                not result_record.get("definition") or not result_record.get("source_locator")):
            reasons.append("result_type source review incomplete")
        if result_type != "mean":
            reasons.append("non-mean statistic excluded from automatic pairing by v2.3 policy")
            if not result_record.get("denominator"):
                reasons.append("non-mean statistic has no explicit denominator")
    if pid not in indexes["papers"] or not experiment or experiment.get("paper_id") != pid:
        reasons.append("observation paper/experiment relationship invalid")
    entity = scope or arm
    if not entity or (entity.get("paper_id"), entity.get("experiment_id")) != (pid, eid):
        reasons.append("observation arm relationship invalid")
    if not ev:
        reasons.append("missing observation_evidence")
        ev = {}
    if ev.get("paper_id") != pid:
        reasons.append("evidence paper_id mismatch")
    for key in EVIDENCE_MATCH_FIELDS:
        if clean(ev.get(key)).lower() in UNSPECIFIED:
            reasons.append(f"unresolved {key}")
    if ev.get("statistic_level") not in {"arm_mean", "interaction_cell", "other"} | SCOPE_STATISTIC_LEVELS:
        reasons.append("invalid statistic_level")
    if scope:
        reasons.append("aggregate scope excluded from pairing by v2.3 policy")
        for key in ("statistic_level", "dependency_group_id"):
            if not scope.get(key) or ev.get(key) != scope[key]:
                reasons.append(f"scope/evidence {key} mismatch")
    elif ev.get("statistic_level") in SCOPE_STATISTIC_LEVELS:
        reasons.append("aggregate statistic requires an explicit arm_scopes reference; excluded from pairing")
    elif ev.get("statistic_level") == "other":
        reasons.append("other statistic level requires explicit review; excluded from pairing")
    if ev.get("study_setting") not in {"field_in_situ", "field_sampled_lab_analyzed", "ex_situ_lab"}:
        reasons.append("unresolved study_setting")
    if ev.get("source_kind") not in {"table", "text", "figure_printed", "figure_digitized"}:
        reasons.append("source is missing or figure is not digitized")
    if not ev.get("source_locator") or ev.get("review_status") != "reviewed" or not ev.get("reviewer"):
        reasons.append("source review incomplete")
    if ev.get("cross_source_checked") != "yes":
        reasons.append("cross-source reconciliation incomplete")
    if ev.get("source_kind") in {"figure_printed", "figure_digitized"} and not ev.get("evidence_image"):
        reasons.append("figure evidence image missing")
    if ev.get("source_kind") == "figure_digitized" and not ev.get("digitization_id") and not figure_proof:
        reasons.append("digitization provenance missing")
    if (ev.get("source_kind") in {"figure_printed", "figure_digitized"} or ev.get("digitization_id")) and not figure_proof:
        reasons.append("digitized observation excluded: source_dir is required to independently validate the current figure evidence and digitization bundle")
    if row.get("sampling_event_id") and row["sampling_event_id"] != ev.get("sampling_event_id"):
        reasons.append("sampling_event_id differs between source and sidecar")
    if experiment and experiment.get("experiment_family_id") and experiment["experiment_family_id"] != ev.get("study_family_id"):
        reasons.append("study_family_id differs from experiment family")
    if ev.get("missing_reason_standard"):
        reasons.append("observation has unresolved/missing value reason")
    if not row.get("outcome_id") or not row.get("outcome_metric"):
        reasons.append("outcome identity/metric missing; name fallback is disabled")
    definition_meta = reviewed_metadata(meta, row["arm_observation_id"], "definition_id", ev.get("definition_id"))
    if not definition_meta:
        reasons.append("definition lacks consistent reviewed source metadata")
    definition = definition_meta["definition"] if definition_meta else ""
    context = {key: row.get(key, "") for key in CORE_MATCH_FIELDS}
    context.update({key: ev.get(key, "") for key in EVIDENCE_MATCH_FIELDS})
    context["definition_text"] = definition
    context["effect_cluster_id"] = row.get("effect_cluster_id", "")
    context["result_type"] = result_type
    # Explicit reported denominators are part of scientific identity even in
    # legacy standalone calls. Equal broad definitions cannot override them.
    context["result_denominator"] = formula_normalized(result_record.get("denominator"))
    formula = indexes.get("formula_by_observation", {}).get(row["arm_observation_id"])
    if formula_family(row):
        if not formula:
            reasons.extend(indexes.get("formula_issues", {}).get(row["arm_observation_id"],
                ["WUE/NUE formula source pending: source_dir and verified formula evidence are required; no numerical pairing"]))
        else:
            context["formula_identity"] = formula_identity(formula)
    values, notes = {}, []
    if source_pending:
        notes.append("source_pending: original values and candidates retained; no standardization, n reconstruction or SD derivation")
    elif analysis_pending:
        notes.append("analysis_pending: reported values retained without automatic standardization, n reconstruction or SD derivation")
    elif result_type != "mean" or scope or ev.get("statistic_level") in SCOPE_STATISTIC_LEVELS:
        notes.append("excluded scope/non-mean values remain in core source records; no standardization, n reconstruction or SD derivation")
    else:
        try:
            values, notes = standardize(row, ev, meta, source_verified=indexes.get("current_source_verified", False))
        except (ValueError, OverflowError) as exc:
            reasons.append(str(exc))
    if figure_proof:
        notes.extend(figure_proof.get("notes", []))
        if row.get("uncertainty_type") == "CI95_lower_upper":
            reasons.append("CI endpoints preserved in source; automatic pairing has no approved CI-to-SD rule")
    return {"row": row, "evidence": ev, "context": context, "reasons": reasons,
            "values": values, "notes": notes, "scope": scope, "result_type": result_type,
            "formula_provenance": formula,
            "result_type_provenance": result_record, "figure_pairing_provenance": figure_proof}


def comparison_issues(comp, indexes, control_use):
    issues = []
    pid, eid = comp.get("paper_id"), comp.get("experiment_id")
    t, c = comp.get("treatment_arm_id"), comp.get("control_arm_id")
    if not t or not c or t == c:
        issues.append("comparison requires two distinct arms")
    if comp.get("comparator_eligible") != "yes":
        issues.append("comparator_eligible is not yes")
    experiment = indexes["experiments"].get(eid)
    if pid not in indexes["papers"] or not experiment or experiment.get("paper_id") != pid:
        issues.append("comparison paper/experiment relationship invalid")
    for aid in (t, c):
        arm = indexes["treatment_arms"].get(aid)
        if not arm or (arm.get("paper_id"), arm.get("experiment_id")) != (pid, eid):
            issues.append(f"comparison arm {aid} belongs to a different or absent paper/experiment")
    control = indexes["treatment_arms"].get(c, {})
    if control.get("arm_role_default") not in {"intervention", "comparator", "either"}:
        issues.append("control arm_role_default is background_reference, missing, or invalid")
    if control_use[(pid, eid, c)] > 1 and not comp.get("shared_control_id"):
        issues.append("shared control requires explicit shared_control_id")
    issues.extend(indexes.get("dependency_issues", {}).get(comp.get("comparison_id"), []))
    issues.extend(indexes.get("management_issues", {}).get(comp.get("comparison_id"), []))
    return issues


def provenance(candidates):
    return [{"arm_observation_id": r["row"]["arm_observation_id"], "source": r["evidence"],
             "issues": r["reasons"], "conversion_notes": r["notes"],
             "reported_mean": r["row"].get("mean_value"),
             "reported_uncertainty": r["row"].get("uncertainty_value"),
             "reported_n": r["row"].get("n"), "ignored_precomputed_sd": r["row"].get("sd_derived", ""),
             "scope": r.get("scope"), "result_type_provenance": r.get("result_type_provenance"),
             "formula_provenance": r.get("formula_provenance"),
             "figure_pairing_provenance": r.get("figure_pairing_provenance")}
            for r in candidates]


def make_pair(comp, ts, cs, obs_id, status, reason, context, indexes):
    out = {field: "" for field in OBSERVATIONS_HEADER}
    out.update({field: comp.get(field, "") for field in ["paper_id", "experiment_id", "comparison_id",
                "treatment_arm_id", "control_arm_id", "shared_control_id"]})
    out.update(observation_id=obs_id, pairing_status=status, analysis_readiness="not_ready",
               synthesis_scope="review_only", human_verification_status="requires_pair_and_source_review",
               generation_notes=reason)
    if status == "matched":
        (t,), (c,) = ts, cs
        src = t["row"]
        for field in ["outcome_id", "outcome_domain", "outcome_name_standard", "outcome_name_reported",
                      "outcome_metric", "higher_is_beneficial", "direction_multiplier", "crop_name", "crop_stage",
                      "measurement_year", "years_since_adoption", "season_label", "timepoint_within_year",
                      "measurement_start_date", "measurement_end_date", "soil_depth_top_cm", "soil_depth_bottom_cm",
                      "depth_basis", "unit_standard"]:
            out[field] = src.get(field, "")
        if src.get("unit_reported") == c["row"].get("unit_reported"):
            out["unit_reported"] = src.get("unit_reported", "")
        out["effect_cluster_id"] = src.get("effect_cluster_id") or t["evidence"]["dependency_group_id"]
        out["sampling_event_id"] = t["evidence"]["sampling_event_id"]
        experiment = indexes["experiments"][comp["experiment_id"]]
        out["paired_or_repeated"] = experiment.get("repeated_measurement", "")
        for side, record in [("treatment", t), ("control", c)]:
            out[f"{side}_arm_observation_id"] = record["row"]["arm_observation_id"]
            for field, value in record["values"].items():
                out[f"{side}_{field}"] = value
            out[f"{side}_significance_letter"] = record["row"].get("significance_letter", "")
        out["zero_or_negative_flag"] = "yes" if min(t["values"]["mean"], c["values"]["mean"]) <= 0 else "no"
        out["match_confidence"] = "exact_context_match_pending_human_pair_review"
        out["generation_notes"] = "; ".join([reason, "means and eligible uncertainty use unit_standard; no effect estimation",
                                            *t["notes"], *c["notes"]])
    # Nonmatched records deliberately have no selected observation IDs or numeric values.
    audit = {"observation_id": obs_id, "paper_id": comp.get("paper_id", ""),
             "experiment_id": comp.get("experiment_id", ""), "comparison_id": comp.get("comparison_id", ""),
             "pairing_status": status, "reason": reason,
             "treatment_candidate_ids": json.dumps([r["row"]["arm_observation_id"] for r in ts], ensure_ascii=False),
             "control_candidate_ids": json.dumps([r["row"]["arm_observation_id"] for r in cs], ensure_ascii=False),
             "match_context_json": json.dumps(context, ensure_ascii=False, sort_keys=True),
             "treatment_provenance_json": json.dumps(provenance(ts), ensure_ascii=False),
             "control_provenance_json": json.dumps(provenance(cs), ensure_ascii=False),
             "shared_control_id": comp.get("shared_control_id", ""), "multiarm_set_id": comp.get("multiarm_set_id", "")}
    return out, audit


def prepare_inputs(tables, evidence_rows, metadata_rows=(), scope_rows=(), result_type_rows=None, *, source_dir=None, review_delivery=False):
    indexes = {name: unique_index(tables[name], PKS[name], name) for name in CORE_REQUIRED}
    indexes["arm_scopes"] = scope_index(scope_rows, indexes)
    indexes["observation_result_types"] = result_type_index(result_type_rows, indexes)
    indexes["dependency_issues"] = dependency_issues_by_comparison(tables["comparisons"])
    # Even legacy standalone calls must not label explicitly different inputs
    # as balanced or present a recorded mixed intervention as tillage-only.
    management = validate_management_contract(None, dict(tables, arm_scopes=scope_rows), required=False)
    if management["errors"]:
        raise ValueError("Management source evidence invalid: " + "; ".join(management["errors"]))
    indexes["management_issues"] = management["comparison_blockers"]
    indexes["formula_by_observation"], indexes["formula_issues"] = {}, {}
    formula_targets = [r for r in tables["arm_observations"] if formula_family(r)]
    if formula_targets and source_dir is not None:
        source = Path(source_dir)
        if (source / "pairing_evidence_manifest.json").exists():
            from figure_pairing_bridge import current_roots
            roots, _ = current_roots(source, set(indexes["papers"]))
        elif len(indexes["papers"]) == 1:
            roots = {next(iter(indexes["papers"])): source}
        else:
            raise ValueError("WUE/NUE formula pairing requires frozen per-paper source evidence")
        for pid, root in roots.items():
            subset = {name: [r for r in rows if r.get("paper_id") == pid] for name, rows in tables.items()}
            checked = validate_formula_contract(root, subset, required=True)
            if checked["errors"]:
                raise ValueError("Formula source evidence invalid: " + "; ".join(checked["errors"]))
            indexes["formula_by_observation"].update(checked["formula_by_observation"])
            indexes["formula_issues"].update(checked["issues_by_observation"])
    has_figure = any(r.get("source_kind") in {"figure_printed", "figure_digitized"} or r.get("digitization_id") for r in evidence_rows)
    if source_dir is not None:
        # Mixed printed means with graph-derived errors also require the full
        # visual evidence path, even when primary source_kind remains table.
        from figure_pairing_bridge import _rows
        visual_path = Path(source_dir) / "visual_value_positions.csv"
        has_figure = (has_figure or (visual_path.is_file() and bool(_rows(visual_path)))
                      or (Path(source_dir) / "pairing_evidence_manifest.json").is_file()
                      or any((Path(source_dir) / name).exists() for name in (
                          "paper_review.json", "task_paths.json", "actual_task_paths.json",
                          "source_context_evidence.json", "management_evidence.json",
                          "outcome_formula_evidence.csv")))
        if has_figure and not (Path(source_dir) / "pairing_evidence_manifest.json").exists() and not (Path(source_dir) / "paper_review.json").is_file():
            raise ValueError("current source contract requires paper_review.json or internal frozen evidence; deleting review evidence cannot downgrade a new extraction to legacy pairing")
    if review_delivery:
        if source_dir is None:
            raise ValueError("review_delivery requires current source_dir; in-memory review labels cannot grant delivery")
        delivery = validate_review_delivery(source_dir, tables, evidence_rows, metadata_rows, scope_rows, result_type_rows)
        indexes["review_delivery"] = delivery
        indexes["figure_pairing_provenance"] = delivery["figure_provenance"]
        indexes["source_pending"] = delivery["source_pending"]
        indexes["analysis_pending"] = delivery["analysis_pending"]
    else:
        indexes["figure_pairing_provenance"] = validate_figure_pairing(source_dir, tables, evidence_rows,
            metadata_rows, scope_rows, result_type_rows) if source_dir is not None and has_figure else {}
    indexes["current_source_verified"] = source_dir is not None and has_figure
    ev_index = unique_index(evidence_rows, "arm_observation_id", "observation_evidence")
    unknown = set(ev_index) - set(indexes["arm_observations"])
    if unknown:
        raise ValueError("orphan observation_evidence IDs: " + ", ".join(sorted(unknown)))
    meta = metadata_index(metadata_rows)
    by_arm = defaultdict(list)
    for row in sorted(tables["arm_observations"], key=lambda r: r["arm_observation_id"]):
        by_arm[row.get("arm_id")].append(prepare(row, ev_index.get(row["arm_observation_id"]), meta, indexes))
    return indexes, by_arm


def pairing_exclusions(tables, evidence_rows, metadata_rows=(), scope_rows=(), result_type_rows=None, *, source_dir=None, review_delivery=False):
    """Each aggregate/non-mean observation is retained, even without comparisons."""
    _, by_arm = prepare_inputs(tables, evidence_rows, metadata_rows, scope_rows, result_type_rows,
                              source_dir=source_dir, review_delivery=review_delivery)
    return _pairing_exclusions_prepared(tables, by_arm)


def _pairing_exclusions_prepared(tables, by_arm):
    exclusions = []
    for aid, records in by_arm.items():
        for record in records:
            level, scope = record["evidence"].get("statistic_level"), record["scope"]
            nonmean = record["result_type"] != "mean"
            if not nonmean and not scope and level not in SCOPE_STATISTIC_LEVELS:
                continue
            row = record["row"]
            exclusions.append({
                "arm_observation_id": row["arm_observation_id"], "paper_id": row.get("paper_id", ""),
                "experiment_id": row.get("experiment_id", ""), "scope_id": aid if scope else "",
                "statistic_level": level, "result_type": record["result_type"],
                "pairing_status": "excluded_non_mean_statistic" if nonmean else "excluded_aggregate_scope",
                "reason": "; ".join(record["reasons"]),
                "comparison_ids": json.dumps([comp["comparison_id"] for comp in tables["comparisons"]
                    if aid in (comp.get("treatment_arm_id"), comp.get("control_arm_id"))], ensure_ascii=False),
                "scope_provenance_json": json.dumps(scope or {}, ensure_ascii=False, sort_keys=True),
                "observation_provenance_json": json.dumps(provenance([record])[0], ensure_ascii=False),
            })
    return sorted(exclusions, key=lambda row: row["arm_observation_id"])


def build_pairs(tables, evidence_rows, metadata_rows=(), scope_rows=(), result_type_rows=None, *, source_dir=None, review_delivery=False):
    indexes, by_arm = prepare_inputs(tables, evidence_rows, metadata_rows, scope_rows, result_type_rows,
                                   source_dir=source_dir, review_delivery=review_delivery)
    return _build_pairs_prepared(tables, indexes, by_arm)


def _build_pairs_prepared(tables, indexes, by_arm):
    control_use = Counter((c.get("paper_id"), c.get("experiment_id"), c.get("control_arm_id"))
                          for c in tables["comparisons"] if c.get("comparator_eligible") == "yes")
    output, review = [], []
    for comp in sorted(tables["comparisons"], key=lambda r: r["comparison_id"]):
        ts_all, cs_all = by_arm.get(comp.get("treatment_arm_id"), []), by_arm.get(comp.get("control_arm_id"), [])
        issues = comparison_issues(comp, indexes, control_use)
        groups = []
        if any(aid in indexes["arm_scopes"] for aid in (comp.get("treatment_arm_id"), comp.get("control_arm_id"))):
            groups.append((ts_all, cs_all, "excluded_aggregate_scope",
                           "comparisons may reference real treatment arms only; aggregate scope pairing is disabled", {}))
        elif issues:
            groups.append((ts_all, cs_all, "invalid_comparison", "; ".join(issues), {}))
        else:
            t_by_key, c_by_key = defaultdict(list), defaultdict(list)
            for source, target in ((ts_all, t_by_key), (cs_all, c_by_key)):
                for item in source:
                    key = json.dumps({k: v for k, v in item["context"].items() if k != "definition_text"},
                                     ensure_ascii=False, sort_keys=True)
                    target[key].append(item)
            for key in sorted(set(t_by_key) | set(c_by_key)):
                ts, cs = t_by_key.get(key, []), c_by_key.get(key, [])
                blockers = sorted({reason for item in ts + cs for reason in item["reasons"]})
                definitions = sorted({item["context"]["definition_text"] for item in ts + cs})
                if len(definitions) != 1:
                    blockers.append("same definition_id has conflicting full semantic definitions")
                if any(item["result_type"] != "mean" for item in ts + cs):
                    status, reason = "excluded_non_mean_statistic", "; ".join(blockers)
                elif len(ts) > 1 or len(cs) > 1:
                    status, reason = "ambiguous_multiple_candidates", "all candidates retained; no source selected"
                    if blockers:
                        reason += "; " + "; ".join(blockers)
                elif blockers:
                    status, reason = "requires_evidence_review", "; ".join(blockers)
                elif len(ts) == 1 and len(cs) == 1:
                    status, reason = "matched", "unique pair with identical explicit context and reviewed definition"
                else:
                    status, reason = "unmatched_needs_review", "no unique counterpart with identical context"
                context = json.loads(key)
                context["definition_texts"] = definitions
                groups.append((ts, cs, status, reason, context))
            if not groups:
                groups.append(([], [], "unmatched_needs_review", "comparison has no arm observations", {}))
        for serial, (ts, cs, status, reason, context) in enumerate(groups, 1):
            obs_id = f"{comp['comparison_id']}-O{serial:04d}"
            out, audit = make_pair(comp, ts, cs, obs_id, status, reason, context, indexes)
            output.append(out)
            review.append(audit)
    return output, review


def write_csv(path, fields, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def run(input_dir, output_dir, *, review_delivery=False):
    source = Path(input_dir).resolve(strict=True)
    output = check_output_location(output_dir, inputs=(source,))
    if not source.is_dir():
        raise ValueError("input-dir must be a directory")
    if output.exists() or output.is_symlink():
        raise FileExistsError("output-dir must not exist; existing files/directories are never overwritten")
    if not output.parent.is_dir():
        raise ValueError("output-dir parent must already exist")
    if output == source or output in source.parents or source in output.parents:
        raise ValueError("output-dir must be separate from the input directory tree")
    tables = {name: read_csv(source / f"{name}.csv", fields) for name, fields in CORE_REQUIRED.items()}
    evidence = read_csv(source / "observation_evidence.csv", EVIDENCE_FIELDS)
    meta_path = source / "metadata_evidence.csv"
    metadata = read_csv(meta_path, ["table", "record_id", "field", "normalized_value", "definition",
                                  "source_pdf_page", "source_locator", "review_status", "reviewer"]) if meta_path.exists() else []
    scopes_path = source / "arm_scopes.csv"
    scopes = read_csv(scopes_path, SCOPE_FIELDS) if scopes_path.exists() else []
    result_types = read_csv(source / "observation_result_types.csv", RESULT_TYPE_FIELDS)
    indexes, by_arm = prepare_inputs(tables, evidence, metadata, scopes, result_types,
                                   source_dir=source, review_delivery=review_delivery)
    rows, review = _build_pairs_prepared(tables, indexes, by_arm)
    exclusions = _pairing_exclusions_prepared(tables, by_arm)
    summary = {"version": "2.8.0", "analysis_ready": False, "source_accuracy_verified": False,
               "effect_estimation_performed": False, "review_delivery": review_delivery,
               "input_dir": str(source), "output_dir": str(output), "input_counts": {k: len(v) for k, v in tables.items()},
               "observation_rows": len(rows), "pairing_status_counts": dict(Counter(r["pairing_status"] for r in rows)),
               "scope_count": len(scopes),
               "aggregate_observation_exclusions": sum(bool(r["scope_id"]) or r["statistic_level"] in SCOPE_STATISTIC_LEVELS for r in exclusions),
               "non_mean_observation_exclusions": sum(r["result_type"] != "mean" for r in exclusions),
               "scope_pairing_policy": "All scopes and non-mean statistics are excluded; comparisons must reference real treatment arms and explicitly classified means.",
               "verification_boundary": "Current figure bundles, file hashes and full source contracts are revalidated for figure candidates. This recomputes coordinates and checks declared identity; it does not reread pixels or certify scientific source interpretation.",
               "unreferenced_arm_observation_ids": sorted(set(r["arm_observation_id"] for r in tables["arm_observations"]) -
                    {rid for audit in review for field in ("treatment_candidate_ids", "control_candidate_ids") for rid in json.loads(audit[field])})}
    # Atomic directory reservation plus exclusive file creation also protects side reports.
    output.mkdir(exist_ok=False)
    write_csv(output / "observations.csv", OBSERVATIONS_HEADER, rows)
    write_csv(output / "pairing_review.csv", REVIEW_HEADER, review)
    write_csv(output / "pairing_exclusions.csv", EXCLUSION_HEADER, exclusions)
    if review_delivery:
        delivery = indexes["review_delivery"]
        summary.update(review_delivery_complete=delivery["review_delivery_complete"],
                       extraction_complete=all(r["extraction_complete"] for r in delivery["source_validation"]),
                       pending_paper_ids=sorted(delivery["source_pending"]),
                       analysis_pending_paper_ids=sorted(delivery["analysis_pending"]),
                       review_delivery_boundary="Delivery completeness preserves pending source evidence; it does not certify extraction completeness, scientific accuracy or analysis readiness.")
        for name, key in (("source_validation", "source_validation"), ("pending_review", "pending_review"), ("analysis_pending", "analysis_pending")):
            with (output / (name + ".json")).open("x", encoding="utf-8") as handle:
                json.dump({"format": "ca_review_delivery_1", "review_delivery_complete": True,
                           "extraction_complete": summary["extraction_complete"],
                           "source_accuracy_verified": False, "analysis_ready": False,
                           "papers": delivery[key]}, handle, ensure_ascii=False, indent=2, allow_nan=False)
                handle.write("\n")
    with (output / "build_summary.json").open("x", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--output-dir", required=True, help="new directory; must not exist")
    parser.add_argument("--review-delivery", action="store_true",
                        help="retain structurally valid pending sources for review; withhold the whole pending paper from numeric pairing")
    args = parser.parse_args(argv)
    try:
        summary = run(args.input_dir, args.output_dir, review_delivery=args.review_delivery)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(2, f"安全停止 / stopped safely: {exc}\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
