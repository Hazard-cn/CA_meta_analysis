"""v2.5 source-result checks on the compatible v2.3 accounting schema.

Five core headers and figure schema remain unchanged. Duplicate decisions require
known measurement identity and a source-supported exact or finite rounding rule.
Printed strings and declared unit factors are independently checked. Declarations
do not prove PDF correctness. No effect estimation or relative numeric tolerance.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import re
from repair_contracts import NONMEAN_TYPES, validate_nonmean, relation_unit_evidence
from numeric_contract import (PRINTED_SOURCE_KINDS, validate_printed_value,
                              validate_numeric_contract, validate_conversion_contract)

REVIEW_CONTRACT_VERSION = "2.3"
RESULT_HEADERS = {
    "source_result_ledger": "result_id,source_id,paper_id,source_locator,evidence_image,value_raw,value_reported,unit_reported,result_type,approximate,denominator,definition_id,measurement_basis,measurement_method,treatment_scope_id,time_basis,depth_basis,statistic_level,disposition,arm_observation_id,reference_result_id,relation_id,review_status,reviewer,notes".split(","),
    "source_result_relations": "relation_id,result_id,reference_result_id,relation_type,value_scale_factor,rounding_increment,rounding_mode,precision_evidence,identity_evidence,source_locator,evidence_image,review_status,reviewer,notes".split(","),
    "observation_result_types": "arm_observation_id,result_type,approximate,denominator,definition,source_locator,evidence_image,review_status,reviewer".split(","),
}
RESULT_TYPES = {"mean", "composition_ratio", "relative_contrast"}
DISPOSITIONS = {"core", "duplicate", "pending", "nonmean"}
IDENTITY_FIELDS = ("definition_id", "measurement_basis", "measurement_method", "treatment_scope_id", "time_basis", "depth_basis", "statistic_level", "denominator", "result_type")
# Explicit missing-identity spellings, not a natural-language inference engine.
# Underscores are separators here (e.g. endpoint_unspecified), and unqualified
# NR/NA variants are unknown; justified `not_applicable: ...` remains distinct.
UNKNOWN = re.compile(
    r"(?<![A-Za-z0-9])(?:unknown|unclear|unspecified|unresolved|pending|unreported|undetermined|"
    r"not(?:[\s_-]+(?:explicitly|clearly))?[\s_-]+(?:reported|specified|available|known|provided|stated|determined))(?![A-Za-z0-9])"
    r"|^\s*(?:n[./]?r\.?|n[./]?a\.?)\s*$"
    r"|未知|不明|未报告|未说明|未提供|未记载|未決|未决", re.I)
APPROXIMATE = re.compile(r"\b(?:about|approximately|approx|circa)\b|[~≈∼]|约", re.I)


def decimal_value(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def rounding_matches(reference, factor, reported, increment):
    """Exact Decimal nearest-half-up grid; negative and zero ties are explicit.

    Precision is the actual reporting increment in the *destination* unit. The
    allowed interval is finite (half an increment each side); no rtol is used.
    """
    values = [decimal_value(v) for v in (reference, factor, reported, increment)]
    if any(v is None for v in values):
        return False
    ref, factor, reported, step = values
    if factor <= 0 or step <= 0:
        return False
    # Input values with extravagant exponents are not useful evidence and must
    # not allocate unbounded Decimal precision in a validation path.
    if any(abs(v.adjusted()) > 1000 or len(v.as_tuple().digits) > 1000 for v in values):
        return False
    with localcontext() as ctx:
        ctx.prec = 5000
        result = (ref * factor / step).to_integral_value(rounding=ROUND_HALF_UP) * step
        return result == reported


def scaled_equal(value, factor, expected):
    """Compare the exact finite product without a default-context rounding loss."""
    values = [decimal_value(v) for v in (value, factor, expected)]
    if any(v is None or abs(v.adjusted()) > 1000 or len(v.as_tuple().digits) > 1000 for v in values):
        return False
    with localcontext() as ctx:
        ctx.prec = 5000
        return values[0] * values[1] == values[2]


def contract_required(review, task_metadata=()):
    records = (review, *task_metadata)
    return any(str(r.get("review_contract_version", "")) == REVIEW_CONTRACT_VERSION
               or (lambda match: bool(match and tuple(map(int, match.groups())) >= (2, 3)))(
                   re.match(r"^(\d+)\.(\d+)(?:\.|$)", str(r.get("release_version", "")))) for r in records)


def validate_result_contract(folder, data, sidecars, review, required, errors, blockers, warnings, check_file, secondary_uncertainty_sources=()):
    """Return accepted (source_id, AO) duplicate links, without modifying input.

    Optional old outputs remain readable. A new-run release/task marker requires
    the complete v2.3 contract even if the extractor removes its review marker.
    """
    if not required and not any(sidecars.get(n) for n in RESULT_HEADERS):
        warnings.append("Legacy input: v2.3 source-result coverage contract was not applied.")
        return set()
    if required:
        if review.get("review_contract_version") != REVIEW_CONTRACT_VERSION:
            errors.append("paper_review.review_contract_version: new v2.3 run requires 2.3")
        for name in RESULT_HEADERS:
            if not (folder / (name + ".csv")).is_file():
                blockers.append(f"{name}.csv: required by v2.3 source-result contract")
        for flag in ("source_result_ledger_complete", "source_result_inventory_complete"):
            if type(review.get(flag)) is not bool:
                errors.append(f"paper_review.{flag}: must be an explicit JSON boolean")
            if review.get(flag) is not True:
                blockers.append(f"paper_review.{flag}: source-result review incomplete")
    ledger = sidecars.get("source_result_ledger", [])
    relations = sidecars.get("source_result_relations", [])
    type_rows = sidecars.get("observation_result_types", [])
    obs = {r.get("arm_observation_id"): r for r in data["arm_observations"]}
    ev = {r.get("arm_observation_id"): r for r in sidecars["observation_evidence"]}
    inventory = {r.get("source_id"): r for r in sidecars["source_inventory"]}
    scopes = {r.get("scope_id"): r for r in sidecars["arm_scopes"]}
    result_counts = Counter(r.get("result_id", "") for r in ledger)
    results = {r.get("result_id", ""): r for r in ledger}
    type_counts = Counter(r.get("arm_observation_id", "") for r in type_rows)
    types = {r.get("arm_observation_id", ""): r for r in type_rows}
    valid_results, valid_types = set(), set()
    core_results, source_results = defaultdict(list), defaultdict(list)

    def reviewed(row, label):
        if row.get("review_status") not in {"pending", "reviewed", "unresolved"}:
            errors.append(f"{label}: invalid review_status")
        if row.get("review_status") != "reviewed" or not row.get("reviewer", "").strip():
            blockers.append(f"{label}: source/identity review pending")
        if not row.get("source_locator", "").strip():
            blockers.append(f"{label}: source_locator missing")
        check_file(row.get("evidence_image", ""), f"{label}.evidence_image")

    for row in type_rows:
        oid = row.get("arm_observation_id", "")
        label = f"result type {oid}"
        before = (len(errors), len(blockers))
        if not oid or oid not in obs or type_counts[oid] != 1:
            errors.append(f"{label}: orphan, blank or duplicate observation reference")
        if row.get("result_type") not in RESULT_TYPES:
            errors.append(f"{label}: invalid result_type")
        if row.get("approximate") not in {"yes", "no"}:
            errors.append(f"{label}: approximate must be yes/no")
        if not row.get("definition", "").strip() or (row.get("result_type") != "mean" and UNKNOWN.search(row.get("definition", ""))):
            blockers.append(f"{label}: full statistic definition missing")
        if row.get("result_type") != "mean" and (not row.get("denominator", "").strip() or UNKNOWN.search(row.get("denominator", ""))):
            blockers.append(f"{label}: ratio/contrast denominator must be explicitly defined")
        if row.get("result_type") == "relative_contrast":
            scope = scopes.get(obs.get(oid, {}).get("arm_id"), {})
            if scope.get("scope_type") != "reported_contrast" or scope.get("statistic_level") != "reported_contrast":
                errors.append(f"{label}: relative contrast requires reported_contrast scope, not an ordinary arm mean")
        if row.get("result_type") in {"composition_ratio", "relative_contrast"} and obs.get(oid, {}).get("sd_derived", "").strip():
            errors.append(f"{label}: non-mean statistics must not carry automatically derived arm SD")
        reviewed(row, label)
        if before == (len(errors), len(blockers)):
            valid_types.add(oid)
    for oid in obs:
        if type_counts[oid] != 1:
            blockers.append(f"{oid}: exactly one observation_result_types record required")

    for row in ledger:
        rid, sid = row.get("result_id", ""), row.get("source_id", "")
        oid, disposition = row.get("arm_observation_id", ""), row.get("disposition", "")
        label = f"result {rid}"
        before = (len(errors), len(blockers))
        if not rid or result_counts[rid] != 1:
            errors.append(f"{label}: blank or duplicate result_id")
        if row.get("paper_id") != folder.name:
            errors.append(f"{label}: paper mismatch")
        source = inventory.get(sid)
        if source is None:
            errors.append(f"{label}: unknown source_id")
        else:
            source_results[sid].append(row)
            if source.get("in_scope") != "yes":
                blockers.append(f"{label}: current-study numeric outcome cannot disappear into out-of-scope inventory without a scope decision")
            if row.get("evidence_image") != source.get("evidence_image"):
                errors.append(f"{label}: evidence_image differs from inventory")
            if source.get("coverage_status") in {"qualitative_only", "no_extractable_mean"}:
                blockers.append(f"{label}: recorded numeric result contradicts no-numeric/no-mean coverage disposition")
        if disposition not in DISPOSITIONS:
            errors.append(f"{label}: disposition must be core, duplicate or pending")
        if row.get("result_type") not in (RESULT_TYPES | NONMEAN_TYPES) or row.get("approximate") not in {"yes", "no"}:
            errors.append(f"{label}: invalid result_type/approximate")
        if not row.get("value_raw", "").strip() or not row.get("unit_reported", "").strip():
            blockers.append(f"{label}: raw value and original unit required")
        value = decimal_value(row.get("value_reported", ""))
        if value is None and row.get("value_reported", "").strip():
            errors.append(f"{label}: value_reported must be finite")
        elif value is None and disposition != "pending" and row.get("result_type") != "range":
            blockers.append(f"{label}: unresolved numeric value cannot complete a result disposition")
        if APPROXIMATE.search(row.get("value_raw", "")) and row.get("approximate") != "yes":
            errors.append(f"{label}: approximate source qualifier was lost")
        numeric_issues = validate_printed_value(
            row.get("value_raw"), row.get("value_reported"), row.get("unit_reported"),
            raw_is_printed=source is not None and source.get("source_kind") in PRINTED_SOURCE_KINDS and row.get("result_type") not in NONMEAN_TYPES,
            approximate=row.get("approximate"), label=label + ".value_raw")
        errors.extend(numeric_issues["errors"])
        blockers.extend(numeric_issues["blockers"])
        for field in IDENTITY_FIELDS:
            if not row.get(field, "").strip():
                blockers.append(f"{label}: {field} identity missing; use explicit not_applicable only with source justification")
            elif UNKNOWN.search(row[field]):
                blockers.append(f"{label}: {field} identity is explicitly unknown; retain the source limitation, do not fill it by inference")
        if row.get("result_type") == "relative_contrast" and UNKNOWN.search(row.get("time_basis", "")):
            blockers.append(f"{label}: relative contrast needs an explicit known comparison time/baseline; never invent a second arm")
        reviewed(row, label)
        if row.get("result_type") in NONMEAN_TYPES and disposition not in {"nonmean", "pending"}:
            errors.append(f"{label}: nonmean statistic cannot populate or duplicate an arm mean")
        if disposition == "nonmean":
            validate_nonmean(folder, row, errors, blockers, check_file)
        elif disposition == "pending":
            blockers.append(f"{label}: numeric result remains pending; preserve the result rather than dropping it")
        elif oid not in obs:
            errors.append(f"{label}: unknown arm_observation_id")
        else:
            core, evidence, stat = obs[oid], ev.get(oid, {}), types.get(oid, {})
            if row.get("definition_id") != evidence.get("definition_id") or row.get("treatment_scope_id") != core.get("arm_id") or row.get("statistic_level") != evidence.get("statistic_level"):
                errors.append(f"{label}: definition, treatment scope or statistic level disagrees with core evidence")
            for field in ("result_type", "denominator") + (("approximate",) if disposition == "core" else ()):
                if row.get(field) != stat.get(field):
                    errors.append(f"{label}: {field} disagrees with observation_result_types")
            if source and oid not in source.get("arm_observation_ids", "").split(";"):
                errors.append(f"{label}: inventory must explicitly link the result's AO")
            if disposition == "core":
                core_results[oid].append(rid)
                conversion_evidence = [item for item in sidecars.get("metadata_evidence", [])
                    if item.get("table") == "arm_observations" and item.get("record_id") == oid
                    and item.get("field") == "unit_conversion_factor"]
                significance_evidence = [item for item in sidecars.get("metadata_evidence", [])
                                         if item.get("table") == "arm_observations"
                                         and item.get("record_id") == oid
                                         and item.get("field") == "significance_letter"]
                numeric_issues = validate_numeric_contract(core, evidence, ledger=row, conversion_evidence=conversion_evidence,
                                                          significance_evidence=significance_evidence)
                errors.extend(f"{label}: {issue}" for issue in numeric_issues["errors"])
                blockers.extend(f"{label}: {issue}" for issue in numeric_issues["blockers"])
                ledger_method = row.get("measurement_method", "").strip()
                core_method = core.get("measurement_method", "").strip()
                method_matches = ledger_method == core_method or (
                    (not ledger_method or UNKNOWN.search(ledger_method))
                    and (not core_method or UNKNOWN.search(core_method)))
                if row.get("measurement_basis") != evidence.get("measurement_basis") or not method_matches:
                    errors.append(f"{label}: primary measurement basis/method must match the core evidence")
                if row.get("reference_result_id") or row.get("relation_id"):
                    errors.append(f"{label}: core result must not masquerade as a duplicate")
                if row.get("unit_reported") != core.get("unit_reported"):
                    errors.append(f"{label}: core original unit differs from ledger")
                factor = Decimal(1) if evidence.get("value_scale") == "reported" else decimal_value(core.get("unit_conversion_factor"))
                mean = decimal_value(core.get("mean_value"))
                if value is not None and (factor is None or mean is None or not scaled_equal(value, factor, mean)):
                    errors.append(f"{label}: core value disagrees with ledger at its explicitly declared scale")
                if source and (source.get("source_pdf_page") != core.get("source_pdf_page") or source.get("table_figure_id") != core.get("table_figure_id") or source.get("source_kind") != evidence.get("source_kind")):
                    errors.append(f"{label}: core result must identify the observation's primary source")
        if before == (len(errors), len(blockers)) and oid in valid_types:
            valid_results.add(rid)
    for oid, core in obs.items():
        if core.get("mean_value", "").strip() and len(core_results[oid]) != 1:
            blockers.append(f"{oid}: numerical core requires exactly one primary ledger result, not zero or duplicate rows")
    for sid, source in inventory.items():
        if source.get("in_scope") == "yes" and source.get("coverage_status") not in {"qualitative_only", "no_extractable_mean"} and not source_results[sid] and sid not in secondary_uncertainty_sources:
            blockers.append(f"{sid}: in-scope numeric source lacks individual result ledger entries")
    # Detect a second core for the same fully identified measurement. Distinct
    # measurement bases/methods remain distinct even if unit-converted values fit.
    identity_groups = defaultdict(list)
    for row in ledger:
        if row.get("disposition") == "core" and all(row.get(f) and not UNKNOWN.search(row[f]) for f in IDENTITY_FIELDS):
            identity_groups[tuple(row[f].strip() for f in IDENTITY_FIELDS)].append(row)
    for rows in identity_groups.values():
        if len(rows) > 1:
            blockers.append("Same complete measurement identity has multiple core results; reconcile explicit duplicates or refine distinct measurement definitions: " + ",".join(r["result_id"] for r in rows))

    relation_counts = Counter(r.get("relation_id", "") for r in relations)
    result_relation_counts = Counter(r.get("result_id", "") for r in relations)
    accepted, accepted_results = set(), set()
    for relation in relations:
        qid = relation.get("relation_id", "")
        rid, refid = relation.get("result_id", ""), relation.get("reference_result_id", "")
        label = f"result relation {qid}"
        before = (len(errors), len(blockers))
        row, ref = results.get(rid), results.get(refid)
        if not qid or relation_counts[qid] != 1 or result_relation_counts[rid] != 1:
            errors.append(f"{label}: blank/duplicate relation or ambiguous result relation")
        if not row or not ref or rid == refid:
            errors.append(f"{label}: invalid self/orphan relation endpoints")
            continue
        if row.get("disposition") != "duplicate" or ref.get("disposition") != "core":
            errors.append(f"{label}: duplicate must point directly to a primary core result; chains/cycles forbidden")
        if row.get("relation_id") != qid or row.get("reference_result_id") != refid or row.get("arm_observation_id") != ref.get("arm_observation_id"):
            errors.append(f"{label}: ledger relation/back-reference or AO differs")
        for field in IDENTITY_FIELDS:
            a, b = row.get(field, "").strip(), ref.get(field, "").strip()
            if not a or not b or UNKNOWN.search(a) or UNKNOWN.search(b):
                blockers.append(f"{label}: unknown {field} cannot serve as a duplicate wildcard")
            elif a != b:
                blockers.append(f"{label}: different {field}; unit compatibility cannot establish duplicate measurement identity")
        for field in ("identity_evidence", "precision_evidence"):
            if not relation.get(field, "").strip() or UNKNOWN.search(relation.get(field, "")):
                blockers.append(f"{label}: explicit reviewed {field} required")
        if relation.get("evidence_image") != row.get("evidence_image"):
            errors.append(f"{label}: relationship image must anchor the duplicate source")
        reviewed(relation, label)
        factor = decimal_value(relation.get("value_scale_factor"))
        a, b = decimal_value(row.get("value_reported")), decimal_value(ref.get("value_reported"))
        if factor is None or factor <= 0:
            errors.append(f"{label}: value_scale_factor must be a finite positive original-unit conversion")
        elif a is not None and b is not None:
            conversion_issues = validate_conversion_contract(
                ref.get("unit_reported"), row.get("unit_reported"), relation.get("value_scale_factor"),
                relation_unit_evidence(folder, relation, ref, row, errors, check_file), qid,
                evidence_table="source_result_relations", evidence_field="value_scale_factor")
            errors.extend(f"{label}: {issue}" for issue in conversion_issues["errors"])
            blockers.extend(f"{label}: {issue}" for issue in conversion_issues["blockers"])
            if row.get("unit_reported") == ref.get("unit_reported") and factor != 1:
                errors.append(f"{label}: identical original units require factor=1")
            kind = relation.get("relation_type")
            if kind == "exact_duplicate":
                if relation.get("rounding_increment") or relation.get("rounding_mode"):
                    errors.append(f"{label}: exact duplicate cannot silently apply a rounding rule")
                if not scaled_equal(b, factor, a):
                    blockers.append(f"{label}: exact values differ; do not use relative tolerance")
            elif kind == "rounded_duplicate":
                if relation.get("rounding_mode") != "nearest_half_up" or not rounding_matches(b, factor, a, relation.get("rounding_increment")):
                    blockers.append(f"{label}: value is outside the explicitly declared finite rounding interval")
            else:
                errors.append(f"{label}: invalid relation_type")
        if before == (len(errors), len(blockers)) and rid in valid_results and refid in valid_results:
            accepted.add((row["source_id"], row["arm_observation_id"]))
            accepted_results.add(rid)
    for row in ledger:
        if row.get("disposition") == "duplicate" and row.get("result_id") not in accepted_results:
            blockers.append(f"result {row.get('result_id')}: duplicate disposition lacks an accepted identity/value relation")
    warnings.append("v2.3 ledger completeness and identity/precision evidence are review declarations. These checks do not read PDF pixels or prove all results were discovered.")
    return accepted
