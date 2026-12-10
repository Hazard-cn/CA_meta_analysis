"""Source-bound management coverage and comparison description checks.

No control is selected or unreported operation inferred. Missing facts never
prove equality. Fingerprints prove evidence identity, not its interpretation.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re

FORMAT = "ca_management_evidence_1"
FILE_NAME = "management_evidence.json"
DIMENSIONS = (
    "tillage_operations", "crop_establishment", "residue_management",
    "crop_sequence", "n_input", "p_input", "k_input", "irrigation",
    "crop_protection", "other_inputs",
)
COMPONENT = dict(zip(DIMENSIONS, (
    "tillage", "other", "residue", "diversity", "inputs", "inputs",
    "inputs", "inputs", "inputs", "inputs",
)))
PERIOD = ("measurement_year", "crop_name", "season_label")
MISSING = {"", "unknown", "unclear", "not_reported", "not_applicable", "nr", "na", "n/a"}
CORE_FIELDS = {
    "tillage_operations": ("tillage_category", "tillage_depth_cm", "tillage_passes_yr", "soil_inversion"),
    "crop_establishment": ("crop_establishment_method",),
    "residue_management": ("residue_management", "residue_retained_pct", "residue_amount_mg_ha", "residue_crop_source", "residue_placement"),
    "crop_sequence": ("crop_diversity_category", "crop_sequence", "rotation_cycle_years", "species_richness_cycle", "fallow_present", "cover_crop_present", "cover_crop_species"),
    "n_input": ("n_fertilizer_kg_ha_yr",),
    "p_input": ("p_fertilizer_kg_ha_yr",),
    "k_input": ("k_fertilizer_kg_ha_yr",),
    "irrigation": ("irrigation_amount_mm_yr",),
    "crop_protection": ("herbicide_regime", "pesticide_regime"),
    "other_inputs": ("organic_amendment_type", "organic_amendment_mg_ha_yr", "planting_density", "planting_density_unit"),
}
NUMERIC_CORE = {name for fields in CORE_FIELDS.values() for name in fields
                if any(s in name for s in ("_cm", "_pct", "_mg_", "_kg_", "_mm_", "_years", "_yr"))}
NUMERIC_CORE.update(("planting_density", "species_richness_cycle"))
NUTRIENT_BASES = {"n_input": {"N", "PRODUCT", "UNKNOWN"},
                  "p_input": {"P", "P2O5", "PRODUCT", "UNKNOWN"},
                  "k_input": {"K", "K2O", "PRODUCT", "UNKNOWN"}}


def _normal(value):
    return " ".join(str(value if value is not None else "").strip().casefold().split())


def _known(value):
    return _normal(value) not in MISSING


def _number(value):
    try:
        val = Decimal(str(value))
        return val if val.is_finite() and abs(val.adjusted()) < 100 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _value(value):
    number = _number(value)
    return number if number is not None else _normal(value)


def _basis(value):
    return str(value or "").strip().translate(str.maketrans({"₂": "2", "₅": "5"})).upper()


def _period(row):
    return tuple(str(row.get(field, "") or "").strip() for field in PERIOD)


def _asset(folder, relative):
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("management source evidence requires a relative file path")
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("management source evidence must stay inside the paper directory")
    full = folder / path
    for node in (full, *full.parents):
        if node == folder.parent:
            break
        if node.is_symlink() or (node.exists() and getattr(node.lstat(), "st_file_attributes", 0) & 1024):
            raise ValueError("management source evidence cannot use symlinks or junctions")
    if not full.resolve().is_relative_to(folder) or not full.is_file():
        raise ValueError("management source evidence missing or outside paper directory")
    return full


def _evidence(folder, source, render):
    if not isinstance(source, dict):
        raise ValueError("management reported/not_reported/not_applicable fact requires source evidence")
    page = source.get("physical_page")
    if type(page) is not int or page < 1:
        raise ValueError("management source requires a positive physical PDF page")
    if not all(isinstance(source.get(f), str) and source[f].strip()
               for f in ("locator", "source_quote")):
        raise ValueError("management source requires locator and source_quote")
    if source.get("source_pdf_sha256") != render.get("pdf_sha256") or not render.get("pdf_sha256"):
        raise ValueError("management source PDF fingerprint differs from render manifest")
    pages = [p for p in render.get("pages", []) if str(p.get("page")) == str(page)]
    if len(pages) != 1:
        raise ValueError("management source page missing or duplicated in render manifest")
    image = _asset(folder, source.get("page_image"))
    expected = _asset(folder, "source/" + str(pages[0].get("image", "")))
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    if image != expected or source.get("page_image_sha256") != digest:
        raise ValueError("management source page image differs from render or fingerprint")
    if pages[0].get("image_sha256") and pages[0]["image_sha256"] != digest:
        raise ValueError("management rendered page fingerprint changed")


def _record_identity(record):
    if record.get("status") == "not_applicable":
        return ("not_applicable",)
    if record.get("status") != "reported":
        return None
    value = record.get("normalized_value", record.get("value_reported"))
    basis = record.get("normalized_basis", record.get("basis", ""))
    unit = record.get("normalized_unit", record.get("unit_reported", ""))
    if not _known(value) or _normal(basis) in {"unknown", "unclear"}:
        return None
    key = record.get("comparison_key")
    if _known(key) and record.get("comparison_definition"):
        return (_normal(key), _normal(basis), _normal(unit), "source_reviewed_key")
    return (_value(value), _normal(basis), _normal(unit),
            "numeric" if _number(value) is not None else "literal")


def _scoped_periods(data, arms):
    """Map summary observations only to explicitly listed real arm members."""
    scopes = {r.get("scope_id", r.get("arm_scope_id")): r for r in data.get("arm_scopes", [])}
    periods, unresolved = {}, []
    for row in data.get("arm_observations", []):
        arm = row.get("arm_id")
        members = [arm] if arm in arms else []
        scope = scopes.get(arm)
        if scope:
            raw = scope.get("member_arm_ids", scope.get("arm_ids", ""))
            try:
                members = (raw if isinstance(raw, list) else
                           json.loads(raw) if isinstance(raw, str) and raw.lstrip().startswith("[") else
                           re.split(r"[;|]", raw))
            except (ValueError, TypeError):
                members = []
            if not isinstance(members, list):
                members = []
            members = [str(a).strip() for a in members if str(a).strip() in arms]
        if not members:
            unresolved.append(row.get("arm_observation_id", arm or "unknown"))
        for member in members:
            periods.setdefault(member, set()).add(_period(row))
    return periods, unresolved


def validate_management_contract(folder, data, required=False):
    """Return errors/blockers/differences without mutating any source table.

    Missing factual coverage is a source blocker, never an approval request.
    Identity, path and checksum failures are errors. No value is imputed.
    """
    folder = Path(folder).resolve() if folder is not None else None
    result = {"active": bool(required), "errors": [], "blockers": [],
              "observed_differences": [], "unknown_dimensions": [], "comparison_blockers": {},
              "analysis_policy_notes": [], "current_teacher_questions": [],
              "source_accuracy_verified": False, "analysis_ready": False,
              "coverage": {"required_slots": 0, "recorded_slots": 0, "missing_slots": 0}}
    errors, blockers = result["errors"], result["blockers"]
    arms = {r.get("arm_id"): r for r in data.get("treatment_arms", [])}
    paper_ids = {r.get("paper_id") for r in data.get("papers", []) if r.get("paper_id")}
    if not paper_ids:
        paper_ids = {r.get("paper_id") for r in arms.values() if r.get("paper_id")}
    periods, unresolved_scopes = _scoped_periods(data, arms)
    expected = {(arm, period, dim) for arm, scopes in periods.items()
                for period in scopes for dim in DIMENSIONS}
    result["coverage"]["required_slots"] = len(expected)
    records = {}
    path = folder / FILE_NAME if folder else None
    if required and unresolved_scopes:
        blockers.append(f"management coverage: {len(unresolved_scopes)} summary observations lack explicit real-arm membership; no treatment invented")
    if path is not None and path.exists():
        result["active"] = True
        try:
            obj = json.loads(_asset(folder, FILE_NAME).read_text(encoding="utf-8-sig"))
            if not isinstance(obj, dict) or obj.get("format") != FORMAT or obj.get("semantic_contract_version") != 1:
                raise ValueError("unsupported management evidence format/version")
            if len(paper_ids) != 1 or obj.get("paper_id") not in paper_ids:
                raise ValueError("management evidence paper_id differs from core tables")
            if obj.get("coverage_status") not in {"complete", "source_pending"}:
                raise ValueError("management coverage_status must be complete or source_pending")
            rows = obj.get("records")
            if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
                raise ValueError("management records must be an array of objects")
            render = None
            for row in rows:
                arm, dimension = row.get("arm_id"), row.get("dimension")
                key = (arm, _period(row), dimension)
                if arm not in arms or dimension not in DIMENSIONS:
                    raise ValueError("management record has unknown arm or dimension")
                if key in records:
                    raise ValueError("duplicate management arm/period/dimension record")
                if key not in expected:
                    raise ValueError("management record period is absent from observed outcome periods")
                records[key] = row
                status = row.get("status")
                if status not in {"reported", "source_pending", "not_reported", "not_applicable"}:
                    raise ValueError("management fact status must describe source coverage")
                tag = f"management {arm}/{'/'.join(key[1])}/{dimension}"
                if status == "source_pending":
                    if not isinstance(row.get("reason"), str) or not row["reason"].strip():
                        raise ValueError("source_pending management fact requires reason")
                    if any(_known(row.get(f)) for f in ("value_reported", "normalized_value")):
                        blockers.append(tag + ": unresolved value must not masquerade as a reported fact")
                    blockers.append(tag + ": source_pending: " + row["reason"])
                    continue
                if render is None:
                    render = json.loads(_asset(folder, "source/render_manifest.json").read_text(encoding="utf-8-sig"))
                _evidence(folder, row.get("source"), render)
                if status in {"not_reported", "not_applicable"}:
                    if not isinstance(row.get("reason"), str) or not row["reason"].strip():
                        raise ValueError("not_reported/not_applicable management fact requires reason")
                    if any(_known(row.get(f)) for f in ("value_reported", "normalized_value")):
                        blockers.append(tag + ": absent/inapplicable value must remain empty")
                    continue
                if not _known(row.get("value_reported")):
                    blockers.append(tag + ": reported fact requires original value or operation description")
                if row.get("comparison_key") and not row.get("comparison_definition"):
                    blockers.append(tag + ": a source-reviewed comparison_key requires its explicit factual definition")
                if dimension in NUTRIENT_BASES:
                    basis = _basis(row.get("basis"))
                    if basis not in NUTRIENT_BASES[dimension]:
                        blockers.append(tag + ": nutrient identity/basis inconsistent; do not swap N/P/K columns")
                    label = _basis(row.get("source_label", ""))
                    if label and label in {"N", "P", "P2O5", "K", "K2O"} and label not in NUTRIENT_BASES[dimension]:
                        blockers.append(tag + ": source_label belongs to another nutrient column")
                    if not row.get("unit_reported"):
                        blockers.append(tag + ": fertilizer amount requires original unit and period basis")
                if "normalized_value" in row and _known(row["normalized_value"]):
                    original, factor, normalized = (_number(row.get(f)) for f in
                                                     ("value_reported", "conversion_factor", "normalized_value"))
                    if original is None or factor is None or factor <= 0 or normalized is None or original * factor != normalized:
                        blockers.append(tag + ": normalized input lacks an exact supported conversion calculation")
                    if not row.get("conversion_formula") or not row.get("normalized_basis") or not row.get("normalized_unit"):
                        blockers.append(tag + ": conversion requires formula, target basis and target unit")
                    if dimension in NUTRIENT_BASES and _basis(row.get("normalized_basis")) not in NUTRIENT_BASES[dimension]:
                        blockers.append(tag + ": normalized nutrient basis belongs to another nutrient")
                    source_basis, target_basis = _basis(row.get("basis")), _basis(row.get("normalized_basis"))
                    same_unit = _normal(row.get("unit_reported")) == _normal(row.get("normalized_unit"))
                    chemical = {("P2O5", "P"): Decimal("0.4364"),
                                ("K2O", "K"): Decimal("0.8301")}
                    if same_unit and source_basis == target_basis and factor != Decimal(1):
                        blockers.append(tag + ": identical basis and unit require conversion_factor=1")
                    if same_unit and (source_basis, target_basis) in chemical and factor is not None:
                        if abs(factor - chemical[(source_basis, target_basis)]) > Decimal("0.0001"):
                            blockers.append(tag + ": oxide-to-element conversion coefficient disagrees with chemical basis")
                    if same_unit and (target_basis, source_basis) in chemical and factor is not None:
                        if abs(factor * chemical[(target_basis, source_basis)] - 1) > Decimal("0.0003"):
                            blockers.append(tag + ": element-to-oxide conversion coefficient disagrees with chemical basis")
                    if source_basis == "PRODUCT" and (not _known(row.get("composition_fraction")) or not row.get("composition_source")):
                        blockers.append(tag + ": product-mass conversion requires reported composition fraction and source")
                core_field = row.get("core_field")
                if core_field:
                    if core_field not in CORE_FIELDS[dimension]:
                        blockers.append(tag + ": core_field belongs to another management dimension")
                    elif _known(arms[arm].get(core_field)):
                        compared = row.get("normalized_value", row.get("value_reported"))
                        if _value(compared) != _value(arms[arm][core_field]):
                            blockers.append(tag + ": linked core value differs from source-period management value")
                        if "_yr" in core_field and row.get("core_scope") != "annual_total":
                            blockers.append(tag + ": seasonal dose cannot certify an annual core total")
            missing = expected - set(records)
            result["coverage"].update(recorded_slots=len(records), missing_slots=len(missing))
            if missing:
                blockers.append(f"management evidence missing {len(missing)} arm/period/dimension slots; first-year values cannot cover unrecorded periods")
            if obj["coverage_status"] == "complete" and (missing or any(r.get("status") == "source_pending" for r in records.values())):
                blockers.append("management coverage cannot be complete while source periods/dimensions remain pending")
            if any(not period[0] for _, period, _ in expected):
                blockers.append("management observation year is unspecified; exact temporal coverage remains source pending")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(str(exc))
    elif required:
        result["coverage"]["missing_slots"] = len(expected)
        blockers.append("management_evidence.json missing; source-period management coverage remains pending")

    # Legacy folders are checked for explicit core contradictions. Free-prose
    # differences are unresolved candidates, not guessed semantic differences.
    for comp in data.get("comparisons", []):
        cid = comp.get("comparison_id", "unknown")
        first_comparison_blocker = len(blockers)
        treatment, control = comp.get("treatment_arm_id"), comp.get("control_arm_id")
        if treatment not in arms or control not in arms:
            continue
        known_differences, unknown = set(), set()
        for dimension, fields in CORE_FIELDS.items():
            for field in fields:
                left, right = arms[treatment].get(field), arms[control].get(field)
                if not _known(left) or not _known(right):
                    unknown.add(dimension)
                    continue
                if dimension in {"p_input", "k_input"}:
                    basis_field = "p_basis" if dimension == "p_input" else "k_basis"
                    a, b = _basis(arms[treatment].get(basis_field)), _basis(arms[control].get(basis_field))
                    if not a or not b or a != b:
                        unknown.add(dimension)
                        if a and b and a != b and comp.get("cointerventions_balanced") == "yes":
                            blockers.append(f"management {cid}: different {dimension} chemical bases cannot establish balanced input amounts")
                        continue
                if field == "planting_density" and _normal(arms[treatment].get("planting_density_unit")) != _normal(arms[control].get("planting_density_unit")):
                    unknown.add(dimension)
                    continue
                if _value(left) != _value(right):
                    categorical = {"tillage_category", "soil_inversion", "crop_establishment_method", "residue_management", "residue_placement", "crop_diversity_category", "fallow_present", "cover_crop_present"}
                    if field in NUMERIC_CORE or field in categorical:
                        known_differences.add(dimension)
                        result["observed_differences"].append({"comparison_id": cid, "dimension": dimension, "field": field, "treatment_value": left, "control_value": right, "basis": "core_explicit_fact"})
                    else:
                        unknown.add(dimension)
        common = periods.get(treatment, set()) & periods.get(control, set())
        union = periods.get(treatment, set()) | periods.get(control, set())
        if required and common != union:
            blockers.append(f"management {cid}: arm observation periods differ; unmatched periods remain source pending")
        if records:
            for dimension in DIMENSIONS:
                dimension_complete = bool(common)
                for period in common:
                    one, two = records.get((treatment, period, dimension)), records.get((control, period, dimension))
                    a = _record_identity(one) if one else None
                    b = _record_identity(two) if two else None
                    if a is None or b is None:
                        dimension_complete = False
                        continue
                    if len(a) == 4 and len(b) == 4 and a[1:3] != b[1:3]:
                        dimension_complete = False
                        continue
                    if len(a) == 4 and len(b) == 4 and a[0] != b[0] and "literal" in {a[3], b[3]}:
                        dimension_complete = False
                        continue  # Different free prose is not proof of different operations.
                    if a[:3] != b[:3]:
                        known_differences.add(dimension)
                        result["observed_differences"].append({"comparison_id": cid, "dimension": dimension, "period": dict(zip(PERIOD, period)), "treatment_value": one.get("value_reported"), "control_value": two.get("value_reported"), "basis": "source_period_record"})
                if dimension_complete:
                    unknown.discard(dimension)
                else:
                    unknown.add(dimension)
        changed = {COMPONENT[d] for d in known_differences}
        declared = {v.strip() for v in re.split(r"[+;,|]", str(comp.get("components_changed", ""))) if v.strip()}
        omitted = changed - declared
        if omitted:
            blockers.append(f"management {cid}: components_changed omits observed components {', '.join(sorted(omitted))}")
        contrast = comp.get("contrast_type")
        pure = {"tillage_only": "tillage", "residue_only": "residue", "diversity_only": "diversity"}.get(contrast)
        if pure and changed - {pure}:
            blockers.append(f"management {cid}: {contrast} contradicts observed changes {', '.join(sorted(changed - {pure}))}; retain mixed intervention facts")
        if comp.get("cointerventions_balanced") == "yes" and any(COMPONENT[d] in {"inputs", "other"} for d in known_differences):
            blockers.append(f"management {cid}: cointerventions_balanced=yes contradicts recorded input/establishment differences")
        if (required or records) and unknown:
            if pure:
                blockers.append(f"management {cid}: {contrast} not established while management dimensions remain unknown")
            if comp.get("cointerventions_balanced") == "yes" and any(COMPONENT[d] in {"inputs", "other"} for d in unknown):
                blockers.append(f"management {cid}: missing management information cannot establish cointerventions_balanced=yes")
        for dimension in sorted(unknown):
            result["unknown_dimensions"].append({"comparison_id": cid, "dimension": dimension, "status": "source_pending_or_not_reported"})
        result["comparison_blockers"][cid] = list(dict.fromkeys(blockers[first_comparison_blocker:]))
    result["errors"] = list(dict.fromkeys(errors))
    result["blockers"] = list(dict.fromkeys(blockers))
    result["analysis_policy_notes"] = ["Primary comparator eligibility, CA thresholds and analytical inclusion of mixed interventions remain later analysis decisions; factual extraction does not choose them."]
    return result
