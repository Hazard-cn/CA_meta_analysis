#!/usr/bin/env python3
"""Read-only structural and delivery-gate validation for one v2.2 extraction.

Exit codes: 0 = declared delivery checks complete, 2 = structural error,
3 = incomplete evidence/review. None establishes source accuracy or readiness
for meta-analysis. Reports use exclusive creation and never overwrite a file.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from path_safety import check_output_location, new_file
from source_result_contract import REVIEW_CONTRACT_VERSION, contract_required, validate_result_contract
from visual_extraction_contract import VISUAL_CONTRACT_VERSION, visual_contract_required, validate_visual_contract
from numeric_contract import validate_numeric_contract
from dependency_contract import validate_dependency_contract, dependency_review_blockers
from change_log_contract import validate_change_log
from runoff_contract import validate_runoff
from repair_contracts import validate_baselines
from automation_contract import screening_classification

from evidence_contract import (
    COVERAGE_STATUSES, DESIGN_SETTINGS, METADATA_EXTRA_FIELDS, METADATA_FIELDS, OBS_ENUMS, SCOPE_TYPES,
    OPTIONAL_SIDECARS, PRIMARY_KEYS, RELEASE_VERSION, REVIEW_STATUSES, SCHEMA_VERSION, SIDECAR_HEADERS, SOURCE_KINDS,
    TABLES, INTEGRITY_CONTRACT_VERSION, integrity_contract_required,
)

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """Reject duplicate/empty headers and ragged rows before DictReader can hide them."""
    errors: list[str] = []
    rows: list[dict[str, str]] = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            header = next(reader, [])
            if not header or any(not field.strip() for field in header):
                errors.append(f"{path.name}: empty header or header cell")
            if len(header) != len(set(header)):
                errors.append(f"{path.name}: duplicate header")
            if any(field != field.strip() for field in header):
                errors.append(f"{path.name}: whitespace in header")
            for line, values in enumerate(reader, 2):
                if not values or not any(value.strip() for value in values):
                    errors.append(f"{path.name}:{line}: empty data row")
                    continue
                if len(values) != len(header):
                    errors.append(f"{path.name}:{line}: {len(values)} cells; expected {len(header)}")
                    continue
                rows.append(dict(zip(header, values)))
    except (OSError, UnicodeError, csv.Error) as exc:
        return [], rows, errors + [f"{path.name}: cannot read CSV: {exc}"]
    return header, rows, errors


def number(value: str) -> float | None:
    if not value.strip():
        return None
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) else None


def split_ids(value: str) -> list[str]:
    return [part.strip() for part in value.split(";") if part.strip()]


def pdf_pages(value: str) -> list[int] | None:
    """Parse one-based PDF page numbers, semicolon/comma lists or small ranges."""
    pages: list[int] = []
    for part in re.split(r"[;,]", value.strip()):
        part = part.strip()
        if re.fullmatch(r"[0-9]+", part):
            pages.append(int(part))
        elif re.fullmatch(r"[0-9]+\s*-\s*[0-9]+", part):
            start, end = map(int, part.split("-"))
            if end < start or end - start > 1000:
                return None
            pages.extend(range(start, end + 1))
        else:
            return None
    return pages or None


def ensure_safe_output(path: Path) -> Path:
    return check_output_location(path)


def write_json_exclusive(path: Path, value: dict) -> None:
    path = ensure_safe_output(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def load_json(path: Path) -> tuple[dict, list[str]]:
    def object_hook(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            result = json.load(handle, object_pairs_hook=object_hook,
                               parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        if not isinstance(result, dict):
            raise ValueError("JSON root must be an object")
        return result, []
    except (OSError, ValueError, UnicodeError) as exc:
        return {}, [f"{path.name}: {exc}"]


def json_string_array(value: str) -> list[str] | None:
    try:
        result = json.loads(value)
    except (ValueError, TypeError):
        return None
    if not isinstance(result, list) or any(not isinstance(item, str) or not item.strip() or item != item.strip() for item in result):
        return None
    return result


def validate_digitization_bundle(bundle_dir: Path) -> list[str]:
    """Run the independent coordinate/hash recalculation, never trust status text alone."""
    try:
        from digitize_from_points import validate_bundle
        return validate_bundle(bundle_dir)
    except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
        return [f"Cannot validate coordinate bundle: {exc}"]


def validate_relations(data: dict[str, list[dict[str, str]]], scopes: list[dict[str, str]] | None = None) -> list[str]:
    """Public batch-safe checks, including experiment-paper links for comparisons."""
    errors: list[str] = []
    for table, key in PRIMARY_KEYS.items():
        ids = [row.get(key, "").strip() for row in data[table]]
        if any(row.get(key, "") != row.get(key, "").strip() for row in data[table]):
            errors.append(f"{table}.{key}: whitespace around primary key")
        if "" in ids:
            errors.append(f"{table}.{key}: blank primary key")
        duplicates = sorted(value for value, count in Counter(ids).items() if value and count > 1)
        if duplicates:
            errors.append(f"{table}.{key}: duplicate primary keys {duplicates}")
    indexed = {table: {row.get(key, ""): row for row in data[table]}
               for table, key in PRIMARY_KEYS.items()}
    scopes = scopes or []
    scope_ids = Counter(row.get("scope_id", "") for row in scopes)
    for sid, count in scope_ids.items():
        if not sid or sid != sid.strip() or count > 1:
            errors.append(f"arm_scopes: blank/whitespace/duplicate scope_id {sid!r}")
        if sid in indexed["treatment_arms"]:
            errors.append(f"arm_scopes: scope_id collides with actual arm_id {sid!r}")
    for scope in scopes:
        sid = scope.get("scope_id", "?")
        experiment = indexed["experiments"].get(scope.get("experiment_id", ""))
        if not experiment or experiment.get("paper_id") != scope.get("paper_id"):
            errors.append(f"{sid}: scope experiment/paper foreign key mismatch")
        if scope.get("scope_type") not in SCOPE_TYPES or scope.get("statistic_level") != scope.get("scope_type"):
            errors.append(f"{sid}: invalid scope_type or statistic_level mismatch")
        members = json_string_array(scope.get("member_arm_ids", ""))
        factors = json_string_array(scope.get("averaged_over_factors", ""))
        minimum = 1 if scope.get("scope_type") in {"pooled_across_years", "reported_contrast"} else 2
        if members is None or len(members) < minimum or len(members) != len(set(members)):
            errors.append(f"{sid}: member_arm_ids must be a unique JSON string array with at least {minimum} actual arms")
        else:
            for member in members:
                arm = indexed["treatment_arms"].get(member)
                if not arm or arm.get("paper_id") != scope.get("paper_id") or arm.get("experiment_id") != scope.get("experiment_id"):
                    errors.append(f"{sid}: scope member {member!r} must be an actual arm in the same paper/experiment")
        if factors is None or (not factors and scope.get("scope_type") != "reported_contrast") or len(factors) != len(set(factors)):
            errors.append(f"{sid}: averaged_over_factors must be a nonempty unique JSON string array")
    # Only observations may reference scopes; comparisons retain actual-arm FKs.
    indexed["observation_arms"] = {**indexed["treatment_arms"], **{row.get("scope_id", ""): row for row in scopes}}
    checks = {
        "experiments": {"paper_id": "papers"},
        "treatment_arms": {"paper_id": "papers", "experiment_id": "experiments"},
        "comparisons": {"paper_id": "papers", "experiment_id": "experiments", "treatment_arm_id": "treatment_arms", "control_arm_id": "treatment_arms"},
        "arm_observations": {"paper_id": "papers", "experiment_id": "experiments", "arm_id": "observation_arms"},
    }
    for table, relations in checks.items():
        for row in data[table]:
            rid = row.get(PRIMARY_KEYS[table], "?")
            for field, parent_table in relations.items():
                parent = indexed[parent_table].get(row.get(field, ""))
                if parent is None:
                    errors.append(f"{rid}: invalid foreign key {field}={row.get(field)!r}")
                elif parent_table != "papers":
                    if parent.get("paper_id") != row.get("paper_id"):
                        errors.append(f"{rid}: {field} belongs to a different paper")
                    if parent_table in {"treatment_arms", "observation_arms"} and parent.get("experiment_id") != row.get("experiment_id"):
                        errors.append(f"{rid}: {field} belongs to a different experiment")
    for row in data["comparisons"]:
        rid = row.get("comparison_id", "?")
        if row.get("treatment_arm_id") == row.get("control_arm_id"):
            errors.append(f"{rid}: treatment and control cannot be identical")
        control = indexed["treatment_arms"].get(row.get("control_arm_id", ""), {})
        if control.get("arm_role_default") == "background_reference":
            errors.append(f"{rid}: background_reference cannot be the control")
    return errors


def validate_values(data: dict, schema_dir: Path, errors: list[str], blockers: list[str], warnings: list[str], evidences: list[dict] | None = None, retained_unmapped_ids=()) -> None:
    _, variables, schema_errors = read_csv(schema_dir / "variable_codebook.csv")
    errors.extend(schema_errors)
    specs = {(row.get("table"), row.get("variable")): row for row in variables}
    _, ontology_rows, ontology_errors = read_csv(schema_dir / "outcome_ontology.csv")
    errors.extend(ontology_errors)
    ontology = {row.get("outcome_id", ""): row for row in ontology_rows}
    evidence_map = {row.get("arm_observation_id", ""): row for row in evidences or []}
    retained_unmapped_ids = set(retained_unmapped_ids)
    for table in TABLES:
        for row in data[table]:
            rid = row.get(PRIMARY_KEYS[table], "?")
            for field, value in row.items():
                value = value.strip()
                spec = specs.get((table, field), {})
                if not spec:
                    errors.append(f"schema has no field definition: {table}.{field}")
                    continue
                if not value:
                    # An explicitly missing mean is a valid draft representation.
                    missing_with_evidence = table == "arm_observations" and field in {"measurement_year", "years_since_adoption"}
                    missing_with_evidence |= table == "experiments" and field == "start_year"
                    candidate = table == "arm_observations" and all(not row.get(key, "").strip() for key in ("outcome_id", "outcome_domain", "outcome_name_standard"))
                    missing_with_evidence |= candidate and field == "outcome_domain"
                    # A source-bound review can preserve a clearly identified
                    # reported concept without inventing an ontology mapping.
                    # These are analysis-classification blanks, not source
                    # numeric blanks. All other mandatory fields stay strict.
                    missing_with_evidence |= (table == "arm_observations" and rid in retained_unmapped_ids
                                              and field in {"outcome_id", "outcome_domain", "outcome_name_standard", "outcome_metric"})
                    pending = evidence_map.get(rid, {}).get("source_kind") == "figure_pending" and not row.get("mean_value", "").strip()
                    missing_with_evidence |= table == "arm_observations" and pending and field in {"extraction_method", "data_quality_code"}
                    if spec.get("required") == "yes" and not missing_with_evidence and not (field == "mean_value" and row.get("missing_reason", "").strip()):
                        errors.append(f"{rid}.{field}: required field is blank")
                    continue
                dtype = spec.get("data_type")
                allowed = spec.get("allowed_values_or_range", "")
                if dtype in {"number", "integer"}:
                    if field == "uncertainty_value" and row.get("uncertainty_type") == "CI95_lower_upper":
                        bounds = [number(part) for part in value.split(";")]
                        if len(bounds) != 2 or any(bound is None for bound in bounds) or bounds[0] > bounds[1]:
                            errors.append(f"{rid}.{field}: CI must be finite lower;upper with lower <= upper")
                        continue
                    val = number(value)
                    if val is None:
                        errors.append(f"{rid}.{field}: not a finite number: {value!r}")
                        continue
                    if dtype == "integer" and not val.is_integer():
                        errors.append(f"{rid}.{field}: must be an integer")
                    if allowed == ">=0" and val < 0 or allowed == ">0" and val <= 0:
                        errors.append(f"{rid}.{field}: violates {allowed}")
                    if "|" in allowed and str(value) not in allowed.split("|"):
                        errors.append(f"{rid}.{field}: must be one of {allowed}")
                elif dtype == "categorical" and "|" in allowed and value not in allowed.split("|"):
                    errors.append(f"{rid}.{field}: invalid enum {value!r}; expected {allowed}")
                elif dtype == "date":
                    try:
                        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                            raise ValueError()
                        date.fromisoformat(value)
                    except ValueError:
                        errors.append(f"{rid}.{field}: full ISO date required; partial dates belong in metadata")
                if field.endswith("_pct") and number(value) is not None and not 0 <= number(value) <= 100:
                    errors.append(f"{rid}.{field}: percentage outside 0..100")
            for top, bottom in (("soil_depth_top_cm", "soil_depth_bottom_cm"), ("baseline_soc_depth_top_cm", "baseline_soc_depth_bottom_cm")):
                a, b = number(row.get(top, "")), number(row.get(bottom, ""))
                if bool(row.get(top, "")) != bool(row.get(bottom, "")):
                    blockers.append(f"{rid}: incomplete depth bounds {top}/{bottom}")
                if a is not None and a < 0 or b is not None and b < 0 or a is not None and b is not None and b <= a:
                    errors.append(f"{rid}: invalid soil depth interval")
            for start, end in (("start_year", "end_year"), ("measurement_start_date", "measurement_end_date")):
                a, b = row.get(start, ""), row.get(end, "")
                if a and b and a > b:
                    errors.append(f"{rid}: {end} precedes {start}")
            for field in ("number_blocks", "replicate_units", "plot_area_m2", "unit_conversion_factor"):
                val = number(row.get(field, ""))
                if val is not None and val <= 0:
                    errors.append(f"{rid}.{field}: must be positive")
    for row in data["papers"]:
        val = number(row.get("publication_year", ""))
        if val is not None and not 1900 <= val <= date.today().year:
            errors.append(f"{row.get('paper_id')}: publication_year outside 1900..current year")
        if not re.fullmatch(r"[A-Z][0-9]{4,6}", row.get("paper_id", "")):
            errors.append("papers.paper_id: invalid identifier format")
        if row.get("extraction_completeness") != "complete":
            blockers.append(f"{row.get('paper_id')}: core extraction_completeness is not complete")
        if row.get("human_verification_status") == "verified_issues_found_unresolved":
            blockers.append(f"{row.get('paper_id')}: unresolved human review issues")
    for row in data["experiments"]:
        rid = row.get("experiment_id", "?")
        for field, low, high in (("latitude", -90, 90), ("longitude", -180, 180), ("baseline_ph", 0, 14), ("cropping_intensity_per_year", 0, 4)):
            val = number(row.get(field, ""))
            if val is not None and not low <= val <= high:
                errors.append(f"{rid}.{field}: outside {low}..{high}")
        if bool(row.get("latitude")) != bool(row.get("longitude")):
            blockers.append(f"{rid}: latitude and longitude must be documented together")
        if row.get("latitude") and not row.get("coordinate_precision"):
            blockers.append(f"{rid}: coordinates need coordinate_precision")
        if row.get("baseline_soc_value") and not row.get("baseline_soc_unit"):
            blockers.append(f"{rid}: baseline SOC unit missing")
        if not row.get("experiment_family_id"):
            blockers.append(f"{rid}: study/experiment family must be recorded before completion")
    control_use = Counter(row.get("control_arm_id", "") for row in data["comparisons"])
    for comparison in data["comparisons"]:
        if control_use[comparison.get("control_arm_id", "")] > 1 and (not comparison.get("shared_control_id") or not comparison.get("multiarm_set_id")):
            blockers.append(f"{comparison.get('comparison_id')}: shared control requires dependency identifiers")
    errors.extend(validate_dependency_contract(data["comparisons"]))
    blockers.extend(dependency_review_blockers(data["comparisons"]))
    for row in data["arm_observations"]:
        rid = row.get("arm_observation_id", "?")
        mean = row.get("mean_value", "").strip()
        reason = row.get("missing_reason", "").strip()
        # v1.7 missing_reason describes a blank field, not necessarily mean_value.
        # The sidecar's missing_reason_standard is explicitly mean-specific.
        if not mean and not reason:
            errors.append(f"{rid}: mean and missing_reason are both blank")
        outcome_id = row.get("outcome_id", "")
        errors.extend(validate_runoff(row))
        if not outcome_id and rid not in retained_unmapped_ids:
            blockers.append(f"{rid}: outcome candidate requires ontology review; reported definition remains preserved")
        if outcome_id:
            defined_outcome = ontology.get(outcome_id)
            if defined_outcome is None:
                blockers.append(f"{rid}: outcome_id {outcome_id!r} requires an explicitly reviewed ontology extension")
            else:
                for field in ("outcome_domain", "outcome_name_standard"):
                    if row.get(field) != defined_outcome.get(field):
                        errors.append(f"{rid}: {field} conflicts with outcome_id {outcome_id!r} in the copied ontology")
                if row.get("outcome_metric") != defined_outcome.get("outcome_metric"):
                    blockers.append(f"{rid}: outcome metric differs from ontology and requires a reviewed mapping decision")
        n = number(row.get("n", ""))
        if n is not None and (n <= 0 or not n.is_integer()):
            errors.append(f"{rid}.n: independent count must be a positive integer")
        u = number(row.get("uncertainty_value", ""))
        ut = row.get("uncertainty_type", "")
        if u is not None and ut != "test_statistic" and u < 0:
            errors.append(f"{rid}: uncertainty cannot be negative")
        if u is not None and ut == "p_value" and not 0 <= u <= 1:
            errors.append(f"{rid}: p value outside 0..1")
        sd = number(row.get("sd_derived", ""))
        if sd is not None and sd < 0:
            errors.append(f"{rid}: SD cannot be negative")
        if row.get("uncertainty_value") and ut in {"", "none"}:
            errors.append(f"{rid}: nonempty uncertainty needs its true statistic type")
        if ut not in {"", "none"} and not row.get("uncertainty_value"):
            blockers.append(f"{rid}: uncertainty type given without value")
        if ut in {"LSD", "p_value", "test_statistic"} and row.get("sd_derived"):
            blockers.append(f"{rid}: LSD/p/test statistic cannot be passed off as a usable SD")
        if row.get("sd_source") in {"imputed", "converted_from_LSD"}:
            blockers.append(f"{rid}: SD method requires a separate approved analysis decision")
        if row.get("extraction_method") == "imputed" or row.get("data_quality_code") == "Q6":
            blockers.append(f"{rid}: imputation is outside source extraction")
        if row.get("parse_status") == "parse_failed_needs_review" or row.get("human_verification_status") == "verified_issues_found_unresolved":
            blockers.append(f"{rid}: parsing or source review is unresolved")
        if mean and not row.get("value_raw", "").strip():
            blockers.append(f"{rid}: numeric mean needs value_raw")
        if row.get("data_location_type") == "table" and (not row.get("row_context", "").strip() or not row.get("column_context", "").strip()):
            blockers.append(f"{rid}: table reading needs row_context and column_context")
        if row.get("unit_reported") != row.get("unit_standard") and not row.get("unit_conversion_factor"):
            blockers.append(f"{rid}: different units need explicit conversion factor")
        if not row.get("source_pdf_page") or not (row.get("table_figure_id") or row.get("source_row_or_text")):
            blockers.append(f"{rid}: source page and table/figure/text locator required")


def validate_paper(folder: Path, schema_dir: Path | None = None) -> dict:
    folder = folder.expanduser().resolve()
    schema_dir = schema_dir or PACKAGE_DIR / "codebook"
    errors: list[str] = []
    blockers: list[str] = []
    warnings: list[str] = []
    analysis_holds: list[str] = []
    # Validate the independent source-definition sidecar before granting any
    # narrow exception for an unmapped reported concept. A malformed contract
    # cannot supply trusted observation IDs to the core validator.
    from abstract_scope import validate_abstract_output
    abstract_validation = validate_abstract_output(folder)
    errors.extend(abstract_validation["errors"])
    blockers.extend(abstract_validation["blockers"])
    definition_review = abstract_validation.get("source_definition_review", {})
    retained_unmapped_ids = set()
    if not abstract_validation["errors"] and not definition_review.get("errors"):
        retained_unmapped_ids = set(definition_review.get("retained_unmapped_observation_ids", []))
        analysis_holds.extend(definition_review.get("analysis_holds", []))
        analysis_holds.extend(f"{oid}: source definition retained as reported; ontology mapping pending before numeric pairing"
                              for oid in sorted(retained_unmapped_ids))
    initial_review, _ = load_json(folder / "paper_review.json") if (folder / "paper_review.json").exists() else ({}, [])
    run_markers = []
    for marker_name in ("task_paths.json", "actual_task_paths.json"):
        marker_path = folder / marker_name
        if marker_path.is_file():
            marker, marker_issues = load_json(marker_path)
            errors.extend(marker_issues)
            run_markers.append(marker)
    result_contract_applied = contract_required(initial_review, run_markers)
    visual_contract_applied = visual_contract_required(initial_review, run_markers)
    integrity_contract_applied = integrity_contract_required(initial_review, run_markers)
    from source_context_contract import semantic_contract_required, validate_source_context, validate_semantic_conflicts
    from formula_contract import validate_formula_contract
    from management_contract import validate_management_contract
    semantic_contract_applied = semantic_contract_required(initial_review, run_markers)
    include_observational = initial_review.get("include_observational") is True
    data: dict[str, list[dict[str, str]]] = {}
    core_headers = {}
    for table in TABLES:
        expected, _, issues = read_csv(schema_dir / f"{table}.csv")
        errors.extend(issues)
        core_headers[table] = expected
        header, rows, issues = read_csv(folder / f"{table}.csv")
        errors.extend(issues)
        if header != expected:
            errors.append(f"{table}.csv: header differs from unchanged v1.7 schema")
        data[table] = rows
        if not rows:
            blockers.append(f"{table}.csv: no data rows; no eligible complete extraction can be established")
        for row in rows:
            if row.get("paper_id") != folder.name:
                errors.append(f"{table}: paper_id={row.get('paper_id')!r} differs from directory {folder.name!r}")
    if len(data["papers"]) != 1:
        errors.append("single-paper folder must contain exactly one papers row")

    def check_file(value: str, context: str, base: Path = folder) -> bool:
        if not value.strip():
            blockers.append(f"{context}: evidence file path missing")
            return False
        candidate = Path(value)
        if candidate.is_absolute() or re.match(r"^[A-Za-z]:", value) or value.startswith(("\\", "/")):
            errors.append(f"{context}: evidence path must be relative to paper folder")
            return False
        resolved = (base / candidate).resolve()
        if not resolved.is_relative_to(folder):
            errors.append(f"{context}: evidence path escapes paper folder")
            return False
        if not resolved.is_file() or resolved.stat().st_size == 0:
            blockers.append(f"{context}: evidence file missing or empty: {value}")
            return False
        return True

    sidecars: dict[str, list[dict[str, str]]] = {}
    for table, expected in SIDECAR_HEADERS.items():
        path = folder / f"{table}.csv"
        if not path.exists():
            sidecars[table] = []
            if table not in OPTIONAL_SIDECARS:
                blockers.append(f"{table}.csv: required sidecar missing")
            continue
        header, rows, issues = read_csv(path)
        errors.extend(issues)
        if header != expected:
            errors.append(f"{table}.csv: sidecar header differs from v{SCHEMA_VERSION} contract")
        sidecars[table] = rows
    if integrity_contract_applied:
        if initial_review.get("integrity_contract_version") != INTEGRITY_CONTRACT_VERSION:
            errors.append("paper_review.integrity_contract_version: this run requires 2.5")
        if not (folder / "change_log.csv").is_file():
            blockers.append("change_log.csv: required by v2.5 integrity contract")
    change_manifest = None
    if (folder / "change_log_manifest.json").exists():
        change_manifest, issues = load_json(folder / "change_log_manifest.json")
        errors.extend(issues)
    change_result = validate_change_log(folder, data, sidecars["change_log"], change_manifest,
                                       core_headers, required=integrity_contract_applied)
    errors.extend(change_result["errors"])
    blockers.extend(change_result["blockers"])
    warnings.extend(change_result["warnings"])
    visual = validate_visual_contract(folder, data, sidecars, initial_review,
                                     visual_contract_applied, errors, blockers, warnings, check_file)
    generic_observations = visual["generic_observation_ids"]
    validate_baselines(folder, data, initial_review, errors, blockers, check_file)
    scopes = sidecars["arm_scopes"]
    errors.extend(validate_relations(data, scopes))
    validate_values(data, schema_dir, errors, blockers, warnings, sidecars["observation_evidence"], retained_unmapped_ids)
    scope_map = {row.get("scope_id", ""): row for row in scopes}
    semantic_data = dict(data, arm_scopes=scopes)
    source_context = validate_source_context(folder, semantic_data, required=semantic_contract_applied)
    formulas = validate_formula_contract(folder, semantic_data, required=semantic_contract_applied)
    management = validate_management_contract(folder, semantic_data, required=semantic_contract_applied)
    semantic_conflicts = validate_semantic_conflicts(data, sidecars,
        organic_only_ids=source_context.get("organic_only_observation_ids", []) if not source_context["errors"] else [])
    for check in (source_context, formulas, management, semantic_conflicts):
        errors.extend(check["errors"])
        blockers.extend(check["blockers"])
    for scope in scopes:
        sid = scope.get("scope_id", "?")
        if scope.get("paper_id") != folder.name:
            errors.append(f"{sid}: scope paper_id differs from directory")
        for field in ("scope_label", "source_definition", "source_pdf_page", "source_locator", "dependency_group_id"):
            if not scope.get(field, "").strip():
                blockers.append(f"{sid}: scope {field} missing")
        if scope.get("review_status") not in REVIEW_STATUSES:
            errors.append(f"{sid}: invalid scope review_status")
        if scope.get("review_status") != "reviewed" or not scope.get("reviewer", "").strip():
            blockers.append(f"{sid}: scope evidence not reviewed")
        check_file(scope.get("evidence_image", ""), f"{sid}.scope.evidence_image")
    obs = {row.get("arm_observation_id", ""): row for row in data["arm_observations"]}
    evidences = sidecars["observation_evidence"]
    evidence_counts = Counter(row.get("arm_observation_id", "") for row in evidences)
    evmap = {row.get("arm_observation_id", ""): row for row in evidences}
    experiment_map = {row.get("experiment_id", ""): row for row in data["experiments"]}
    for oid in obs:
        if evidence_counts[oid] != 1:
            blockers.append(f"{oid}: exactly one observation_evidence record required")
    for oid, count in evidence_counts.items():
        if not oid or oid not in obs or count > 1:
            errors.append(f"observation_evidence: unknown/blank/duplicate observation ID {oid!r}")
    for ev in evidences:
        oid = ev.get("arm_observation_id", "?")
        row = obs.get(oid, {})
        for field, choices in OBS_ENUMS.items():
            value = ev.get(field, "").strip()
            if value and value not in choices:
                errors.append(f"{oid}.evidence.{field}: invalid enum {value!r}")
            if not value and field != "missing_reason_standard":
                blockers.append(f"{oid}.evidence.{field}: declaration missing")
        if ev.get("paper_id") != folder.name:
            errors.append(f"{oid}: evidence paper_id mismatch")
        scope = scope_map.get(row.get("arm_id", ""))
        if scope:
            for field in ("statistic_level", "dependency_group_id"):
                if ev.get(field) != scope.get(field):
                    errors.append(f"{oid}: {field} differs from referenced scope")
            warnings.append(f"{oid}: scope observation is retained separately and excluded from default pairing")
        elif ev.get("statistic_level") in {"marginal_mean", "pooled_across_arms", "overall_mean", "reported_contrast"}:
            blockers.append(f"{oid}: an across-arm aggregate must reference a documented arm_scope, not a complete treatment arm")
        if ev.get("review_status") != "reviewed" or not ev.get("reviewer", "").strip():
            blockers.append(f"{oid}: observation evidence not reviewed")
        for field in ("source_locator", "definition_id", "measurement_basis", "study_family_id", "sampling_event_id", "dependency_group_id"):
            if not ev.get(field, "").strip() or ev.get(field) == "unclear":
                blockers.append(f"{oid}: evidence {field} missing or unclear")
        check_file(ev.get("evidence_image", ""), f"{oid}.evidence_image")
        if ev.get("cross_source_checked") != "yes":
            blockers.append(f"{oid}: table/text/figure cross-source check not complete")
        mean = row.get("mean_value", "").strip()
        reason = ev.get("missing_reason_standard", "")
        if mean and reason:
            errors.append(f"{oid}: numeric mean including true zero cannot have a sidecar missing reason")
        if not mean and not reason:
            blockers.append(f"{oid}: missing numeric mean requires explicit standardized reason")
        if not mean and reason in {"unclear", "figure_not_digitized", "not_extractable", "author_contact_pending"}:
            blockers.append(f"{oid}: numerical extraction remains incomplete ({reason})")
        if reason and reason != "figure_not_digitized" and not row.get("missing_reason"):
            blockers.append(f"{oid}: mean missing reason needs a v1.7 core missingness record")
        if reason == "figure_not_digitized" and row.get("missing_reason") != "not_extractable":
            errors.append(f"{oid}: figure_not_digitized must map to v1.7 not_extractable")
        source_kind = ev.get("source_kind")
        if source_kind == "figure_reference":
            errors.append(f"{oid}: figure_reference is inventory-only and cannot be an observation mean source")
        if source_kind == "figure_pending":
            blockers.append(f"{oid}: figure digitization pending")
            if mean:
                errors.append(f"{oid}: figure_pending cannot carry a guessed numeric mean")
        if source_kind in {"figure_digitized", "figure_printed", "figure_pending"} and row.get("data_location_type") != "figure":
            errors.append(f"{oid}: figure source_kind conflicts with data_location_type")
        if row.get("data_location_type") == "figure" and source_kind not in {"figure_digitized", "figure_printed", "figure_pending"}:
            errors.append(f"{oid}: figure observation requires an explicit figure evidence category")
        if row.get("extraction_method") == "digitized_figure" and source_kind != "figure_digitized":
            errors.append(f"{oid}: digitized_figure method requires figure_digitized evidence")
        if source_kind == "figure_digitized" and ((not ev.get("digitization_id") and oid not in generic_observations) or row.get("extraction_method") != "digitized_figure"):
            blockers.append(f"{oid}: digitized figure needs digitization_id and digitized_figure method")
        if source_kind == "figure_printed" and not mean:
            blockers.append(f"{oid}: printed figure number has not been transcribed")
        if source_kind == "figure_printed" and row.get("extraction_method") == "digitized_figure":
            errors.append(f"{oid}: printed number transcription must not be labelled digitization")
        acceptable_n_bases = {"independent_experimental_units"} | ({"observational_independent_units"} if include_observational else set())
        if row.get("n") and ev.get("n_basis") not in acceptable_n_bases:
            blockers.append(f"{oid}: n is not supported as independent experimental units")
        if ev.get("statistic_level") in SCOPE_TYPES | {"other", "unclear"}:
            warnings.append(f"{oid}: {ev.get('statistic_level')} must remain separate from arm-by-year estimates")
        if ev.get("study_setting") == "ex_situ_lab":
            analysis_holds.append(f"{oid}: documented ex_situ_lab result retained; analysis eligibility remains a separate policy decision")
        elif ev.get("study_setting") in {"mixed", "unclear"}:
            blockers.append(f"{oid}: setting needs an explicit eligibility decision")
        if row.get("sampling_event_id") != ev.get("sampling_event_id"):
            errors.append(f"{oid}: sampling_event_id differs between core and evidence")
        if row.get("effect_cluster_id") != ev.get("dependency_group_id"):
            errors.append(f"{oid}: effect_cluster_id and dependency_group_id disagree")
        family = experiment_map.get(row.get("experiment_id", ""), {}).get("experiment_family_id", "")
        if family and family != ev.get("study_family_id"):
            errors.append(f"{oid}: study_family_id differs from experiment_family_id")
        if row.get("uncertainty_value"):
            if ev.get("uncertainty_scale") not in {"reported", "standard"} or not ev.get("uncertainty_unit"):
                blockers.append(f"{oid}: uncertainty needs its scale and unit")
            if row.get("uncertainty_type") in {"SD", "SE", "SEM", "LSD"}:
                expected_unit = row.get("unit_reported" if ev.get("uncertainty_scale") == "reported" else "unit_standard")
                if ev.get("uncertainty_unit") != expected_unit:
                    errors.append(f"{oid}: uncertainty unit conflicts with declared scale")
            if row.get("uncertainty_type") == "variance":
                expected_unit = row.get("unit_reported" if ev.get("uncertainty_scale") == "reported" else "unit_standard", "")
                if ev.get("uncertainty_unit") not in {f"({expected_unit})^2", f"{expected_unit}^2"}:
                    errors.append(f"{oid}: variance unit must explicitly be the squared unit")
        elif ev.get("uncertainty_scale") != "none" or ev.get("uncertainty_unit"):
            errors.append(f"{oid}: absent uncertainty requires scale=none and empty uncertainty_unit")

    # Inventory and observation references are checked in both directions.
    inventory = sidecars["source_inventory"]
    inventory_map = {row.get("source_id", ""): row for row in inventory}
    inventory_counts = Counter(row.get("source_id", "") for row in inventory)
    source_links = sidecars["observation_source_links"]
    source_link_counts = Counter((row.get("source_id", ""), row.get("arm_observation_id", "")) for row in source_links)
    corroborating_pairs: set[tuple[str, str]] = set(visual["secondary_pairs"])
    for link in source_links:
        sid, oid = link.get("source_id", ""), link.get("arm_observation_id", "")
        label = f"source link {sid}/{oid}"
        entry, row, ev = inventory_map.get(sid), obs.get(oid), evmap.get(oid, {})
        issues_before = (len(errors), len(blockers))
        if source_link_counts[(sid, oid)] != 1:
            errors.append(f"{label}: duplicate source/observation link")
        if not entry or not row or inventory_counts[sid] != 1:
            errors.append(f"{label}: orphan or ambiguous source/observation reference")
            continue
        if oid not in split_ids(entry.get("arm_observation_ids", "")) or entry.get("in_scope") != "yes":
            errors.append(f"{label}: observation must be linked by its in-scope inventory source")
        if link.get("source_role") != "corroborating_mean":
            errors.append(f"{label}: only corroborating_mean is supported")
        if entry.get("source_kind") not in {"text", "table", "figure_printed"}:
            errors.append(f"{label}: corroborating mean must be a printed source")
        if ev.get("value_scale") != "reported":
            errors.append(f"{label}: corroborating mean currently requires value_scale=reported")
        value, core_mean = link.get("reported_value", ""), row.get("mean_value", "")
        if number(value) is None or number(core_mean) is None or Decimal(value) != Decimal(core_mean):
            errors.append(f"{label}: corroborating reported_value differs from finite core reported mean")
        if not link.get("unit_reported") or link.get("unit_reported") != row.get("unit_reported"):
            errors.append(f"{label}: corroborating unit_reported differs from core reported unit")
        if not link.get("source_locator", "").strip():
            blockers.append(f"{label}: corroborating source_locator missing")
        if link.get("evidence_image") != entry.get("evidence_image"):
            errors.append(f"{label}: corroborating evidence_image differs from inventory source")
        check_file(link.get("evidence_image", ""), f"{label}.evidence_image")
        if link.get("review_status") not in REVIEW_STATUSES:
            errors.append(f"{label}: invalid corroborating review_status")
        if link.get("review_status") != "reviewed" or not link.get("reviewer", "").strip() or entry.get("review_status") != "reviewed":
            blockers.append(f"{label}: corroborating source not reviewed")
        if (len(errors), len(blockers)) == issues_before:
            corroborating_pairs.add((sid, oid))

    # This only recognizes a declared secondary SD relationship. The full
    # coordinate/bundle/year/scale checks below still run for every such link.
    digitizations = sidecars["digitization_log"]
    digit_ids = Counter(row.get("digitization_id", "") for row in digitizations)
    digit_map = {row.get("digitization_id", ""): row for row in digitizations}
    digit_links = sidecars["observation_digitization_links"]
    digit_link_counts = Counter((row.get("arm_observation_id", ""), row.get("digitization_id", "")) for row in digit_links)
    digit_link_map = {(row.get("arm_observation_id", ""), row.get("digitization_id", "")): row for row in digit_links}

    def is_secondary_sd_source(entry: dict, oid: str) -> bool:
        row, ev = obs[oid], evmap.get(oid, {})
        did = ev.get("digitization_id", "")
        record, link = digit_map.get(did, {}), digit_link_map.get((oid, did), {})
        return bool(
            entry.get("source_kind") == "figure_digitized"
            and ev.get("source_kind") in {"text", "table", "figure_printed"}
            and digit_ids[did] == 1 and digit_link_counts[(oid, did)] == 1
            and oid in split_ids(record.get("arm_observation_ids", ""))
            and record.get("paper_id") == folder.name
            and entry.get("source_pdf_page") == record.get("source_pdf_page")
            and entry.get("table_figure_id") == record.get("table_figure_id")
            and link.get("mean_source") == "printed"
            and ((link.get("uncertainty_source") == "digitized" and number(row.get("uncertainty_value", "")) is not None)
                 or (link.get("uncertainty_source") == "unavailable" and not row.get("uncertainty_value", "")))
            and row.get("uncertainty_type") == record.get("error_bar_type") == "SD"
        )

    # These sources supply uncertainty for an already transcribed mean. Do not
    # demand an invented second mean ledger row. Full bundle checks still run.
    secondary_uncertainty_sources = {
        entry.get("source_id", "") for entry in inventory
        if split_ids(entry.get("arm_observation_ids", "")) and all(
            oid in obs and is_secondary_sd_source(entry, oid)
            for oid in split_ids(entry.get("arm_observation_ids", "")))
    }
    secondary_uncertainty_sources.update(visual["uncertainty_only_source_ids"])
    corroborating_pairs.update(validate_result_contract(
        folder, data, sidecars, initial_review, result_contract_applied,
        errors, blockers, warnings, check_file, secondary_uncertainty_sources))

    source_ids: set[str] = set()
    covered: set[str] = set()
    for entry in inventory:
        sid = entry.get("source_id", "")
        if not sid or sid in source_ids:
            errors.append(f"source_inventory: blank or duplicate source_id {sid!r}")
        source_ids.add(sid)
        if entry.get("paper_id") != folder.name:
            errors.append(f"{sid}: inventory paper_id mismatch")
        if entry.get("source_kind") not in SOURCE_KINDS:
            errors.append(f"{sid}: invalid inventory source_kind")
        if entry.get("source_kind") == "figure_reference" and sid not in visual["uncertainty_only_source_ids"]:
            blockers.append(f"{sid}: figure_reference requires reconciled visual text_table_direct positions")
        if entry.get("in_scope") not in {"yes", "no"}:
            errors.append(f"{sid}: in_scope must be yes/no")
        if entry.get("coverage_status") not in COVERAGE_STATUSES:
            errors.append(f"{sid}: invalid coverage_status")
        if entry.get("review_status") not in REVIEW_STATUSES:
            errors.append(f"{sid}: invalid inventory review_status")
        if not entry.get("source_pdf_page") or not entry.get("outcome_family"):
            blockers.append(f"{sid}: source page and outcome family required")
        check_file(entry.get("evidence_image", ""), f"{sid}.inventory.evidence_image")
        ids = split_ids(entry.get("arm_observation_ids", ""))
        if len(ids) != len(set(ids)):
            errors.append(f"{sid}: duplicate linked observation ID")
        for oid in ids:
            if oid not in obs:
                errors.append(f"{sid}: unknown linked observation {oid}")
                continue
            if entry.get("in_scope") != "yes":
                errors.append(f"{sid}: out-of-scope inventory cannot link active core observations")
            ev = evmap.get(oid, {})
            primary_source = bool(ev and ev.get("source_kind") == entry.get("source_kind")
                and entry.get("source_pdf_page") == obs[oid].get("source_pdf_page")
                and entry.get("table_figure_id") == obs[oid].get("table_figure_id"))
            if primary_source and entry.get("in_scope") == "yes":
                covered.add(oid)
            secondary_source = is_secondary_sd_source(entry, oid) or (sid, oid) in corroborating_pairs
            if not secondary_source and ev and ev.get("source_kind") != entry.get("source_kind"):
                errors.append(f"{sid}/{oid}: inventory source kind disagrees with evidence")
            if not secondary_source and entry.get("source_pdf_page") != obs[oid].get("source_pdf_page"):
                errors.append(f"{sid}/{oid}: inventory source page disagrees with observation")
            if not secondary_source and entry.get("table_figure_id") != obs[oid].get("table_figure_id"):
                errors.append(f"{sid}/{oid}: inventory table/figure disagrees with observation")
        raw_count = entry.get("expected_observation_count", "").strip()
        expected_count = number(raw_count)
        unknown_count = raw_count in {"", "unknown"}
        if entry.get("in_scope") == "yes":
            no_mean = entry.get("coverage_status") in {"qualitative_only", "no_extractable_mean"}
            if unknown_count and not entry.get("notes", "").strip():
                blockers.append(f"{sid}: unknown expected count requires a source-grounded explanation")
            if not unknown_count and (expected_count is None or expected_count < 0 or not expected_count.is_integer()):
                errors.append(f"{sid}: in-scope expected_observation_count must be a nonnegative integer")
            elif not unknown_count and expected_count != len(ids):
                blockers.append(f"{sid}: expected {int(expected_count)} observations but linked {len(ids)}")
            if no_mean:
                if ids or (not unknown_count and expected_count != 0):
                    errors.append(f"{sid}: qualitative/no-extractable-mean disposition must have zero linked observations and no positive expected count")
                if not entry.get("notes", "").strip() or not entry.get("table_figure_id", "").strip():
                    blockers.append(f"{sid}: no-mean disposition requires precise source location and explanation")
                if entry.get("source_kind") == "figure_pending":
                    errors.append(f"{sid}: pending numerical figure cannot be disposed as no extractable mean")
                warnings.append(f"{sid}: no-mean coverage is a source-review declaration; it does not independently verify that numerical results are absent")
            elif unknown_count:
                blockers.append(f"{sid}: unknown expected observation count cannot establish numerical coverage")
            if (not no_mean and entry.get("coverage_status") != "complete") or entry.get("review_status") != "reviewed":
                blockers.append(f"{sid}: in-scope source not fully extracted/reviewed")
            if entry.get("source_kind") == "figure_pending":
                blockers.append(f"{sid}: in-scope figure still pending")
            if not ids and not no_mean:
                blockers.append(f"{sid}: in-scope source has no linked observations")
        elif entry.get("coverage_status") != "out_of_scope" or not entry.get("notes", "").strip():
            blockers.append(f"{sid}: excluded source needs out_of_scope and explicit reason")
    if not inventory:
        blockers.append("source inventory is empty; omitted outcome families cannot be ruled out")
    for oid in set(obs) - covered:
        blockers.append(f"{oid}: observation has no in-scope inventory source matching its primary mean location")

    for did, count in digit_ids.items():
        if not did or count != 1:
            errors.append(f"digitization_log: blank or duplicate digitization_id {did!r}")
    for ev in evidences:
        # A text/table mean may have its SD read from a graph. Keep its mean source
        # category and still enforce the linked digitization's full evidence gate.
        if (ev.get("source_kind") == "figure_digitized" or ev.get("digitization_id")) and ev.get("arm_observation_id") not in generic_observations:
            record = digit_map.get(ev.get("digitization_id", ""))
            if record is None or ev.get("arm_observation_id") not in split_ids(record.get("arm_observation_ids", "")):
                blockers.append(f"{ev.get('arm_observation_id')}: no matching digitization log")
    for record in digitizations:
        did = record.get("digitization_id", "?")
        if record.get("paper_id") != folder.name:
            errors.append(f"{did}: digitization paper_id mismatch")
        for oid in split_ids(record.get("arm_observation_ids", "")):
            if oid not in obs or evmap.get(oid, {}).get("digitization_id") != did:
                errors.append(f"{did}: orphan digitization observation {oid}")
            elif evmap.get(oid, {}).get("source_kind") == "figure_digitized" and (record.get("source_pdf_page") != obs[oid].get("source_pdf_page") or record.get("table_figure_id") != obs[oid].get("table_figure_id")):
                errors.append(f"{did}/{oid}: digitization source locator differs from observation")
            elif evmap.get(oid, {}).get("source_kind") != "figure_digitized":
                if not obs[oid].get("uncertainty_value") or record.get("error_bar_type") != obs[oid].get("uncertainty_type"):
                    blockers.append(f"{did}/{oid}: mixed-source digitization requires matching numeric uncertainty and error-bar type")
        if not split_ids(record.get("arm_observation_ids", "")):
            blockers.append(f"{did}: digitization log has no linked observations")
        for field in ("tool", "tool_version", "source_pdf_page", "table_figure_id", "error_bar_notes", "first_reader", "independent_reader", "tolerance_rule"):
            if not record.get(field, "").strip():
                blockers.append(f"{did}: digitization {field} missing")
        for field in ("evidence_image", "calibration_file", "legend_mapping_file", "data_file", "independent_read_file"):
            check_file(record.get(field, ""), f"{did}.{field}")
        if record.get("error_bar_type") not in {"SD", "SE", "SEM", "CI95", "none", "unclear"}:
            errors.append(f"{did}: invalid error_bar_type")
        if record.get("error_bar_type") == "unclear":
            blockers.append(f"{did}: error-bar meaning unresolved")
        if record.get("first_reader") == record.get("independent_reader"):
            blockers.append(f"{did}: independent digitization reader must be distinct")
        if record.get("review_status") != "reviewed" or record.get("independent_review_status") != "reviewed":
            blockers.append(f"{did}: digitization and independent reread not reviewed")

    # Numeric chain: published mean and graph uncertainty may have separate sources.
    # The bundle validator re-computes values from both original coordinate reads.
    links = sidecars["observation_digitization_links"]
    link_counts = Counter((row.get("arm_observation_id", ""), row.get("digitization_id", "")) for row in links)
    for (oid, did), count in link_counts.items():
        if count != 1 or oid not in obs or did not in digit_map or evmap.get(oid, {}).get("digitization_id") != did:
            errors.append(f"digitization link {oid}/{did}: duplicate, orphan or mismatched reference")
    bundle_values: dict[str, dict] = {}
    checked_bundles: set[Path] = set()
    for did, record in digit_map.items():
        raw_file = record.get("data_file", "")
        data_file = (folder / raw_file).resolve()
        if not raw_file or not data_file.is_relative_to(folder) or data_file.name != "digitized_values.csv":
            blockers.append(f"{did}: data_file must point to a complete coordinate bundle's digitized_values.csv")
            continue
        bundle_dir = data_file.parent
        for field, basename in (("calibration_file", "calibration.json"), ("independent_read_file", "raw_points_independent.csv")):
            if (folder / record.get(field, "")).resolve() != bundle_dir / basename:
                errors.append(f"{did}: {field} must identify the frozen coordinate bundle's {basename}")
        if bundle_dir not in checked_bundles:
            checked_bundles.add(bundle_dir)
            bundle_issues = validate_digitization_bundle(bundle_dir)
            blockers.extend(f"{did}: {issue}" for issue in bundle_issues)
            bundle_manifest, issues = load_json(bundle_dir / "bundle_manifest.json")
            blockers.extend(f"{did}: {issue}" for issue in issues)
            if bundle_manifest.get("paper_id") != folder.name:
                errors.append(f"{did}: bundle paper_id differs from extraction")
            paper_hash = data["papers"][0].get("source_pdf_sha256", "") if data["papers"] else ""
            if not paper_hash or str(bundle_manifest.get("source_pdf_sha256", "")).lower() != paper_hash.lower():
                errors.append(f"{did}: bundle PDF SHA differs from source paper")
        if result_contract_applied:
            try:
                from graph_precision import validate_precision_propagation
                precision_issues = validate_precision_propagation(
                    bundle_dir, data["arm_observations"],
                    [link for link in digit_links if link.get("digitization_id") == did],
                    [row for row in sidecars["observation_precision"] if row.get("digitization_id") == did])
                blockers.extend(f"{did}: {issue}" for issue in precision_issues)
            except (ImportError, OSError, ValueError, TypeError, KeyError) as exc:
                blockers.append(f"{did}: graph precision propagation could not be verified: {exc}")
        _, rows, issues = read_csv(data_file)
        errors.extend(issues)
        ids = [row.get("point_id", "") for row in rows]
        if "" in ids or len(ids) != len(set(ids)):
            errors.append(f"{did}: bundle point_id must be nonblank and unique")
        bundle_values[did] = {row.get("point_id", ""): row for row in rows}
        for oid in split_ids(record.get("arm_observation_ids", "")):
            if link_counts[(oid, did)] != 1:
                blockers.append(f"{did}/{oid}: exactly one observation_digitization_links row required")
    for link in links:
        oid, did = link.get("arm_observation_id", ""), link.get("digitization_id", "")
        point = bundle_values.get(did, {}).get(link.get("point_id", ""))
        if point is None:
            blockers.append(f"{did}/{oid}: digitized point_id not found")
            continue
        row, ev = obs.get(oid, {}), evmap.get(oid, {})
        record = digit_map.get(did, {})
        if point.get("source_pdf_page") != record.get("source_pdf_page") or point.get("table_figure_id") != record.get("table_figure_id"):
            errors.append(f"{did}/{oid}: point source locator disagrees with digitization log")
        if point.get("first_reader") != record.get("first_reader") or point.get("independent_reader") != record.get("independent_reader"):
            errors.append(f"{did}/{oid}: log readers disagree with the frozen coordinate readers")
        if "digitized" in {link.get("mean_source"), link.get("uncertainty_source")}:
            core_year, graph_year = number(row.get("measurement_year", "")), number(point.get("year", ""))
            if core_year is not None and (graph_year is None or core_year != graph_year):
                errors.append(f"{did}/{oid}: graph year differs from the core measurement year")
            if ev.get("statistic_level") == "pooled_across_years" and graph_year is not None:
                blockers.append(f"{did}/{oid}: a single-year graph cannot supply a pooled-across-years mean or SD")
        factor = number(link.get("graph_to_reported_factor", ""))
        if factor is None or factor <= 0:
            errors.append(f"{did}/{oid}: graph_to_reported_factor must be finite and positive")
            continue
        for source_field, core_field, point_field, status_field, scale_field in (
            ("mean_source", "mean_value", "mean_value", "mean_status", "value_scale"),
            ("uncertainty_source", "uncertainty_value", "sd_value", "sd_status", "uncertainty_scale"),
        ):
            source = link.get(source_field, "")
            if source not in {"printed", "digitized", "unavailable"}:
                errors.append(f"{did}/{oid}: invalid {source_field}")
                continue
            if source == "unavailable":
                if row.get(core_field, "").strip():
                    errors.append(f"{did}/{oid}: unavailable {source_field} cannot carry a core value")
                blockers.append(f"{did}/{oid}: {source_field} remains unavailable")
            elif source == "printed":
                if not row.get(core_field, "").strip():
                    blockers.append(f"{did}/{oid}: printed {source_field} lacks its transcribed core value")
            else:
                if point.get(status_field) != "cross_read_agree" or number(point.get(point_field, "")) is None:
                    blockers.append(f"{did}/{oid}: {source_field} lacks an agreed independent coordinate reading")
                    continue
                if core_field == "uncertainty_value" and row.get("uncertainty_type") != "SD":
                    errors.append(f"{did}/{oid}: bundle sd_value can only populate an explicitly reported SD")
                conversion = number(row.get("unit_conversion_factor", "")) if ev.get(scale_field) == "standard" else 1.0
                expected = number(point[point_field]) * factor
                if conversion is None or conversion <= 0:
                    blockers.append(f"{did}/{oid}: positive reported-to-standard conversion required")
                    continue
                actual = number(row.get(core_field, ""))
                if actual is None or not math.isclose(actual, expected * conversion, rel_tol=1e-8, abs_tol=1e-10):
                    errors.append(f"{did}/{oid}: core {core_field} differs from agreed graph value at declared scale")
        if ev.get("source_kind") == "figure_digitized" and link.get("mean_source") != "digitized":
            errors.append(f"{did}/{oid}: figure_digitized mean requires mean_source=digitized")
        if ev.get("source_kind") in {"text", "table", "figure_printed"} and link.get("mean_source") != "printed":
            errors.append(f"{did}/{oid}: printed mean source must remain printed in digitization link")

    indexed = {table: {row.get(PRIMARY_KEYS[table], ""): row for row in data[table]} for table in TABLES}
    metadata: dict[tuple[str, str, str], dict] = {}
    for entry in sidecars["metadata_evidence"]:
        table, rid, field = (entry.get(key, "") for key in ("table", "record_id", "field"))
        key = (table, rid, field)
        label = ".".join(key)
        if key in metadata:
            errors.append(f"{label}: duplicate metadata evidence key")
        metadata[key] = entry
        row = indexed.get(table, {}).get(rid)
        if row is None or field not in row and field not in METADATA_EXTRA_FIELDS:
            errors.append(f"{label}: invalid metadata target")
            continue
        actual = row.get(field, "") if field in row else evmap.get(rid, {}).get(field, "")
        target_available = field in row or rid in evmap
        if field != "study_design_setting" and target_available and entry.get("normalized_value") != actual:
            errors.append(f"{label}: metadata normalized_value differs from target field")
        if entry.get("review_status") not in REVIEW_STATUSES:
            errors.append(f"{label}: invalid metadata review_status")
        if entry.get("review_status") != "reviewed" or not entry.get("reviewer", "").strip():
            blockers.append(f"{label}: metadata has not been reviewed")
        for required in ("reported_value", "definition", "source_pdf_page", "source_locator"):
            if not entry.get(required, "").strip():
                blockers.append(f"{label}: {required} missing")
        check_file(entry.get("evidence_image", ""), f"{label}.evidence_image")
        if field in {"latitude", "longitude"}:
            raw = entry.get("reported_value", "")
            dms = re.search(r"(\d+(?:\.\d+)?)\s*[°º]\s*(\d+(?:\.\d+)?)\s*['′’m]", raw)
            seconds = re.search(r"['′’m]\s*(\d+(?:\.\d+)?)\s*[\"″”s]", raw)
            if dms and float(dms[2]) >= 60 or seconds and float(seconds[1]) >= 60:
                if entry.get("normalized_value", "").strip():
                    errors.append(f"{label}: raw DMS minutes/seconds >= 60 must not be normalized")
                else:
                    blockers.append(f"{label}: raw DMS coordinate anomaly remains unresolved")
        if field == "study_design_setting":
            if entry.get("normalized_value") not in DESIGN_SETTINGS:
                errors.append(f"{label}: invalid study_design_setting")
            elif entry.get("normalized_value") != "field_experiment" and not (include_observational and entry.get("normalized_value") == "farmer_observation"):
                blockers.append(f"{label}: current scope requires an explicit field-experiment eligibility decision")
    for table, fields in METADATA_FIELDS.items():
        for rid, row in indexed[table].items():
            required_fields = {field for field in fields if row.get(field, "").strip()}
            if table == "experiments":
                required_fields.update({"study_design_setting", "start_year"})
            if table == "arm_observations":
                required_fields.add("definition_id")
                # Pooled means and genuinely unreported timing must remain blank.
                # Their missingness is documented per field, never filled by inference.
                required_fields.update({"measurement_year", "years_since_adoption"})
            for field in required_fields:
                if (table, rid, field) not in metadata:
                    blockers.append(f"{table}.{rid}.{field}: traceable metadata evidence required")
    for oid, row in obs.items():
        conversion_evidence = [entry for entry in sidecars["metadata_evidence"]
                               if entry.get("table") == "arm_observations"
                               and entry.get("record_id") == oid
                               and entry.get("field") == "unit_conversion_factor"]
        significance_evidence = [entry for entry in sidecars["metadata_evidence"]
                                 if entry.get("table") == "arm_observations"
                                 and entry.get("record_id") == oid
                                 and entry.get("field") == "significance_letter"]
        if oid in evmap:
            numerical = validate_numeric_contract(row, evmap.get(oid, {}),
                                                  conversion_evidence=conversion_evidence,
                                                  significance_evidence=significance_evidence)
            errors.extend(f"{oid}: {issue}" for issue in numerical["errors"])
            blockers.extend(f"{oid}: {issue}" for issue in numerical["blockers"])
        if row.get("mean_value", "").strip() and row.get("missing_reason", "").strip():
            explained = [entry for (table, rid, field), entry in metadata.items()
                         if table == "arm_observations" and rid == oid and field in row
                         and not row[field].strip() and entry.get("normalized_value") == ""
                         and entry.get("reported_value", "").strip() and entry.get("definition", "").strip()
                         and entry.get("review_status") == "reviewed"]
            if not explained:
                blockers.append(f"{oid}: core missing_reason with a numeric mean must identify the other blank field in reviewed metadata")
        for field in ("measurement_year", "years_since_adoption"):
            if not row.get(field, "").strip() and not row.get("missing_reason", "").strip():
                blockers.append(f"{oid}.{field}: unavailable timing needs an explicit missing reason and field-specific metadata")

    review_path = folder / "paper_review.json"
    review: dict = {}
    if not review_path.exists():
        blockers.append("paper_review.json: review declaration missing")
    else:
        review, issues = load_json(review_path)
        errors.extend(issues)
        if review.get("schema_version") != SCHEMA_VERSION or review.get("paper_id") != folder.name:
            errors.append("paper_review: schema_version or paper_id mismatch")
        if type(review.get("include_observational")) is not bool:
            errors.append("paper_review.include_observational: must be an explicit JSON boolean")
        count = review.get("pdf_page_count")
        pages = review.get("reviewed_pdf_pages")
        if type(count) is not int or count < 1:
            errors.append("paper_review: pdf_page_count must be a positive integer")
        if not isinstance(pages, list) or any(type(page) is not int for page in pages):
            errors.append("paper_review: reviewed_pdf_pages must be an integer array")
        elif type(count) is int:
            if len(pages) != len(set(pages)) or any(page < 1 or page > count for page in pages):
                errors.append("paper_review: duplicate or out-of-range reviewed PDF pages")
            if set(pages) != set(range(1, count + 1)):
                blockers.append("paper_review: not all PDF pages are declared reviewed")
        for field in ("inventory_complete", "full_text_crosscheck_complete", "metadata_review_complete"):
            if type(review.get(field)) is not bool:
                errors.append(f"paper_review.{field}: must be JSON boolean")
            if review.get(field) is not True:
                blockers.append(f"paper_review.{field}: incomplete")
        if review.get("review_status") not in REVIEW_STATUSES:
            errors.append("paper_review: invalid review_status")
        if review.get("review_status") != "reviewed" or not str(review.get("reviewer", "")).strip():
            blockers.append("paper_review: final source-review declaration missing")
        independent_status = review.get("independent_review_status")
        if independent_status not in REVIEW_STATUSES:
            errors.append("paper_review: invalid independent_review_status")
        if independent_status == "reviewed":
            independent_reviewer = str(review.get("independent_reviewer", "")).strip()
            if not independent_reviewer or independent_reviewer == str(review.get("reviewer", "")).strip():
                errors.append("paper_review: independent reviewer must be identified and distinct from extraction reviewer")
        else:
            warnings.append("Independent source review is pending/unresolved; model reread is a separate declaration.")
        pending = review.get("pending_items")
        if not isinstance(pending, list) or any(not isinstance(item, str) for item in pending):
            errors.append("paper_review.pending_items: must be a string array")
        elif pending:
            blockers.append("paper_review: pending items remain")
        analysis_notes = review.get("analysis_policy_notes", [])
        if not isinstance(analysis_notes, list) or any(not isinstance(item, str) or not item.strip() for item in analysis_notes):
            errors.append("paper_review.analysis_policy_notes: must be a nonempty-string array")
        else:
            analysis_holds.extend("analysis policy: " + note for note in analysis_notes)
        families = review.get("scope_outcome_families")
        if not isinstance(families, list) or not families or any(not isinstance(value, str) or not value.strip() for value in families):
            blockers.append("paper_review: explicit outcome scope required")
        else:
            for entry in inventory:
                if entry.get("in_scope") == "yes" and entry.get("outcome_family") not in families:
                    errors.append(f"{entry.get('source_id')}: in-scope inventory family absent from declared scope")
    page_count = review.get("pdf_page_count")
    if type(page_count) is int and page_count > 0:
        located_rows = [("arm_observations", row) for row in data["arm_observations"]]
        located_rows.extend((name, row) for name in ("source_inventory", "digitization_log", "metadata_evidence", "arm_scopes", "change_log") for row in sidecars[name])
        for table, row in located_rows:
            raw_pages = row.get("source_pdf_page", "")
            if not raw_pages:
                continue
            values = pdf_pages(raw_pages)
            if values is None or any(page < 1 or page > page_count for page in values):
                errors.append(f"{table}: source_pdf_page {raw_pages!r} is not a valid one-based PDF page location")
    manifest_path = folder / "source" / "render_manifest.json"
    if not manifest_path.exists():
        blockers.append("source/render_manifest.json: source PDF page manifest missing")
    else:
        manifest, issues = load_json(manifest_path)
        errors.extend(issues)
        if manifest.get("page_count") != review.get("pdf_page_count"):
            errors.append("source manifest page_count differs from paper_review")
        pages = manifest.get("pages", [])
        if not isinstance(pages, list) or any(not isinstance(page, dict) for page in pages):
            errors.append("source manifest pages must be objects")
        else:
            page_ids = [page.get("page") for page in pages]
            count = manifest.get("page_count")
            if type(count) is not int or set(str(value) for value in page_ids) != set(str(value) for value in range(1, max(count or 0, 0) + 1)) or len(page_ids) != len(set(str(value) for value in page_ids)):
                errors.append("source manifest does not list each PDF page exactly once")
            for page in pages:
                check_file(str(page.get("image", "")), f"manifest page {page.get('page')} image", folder / "source")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", str(manifest.get("pdf_sha256", ""))):
            blockers.append("source manifest: PDF source hash missing/invalid")
        for paper in data["papers"]:
            if paper.get("source_pdf_sha256") and paper.get("source_pdf_sha256").lower() != str(manifest.get("pdf_sha256", "")).lower():
                errors.append("paper source PDF hash differs from render manifest")

    from scope_contract import validate_scope_contract
    scope_validation = validate_scope_contract(folder)
    errors.extend(scope_validation["errors"])
    blockers.extend(scope_validation["blockers"])
    from nonmean_adapter import validate_registry
    errors.extend(validate_registry(folder))
    screening = screening_classification(folder, data)
    errors.extend(screening["errors"])
    raw_structural_errors = list(dict.fromkeys(errors))
    if screening.get("excluded"):
        errors = [error for error in errors if error not in screening["not_applicable_messages"]]
        warnings.append("Valid excluded observational screening: site_id/measurement_context not fabricated; no experimental extraction claimed")
    errors = list(dict.fromkeys(errors))
    blockers = list(dict.fromkeys(blockers))
    warnings = list(dict.fromkeys(warnings))
    analysis_holds = list(dict.fromkeys(analysis_holds))
    analysis_policy_notes = review.get("analysis_policy_notes", [])
    if not isinstance(analysis_policy_notes, list):
        analysis_policy_notes = []
    source_policy_notes = definition_review.get("analysis_policy_notes", []) if not definition_review.get("errors") else []
    analysis_policy_notes = list(dict.fromkeys([item for item in analysis_policy_notes + source_policy_notes if isinstance(item, str)]))
    return {
        "schema_version": SCHEMA_VERSION, "release_version": RELEASE_VERSION, "paper_id": folder.name, "input_dir": str(folder),
        "review_contract_version": REVIEW_CONTRACT_VERSION if result_contract_applied else "legacy_not_applied",
        "visual_contract_version": VISUAL_CONTRACT_VERSION if visual_contract_applied else "legacy_not_applied",
        "integrity_contract_version": INTEGRITY_CONTRACT_VERSION if integrity_contract_applied else "legacy_not_applied",
        "semantic_contract_version": "1" if semantic_contract_applied else "legacy_explicit_checks",
        "source_context_validation": source_context,
        "formula_validation": formulas,
        "management_validation": management,
        "semantic_conflict_validation": semantic_conflicts,
        "change_log_mode": change_manifest.get("mode") if isinstance(change_manifest, dict) else "legacy_unverified",
        "abstract_scope_validation": abstract_validation,
        "analysis_policy_notes": analysis_policy_notes,
        "analysis_holds": analysis_holds,
        "retained_unmapped_observation_ids": sorted(retained_unmapped_ids),
        "visual_counts": visual["counts"],
        "row_counts": {table: len(rows) for table, rows in data.items()},
        "screening_validation": screening, "raw_structural_errors": raw_structural_errors,
        "validation_mode": "screening_only" if screening.get("excluded") else "extraction",
        "errors": errors, "blockers": blockers, "warnings": warnings,
        "structure_valid": not errors,
        "extraction_complete": not errors and not blockers and not screening.get("excluded"),
        "source_accuracy_verified": False, "analysis_ready": False,
        "model_review_status": review.get("review_status", "pending"),
        "independent_review_status": review.get("independent_review_status", "pending"),
        "verification_boundary": "Checks validate syntax, relationships, evidence-file presence and review declarations only. They do not reread PDF pixels, validate a digitization's numerical accuracy, or approve an analysis dataset.",
    }


def report_exit_code(report: dict) -> int:
    return 2 if report["errors"] else 3 if not report["extraction_complete"] else 0


def new_validation_report(path: Path, input_dir: Path, schema_dir: Path) -> Path:
    """Allow only named new self-check JSON files at the paper root, never sources."""
    path = path.expanduser().resolve()
    folder = input_dir.expanduser().resolve()
    if path.is_relative_to(folder):
        if path.parent != folder or not re.fullmatch(r"validation_[A-Za-z0-9_.-]+\.json", path.name) or path.name.casefold() == "validation_after_run.json":
            raise ValueError("Inside input-dir, only new validation_<name>.json at its root is allowed; validation_after_run.json is reserved for the runner")
        return new_file(path, inputs=(schema_dir,))
    return new_file(path, inputs=(folder, schema_dir))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-report", type=Path, required=True)
    parser.add_argument("--schema-dir", type=Path, default=PACKAGE_DIR / "codebook")
    args = parser.parse_args()
    if not args.input_dir.is_dir():
        parser.error("input-dir does not exist")
    try:
        output = new_validation_report(args.output_report, args.input_dir, args.schema_dir)
        report = validate_paper(args.input_dir, args.schema_dir)
        write_json_exclusive(output, report)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({key: report[key] for key in ("paper_id", "structure_valid", "extraction_complete", "source_accuracy_verified", "analysis_ready")}, ensure_ascii=False))
    print(f"errors={len(report['errors'])}; blockers={len(report['blockers'])}; report={output}")
    return report_exit_code(report)


if __name__ == "__main__":
    raise SystemExit(main())
