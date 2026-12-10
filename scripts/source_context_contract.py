"""Source names and explicit semantic contradictions; never certify PDF truth.

These checks retain unresolved source questions. They do not choose analysis
inclusion, infer missing observations, or equate an internal ID with an author label.
"""
from __future__ import annotations
import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from pathlib import Path
from source_definition_contract import _asset

FILE_NAME = "source_context_evidence.json"
FORMAT = "ca_source_context_evidence_1"
DESIGNS = {"station_field_experiment", "farmer_managed_intervention", "farmer_observation", "other", "unclear"}

def normal(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split())

def contains_token(text, token):
    return bool(re.search(r"(?<![\w])" + re.escape(token) + r"(?![\w])", text, flags=re.IGNORECASE))

def semantic_contract_required(review, task_metadata=()):
    for record in (review, *task_metadata):
        if str(record.get("semantic_contract_version", "")) == "1":
            return True
        parts = str(record.get("release_version", "")).split(".")
        if len(parts) >= 2 and all(p.isdigit() for p in parts[:2]) and tuple(map(int, parts[:2])) >= (2, 8):
            return True
    return False

def evidence_quotes(folder, evidence, paper):
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("source evidence array missing")
    manifest = json.loads(_asset(folder, "source/render_manifest.json").read_text(encoding="utf-8-sig"))
    if manifest.get("pdf_sha256") != paper.get("source_pdf_sha256"):
        raise ValueError("render PDF fingerprint differs from paper")
    quotes = []
    for item in evidence:
        if not isinstance(item, dict) or type(item.get("physical_page")) is not int:
            raise ValueError("source evidence needs an integer physical page")
        if not item.get("source_quote") or not item.get("locator"):
            raise ValueError("source evidence quote/locator missing")
        if item.get("source_pdf_sha256") != paper.get("source_pdf_sha256"):
            raise ValueError("source evidence PDF fingerprint differs")
        matches = [p for p in manifest.get("pages", []) if p.get("page") == item["physical_page"]]
        if len(matches) != 1:
            raise ValueError("source page absent or duplicated in render manifest")
        image = _asset(folder, item.get("page_image"))
        if image != _asset(folder, "source/" + matches[0]["image"]):
            raise ValueError("source image does not match physical page")
        sha = hashlib.sha256(image.read_bytes()).hexdigest()
        if sha != item.get("page_image_sha256") or matches[0].get("image_sha256", sha) != sha:
            raise ValueError("source image fingerprint changed")
        quotes.append(normal(item["source_quote"]))
    return quotes

def validate_source_context(folder, data, required=False):
    result = {"errors": [], "blockers": [], "names_reviewed": [], "designs_reviewed": [],
              "organic_only_observation_ids": [],
              "source_accuracy_verified": False, "analysis_ready": False}
    errors, blockers = result["errors"], result["blockers"]
    folder = Path(folder).resolve()
    arms = {r.get("arm_id"): r for r in data.get("treatment_arms", [])}
    experiments = {r.get("experiment_id"): r for r in data.get("experiments", [])}
    papers = data.get("papers", [])
    paper = papers[0] if len(papers) == 1 else {}
    if len(arms) != len(data.get("treatment_arms", [])) or len(experiments) != len(data.get("experiments", [])):
        errors.append("duplicate core arm/experiment ID prevents source identity verification")
    # An internal namespace is never affirmative source evidence, even for legacy input.
    for aid, arm in arms.items():
        label = normal(arm.get("arm_label_reported"))
        if re.fullmatch(r"A\d{4}[-_].+", label):
            blockers.append(f"{aid}: internal namespace used as reported treatment name; source name required")
    path = folder / FILE_NAME
    obj = {}
    if path.exists():
        try:
            obj = json.loads(_asset(folder, FILE_NAME).read_text(encoding="utf-8-sig"))
            if not isinstance(obj, dict) or obj.get("format") != FORMAT or obj.get("paper_id") != paper.get("paper_id"):
                raise ValueError("source context format/paper_id mismatch")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"{FILE_NAME}: {exc}")
            return result
    elif required:
        blockers.append(f"{FILE_NAME}: required source identity and design evidence missing")
    for collection, key, core in (("arm_names", "arm_id", arms), ("study_designs", "experiment_id", experiments)):
        rows = obj.get(collection, [])
        if not isinstance(rows, list):
            errors.append(f"{FILE_NAME}.{collection}: expected array")
            continue
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or row.get(key) not in core or row.get(key) in seen:
                errors.append(f"{collection}: unknown or duplicate record ID")
                continue
            rid = row[key]; seen.add(rid)
            status = row.get("status")
            if collection == "arm_names" and row.get("label_value") != core[rid].get("arm_label_reported", ""):
                errors.append(f"{rid}: source name binding differs from current core label")
                continue
            if status == "source_pending":
                if not normal(row.get("reason")):
                    errors.append(f"{rid}: source_pending requires a concrete reason")
                blockers.append(f"{rid}: {collection} source pending: {row.get('reason', '')}")
                continue
            if status not in {"source_resolved_as_reported", "source_components"} or not normal(row.get("reviewer")):
                blockers.append(f"{rid}: {collection} requires an actual source reviewer and status")
                continue
            try:
                quotes = evidence_quotes(folder, row.get("evidence"), paper)
                if collection == "arm_names":
                    if status == "source_components":
                        components = row.get("components")
                        if row.get("display_label_is_constructed") is not True or not isinstance(components, list) or not components:
                            raise ValueError("constructed label requires declared source components")
                        tokens = [normal(c.get("reported_token")) for c in components if isinstance(c, dict) and normal(c.get("role"))]
                        if len(tokens) != len(components) or any(not t for t in tokens):
                            raise ValueError("each component requires original token and role")
                        if any(not contains_token(normal(row["label_value"]), t) for t in tokens):
                            raise ValueError("constructed display label must preserve each declared source token")
                    else:
                        token = normal(row.get("reported_name"))
                        if not token or token != normal(row["label_value"]):
                            raise ValueError("reported name differs from source label; declare constructed components instead")
                        tokens = [token]
                    if any(not any(contains_token(q, t) for q in quotes) for t in tokens):
                        raise ValueError("reported name/component not present in source quotation")
                    result["names_reviewed"].append(rid)
                else:
                    if row.get("design") not in DESIGNS:
                        raise ValueError("invalid study design subtype")
                    if any(not normal(row.get(f)) for f in ("allocation", "management_actor", "setting")):
                        raise ValueError("design requires source account of allocation, management actor and setting")
                    if row["design"] == "unclear" or any(normal(row.get(f)).casefold() in {"unknown", "unclear", "not_reported", "pending", "n/a", "na"} for f in ("allocation", "management_actor", "setting")):
                        blockers.append(f"{rid}: study design remains unclear")
                    else:
                        result["designs_reviewed"].append(rid)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                errors.append(f"{rid}: {exc}")
        if required:
            for rid in sorted(set(core) - seen):
                blockers.append(f"{rid}: {collection} source evidence missing")
    observations = {r.get("arm_observation_id"): r for r in data.get("arm_observations", [])}
    definitions = obj.get("carbon_definitions", [])
    if not isinstance(definitions, list):
        errors.append("carbon_definitions: expected array")
        return result
    seen = set()
    for entry in definitions:
        try:
            rid = entry["arm_observation_id"]
            if rid not in observations or rid in seen:
                raise ValueError("carbon definition unknown or duplicate observation")
            seen.add(rid)
            row = observations[rid]
            for field in ("outcome_name_reported", "value_raw", "unit_reported", "source_pdf_page", "table_figure_id", "source_row_or_text", "measurement_method"):
                if entry.get(field) != row.get(field, ""):
                    raise ValueError(f"carbon definition binding differs: {field}")
            if entry.get("status") == "source_pending":
                blockers.append(f"{rid}: carbon definition source pending: {entry.get('reason', '')}")
                if not normal(entry.get("reason")):
                    raise ValueError("carbon pending reason missing")
                continue
            if entry.get("status") != "source_resolved_as_reported" or not entry.get("reviewer"):
                raise ValueError("carbon definition requires a source reviewer")
            evidence_quotes(folder, entry.get("evidence"), paper)
            if entry.get("measurement_object") == "soil_organic_carbon" and entry.get("inorganic_carbon_excluded") is True and normal(entry.get("exclusion_basis_reported")):
                result["organic_only_observation_ids"].append(rid)
            else:
                blockers.append(f"{rid}: source evidence has not established organic-only carbon")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors.append(f"carbon definition: {exc}")
    return result

def validate_semantic_conflicts(data, sidecars, organic_only_ids=()):
    """Flag explicit contradictions only; never fill a source-derived value."""
    blockers = []
    evidence = {r.get("arm_observation_id"): r for r in sidecars.get("observation_evidence", [])}
    types = {r.get("arm_observation_id"): r for r in sidecars.get("observation_result_types", [])}
    metadata = {(r.get("table"), r.get("record_id"), r.get("field")): r for r in sidecars.get("metadata_evidence", [])}
    for row in data.get("arm_observations", []):
        rid = row.get("arm_observation_id", "?")
        name = normal(row.get("outcome_name_reported")).casefold()
        standard = normal(row.get("outcome_name_standard")).casefold()
        unit = normal(row.get("unit_reported")).casefold()
        ev, typ = evidence.get(rid, {}), types.get(rid, {})
        if rid not in organic_only_ids and re.search(r"\btotal (?:soil )?(?:carbon|c)\b", name) and not re.search(r"\borganic\b", name) and (row.get("outcome_id") in {"SC01", "SC02"} or "organic_carbon" in standard or standard in {"soc_stock", "soc_concentration"}):
            blockers.append(f"{rid}: total carbon cannot claim SOC without source confirmation of organic-only measurement; retain source definition pending")
        if "mineral" in name and ("rate" in standard or row.get("outcome_metric") == "rate") and not re.search(r"(?:day|hour|year|yr|hr|week|month|d|h)(?:\s*[-−]?1|\s*\^[-−]1)|(?:/\s*|\bper\s+)(?:day|hour|year|week|month|yr|hr|d|h)\b", unit):
            blockers.append(f"{rid}: mineralization labelled rate but reported unit lacks time denominator; quantity basis needs source review")
        basis = normal(str(ev.get("measurement_basis", "")) + " " + row.get("depth_basis", "")).casefold().replace("_", " ")
        method = normal(typ.get("measurement_method", "") + " " + row.get("measurement_method", "")).casefold().replace("_", " ")
        if "fixed depth" in basis and ("equivalent soil mass" in method or re.search(r"\besm\b", method)):
            blockers.append(f"{rid}: fixed-depth basis conflicts with equivalent-soil-mass method")
        if row.get("uncertainty_type", "").upper() == "LSD" and (row.get("sd_derived") or row.get("uncertainty_value")):
            blockers.append(f"{rid}: LSD is a comparison statistic and cannot populate arm SD/SE")
        season = normal(row.get("season_label")).casefold()
        if re.search(r"\byears? after\b|\bmonths? after\b", season):
            blockers.append(f"{rid}: elapsed time placed in season label; preserve separate timing basis")
    textures = {"sand", "loamy sand", "sandy loam", "loam", "silt loam", "silt", "sandy clay loam", "clay loam", "silty clay loam", "sandy clay", "silty clay", "clay"}
    for row in data.get("experiments", []):
        value = normal(row.get("soil_classification_reported")).casefold()
        if value in textures:
            blockers.append(f"{row.get('experiment_id')}: soil texture stored as soil taxonomy; retain original texture separately")
    for row in data.get("treatment_arms", []):
        rid = row.get("arm_id")
        tillage = normal(row.get("tillage_name_reported")).casefold()
        try:
            depth_zero = Decimal(row.get("tillage_depth_cm", "")) == 0
        except (InvalidOperation, ValueError, TypeError):
            depth_zero = False
        for field, condition in (("tillage_depth_cm", depth_zero), ("soil_inversion", row.get("soil_inversion") == "no" and re.search(r"non[- ]?pudd", tillage))):
            if condition:
                item = metadata.get(("treatment_arms", rid, field), {})
                # A label alone cannot establish an exact depth or inversion.
                reported = normal(item.get("reported_value")).casefold()
                label_only = re.fullmatch(r"(?:nt|no[- ]?till(?:age)?|zero[- ]?till(?:age)?|non[- ]?puddled)(?:\s*\(nt\))?", reported)
                if not item or label_only or (reported == tillage and not re.search(r"\d", reported)):
                    blockers.append(f"{rid}: {field} requires actual operation evidence, not a treatment-name inference")
    return {"errors": [], "blockers": blockers, "source_accuracy_verified": False}
