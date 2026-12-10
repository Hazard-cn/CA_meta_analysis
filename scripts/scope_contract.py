"""Explicit extraction-scope accounting without changing the five core tables.

Scope declarations and quoted evidence make exclusions auditable; they never
prove source accuracy. In particular, a missing value, unclear unit or uncertain
identity is not an exclusion basis. Old deliveries without this contract remain
readable. New deliveries freeze scope_manifest.json before extraction and record
source-specific context decisions in a separate, reviewable sidecar.
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import re


SCOPE_CONTRACT_VERSION = "1"
SCOPE_FORMAT = "ca_outcome_scope_1"
SOURCE_SCOPE_FORMAT = "ca_source_scope_decisions_1"
CANONICAL_FAMILIES = ("Yield", "SOC", "SWC", "MBC", "CE/SCE/CO2", "Cost", "WUE", "NUE", "Runoff")
_ALIASES = {x.casefold(): x for x in CANONICAL_FAMILIES}
_ALIASES.update({x.casefold(): "CE/SCE/CO2" for x in ("CE/SCE", "CE", "SCE", "CO2")})
_ALIASES.update({"生产总cost": "Cost", "total production cost": "Cost"})

# Context must be supported by the quote itself, not by an arbitrary reason.
# This controlled vocabulary is an accounting gate, not a language inference
# engine. A genuine source using other wording stays pending for review.
_BASIS_SIGNALS = {
    "baseline": r"\b(?:baseline|initial(?:ly)?|pre[ -]?treatment|before (?:the )?(?:(?:start|beginning) of (?:the )?)?(?:experiment|treatment)|at (?:the )?(?:start|beginning))\b|初始|处理前|试验前|基线",
    "historical_secondary": r"\b(?:previous|earlier|historical|cited|et\s+al\.?|reported\s+by)\b|前人|既往|引用|文献",
    "simulated": r"\b(?:simulat\w*|model(?:led|ed)?\s+(?:output|yield|result|scenario)|scenario)\b|模拟|情景",
    "model_parameter": r"\b(?:model|parameter\w*|cropsyst|dssat|apsim|atmospheric)\b|模型|参数|大气",
    "regional_background": r"\b(?:region\w*|district\w*|statewide|nation\w*|province|potential\s+yield)\b|区域|地区|省域|全国|产量潜力",
    "observational_excluded": r"\b(?:survey\w*|observational|farmer\w*|farm\s+household\w*)\b|调查|农户|观察性",
    "environmental_context": r"\b(?:rainfall|precipitation|temperature|weather|solar|pan\s+evaporation)\b|气象|降雨|降水|气温|蒸发皿",
    "supporting_input": r"\b(?:irrigation|fertili[sz]er|water\s+input|seed\s+rate|planting\s+rate)\b|灌溉|施肥|投入|播种量",
    "comparison_statistic": r"\b(?:LSD|least\s+significant\s+difference|p[ -]?value|RMSE|t[ -]?test|coefficient\s+of\s+determination)\b|最小显著差|检验统计量",
}
EXCLUSION_BASES = frozenset(_BASIS_SIGNALS) | {"non_target_outcome"}
_OPAQUE_FAMILY = re.compile(r"^(?:other|others|unknown|unclear|unspecified|non[ _-]?target(?:[ _-]?outcomes?)?|out[ _-]?of[ _-]?scope|miscellaneous|results?|data|n/?a|未定|未知|其他|范围外)$", re.I)
# These are explicitly distinct outcomes, not synonyms for total production
# cost or harvested grain/system yield. Do not use arbitrary prefix matches.
_DISTINCT_LABELS = {"cost components", "cost component", "yield components", "yield component",
                    "yield stability", "stover yield", "straw yield", "residue yield",
                    "aboveground biomass", "crop establishment"}
_COST_COMPONENT_LABELS = {"cost components", "cost component", "input cost", "input costs",
                          "labor cost", "labour cost", "machinery cost", "fertilizer cost", "seed cost"}
# Only explicit measurement labels may use family-based exclusion without a
# source decision. Unknown spellings are not evidence that an outcome differs
# from the selected endpoints. This list is deliberately exact, not a broad
# prefix or fuzzy match (e.g. Cost_components is not total production Cost).
_KNOWN_NON_TARGET_FAMILIES = _DISTINCT_LABELS | {
    "weather", "rainfall", "precipitation", "air temperature", "temperature",
    "solar radiation", "pan evaporation", "cumulative pan evaporation and rainfall",
    "weather: cumulative pan evaporation and rainfall", "residue cover", "plant establishment",
    "bulk density", "penetration resistance", "cumulative infiltration", "infiltration rate",
    "aggregate stability", "mean weight diameter", "harvest index", "phenology",
    "gross and net returns", "gross returns", "net returns", "profit", "revenue",
    "irrigation rainfall total water input", "water inputs gross net returns",
    "irrigation", "irrigation water", "water input", "water inputs", "evapotranspiration",
    "ph", "ec", "nh4 n", "no3 n", "comparison statistics", "model evaluation statistics",
}
_TARGET_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?:yield|soc|swc|mbc|ce|sce|co2|cost|wue|nue|runoff)(?![A-Za-z0-9])", re.I)
_TARGET_PHRASES = {
    "SOC": r"\bsoil organic carbon\b|土壤有机碳",
    "SWC": r"\bsoil (?:water content|moisture)\b|土壤含水量|土壤水分",
    "MBC": r"\bmicrobial biomass carbon\b|微生物量碳",
    "CE/SCE/CO2": r"\b(?:carbon emissions?|soil carbon emissions?|carbon dioxide emissions?)\b|CO₂|碳排放",
    "WUE": r"\b(?:water use efficiency|water productivity)\b|水分利用效率|水分生产率",
    "NUE": r"\bnitrogen use efficiency\b|氮肥利用效率|氮利用效率",
    "Yield": r"产量",
    "Cost": r"生产成本|总成本",
    "Runoff": r"地表径流",
}


def canonicalize_families(families):
    """Return distinct canonical family labels in caller order; reject typos.

    An empty iterable means unrestricted/full scope. A string is one family,
    not a character iterable; use a list for multiple families.
    """
    if isinstance(families, str):
        families = [families]
    if families is None or not isinstance(families, (list, tuple, set, frozenset)):
        raise ValueError("outcome_families must be a family name or an iterable of family names")
    result = []
    for family in families:
        if not isinstance(family, str) or family.strip().casefold() not in _ALIASES:
            raise ValueError(f"unknown outcome family: {family!r}")
        canonical = _ALIASES[family.strip().casefold()]
        if canonical not in result:
            result.append(canonical)
    return result


def inventory_families(label, *, include_cost_components=False):
    """Recognize target tokens inside source labels; never use notes as labels.

    E.g. historical_secondary_yield and SOC baseline still contain a target,
    whereas Cost_components is a separately defined non-target outcome.
    """
    text = str(label or "").strip()
    if text.casefold() in _ALIASES:
        return set(canonicalize_families(text))
    normalized = re.sub(r"[_-]+", " ", text).strip().casefold()
    if include_cost_components and normalized in _COST_COMPONENT_LABELS:
        return {"Cost"}
    if normalized in _DISTINCT_LABELS:
        return set()
    detected = {_ALIASES[m.group().casefold()] for m in _TARGET_TOKEN.finditer(text)}
    detected.update(family for family, pattern in _TARGET_PHRASES.items()
                    if re.search(pattern, normalized, re.I))
    return detected


def _known_non_target(label):
    normalized = re.sub(r"\s+", " ", re.sub(r"[_-]+", " ", str(label or "").strip())).casefold()
    parts = [part.strip() for part in re.split(r"[;；]", normalized)]
    return bool(parts) and all(part in _KNOWN_NON_TARGET_FAMILIES for part in parts)


def _requires_scope_release(record):
    version = re.match(r"^v?([0-9]+)\.([0-9]+)(?:\.|$)", str(record.get("release_version", "")), re.I)
    return version is not None and tuple(map(int, version.groups())) >= (2, 6)


def _read_json(path, errors, *, required=False):
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError("expected JSON object")
        return value
    except (OSError, ValueError) as exc:
        errors.append(f"scope contract {path.name}: unreadable JSON object ({exc})")
        return None


def _read_inventory(folder, errors):
    path = folder / "source_inventory.csv"
    if not path.is_file():
        return []
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    except (OSError, ValueError, csv.Error) as exc:
        errors.append(f"scope contract source_inventory.csv: {exc}")
        return []


def _image_exists(folder, relative):
    if not isinstance(relative, str) or not relative.strip():
        return False
    try:
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts:
            return False
        resolved = (folder / path).resolve()
        resolved.relative_to(folder.resolve())
        return resolved.is_file()
    except (OSError, ValueError):
        return False


def validate_scope_contract(paper_dir):
    """Return {errors: [...], blockers: [...]} without mutating any file.

    A scope_contract_version='1' or release >=2.6 in review/task/batch metadata
    requires both sidecars. Existing sidecars are validated even without a
    marker. A new release cannot remove its marker to invoke legacy behavior.
    Existing
    task/batch frozen declarations are compared, including batch SHA-256.
    Scope never grants analysis readiness or source-accuracy verification.
    """
    folder = Path(paper_dir)
    result = {"errors": [], "blockers": []}
    errors, blockers = result["errors"], result["blockers"]
    metadata = []
    for name in ("paper_review.json", "task_paths.json", "actual_task_paths.json"):
        record = _read_json(folder / name, errors)
        if record is not None:
            metadata.append((name, record))
    batch = _read_json(folder.parent / "batch_preparation.json", errors)
    batch_row = None
    if batch is not None:
        batch_papers = batch.get("papers", [])
        if not isinstance(batch_papers, list):
            errors.append("scope contract: batch_preparation.papers must be an array")
            batch_papers = []
        candidates = [r for r in batch_papers if isinstance(r, dict)
                      and r.get("paper_id") == folder.name]
        if len(candidates) > 1:
            errors.append("scope contract: duplicate paper in batch_preparation.json")
        elif candidates:
            batch_row = candidates[0]
            metadata.extend((("batch_preparation.json", batch), ("batch paper", batch_row)))
    required = any(str(record.get("scope_contract_version", "")) == SCOPE_CONTRACT_VERSION
                   or _requires_scope_release(record)
                   for _, record in metadata)
    manifest_path = folder / "scope_manifest.json"
    decisions_path = folder / "source_scope_decisions.json"
    if not required and not manifest_path.exists() and not decisions_path.exists():
        return result
    if required:
        for name, record in metadata:
            if (_requires_scope_release(record) or name == "paper_review.json") and record.get("scope_contract_version") != SCOPE_CONTRACT_VERSION:
                errors.append(f"scope contract {name}: new delivery requires scope_contract_version='1'; removing or downgrading the marker is forbidden")
    manifest = _read_json(manifest_path, errors)
    if manifest is None:
        blockers.append("scope_manifest.json: explicit extraction scope required")
        return result
    if manifest.get("format") != SCOPE_FORMAT:
        errors.append("scope_manifest.json: format must be ca_outcome_scope_1")
    mode = manifest.get("mode")
    if not isinstance(mode, str) or mode not in {"listed", "full"}:
        errors.append("scope_manifest.json: mode must be listed or full")
    raw_families = manifest.get("outcome_families")
    families = []
    if not isinstance(raw_families, list):
        errors.append("scope_manifest.json: outcome_families must be a JSON array")
    else:
        try:
            families = canonicalize_families(raw_families)
            if len(families) != len(raw_families):
                errors.append("scope_manifest.json: duplicate outcome family or alias")
        except ValueError as exc:
            errors.append(f"scope_manifest.json: {exc}")
    if mode == "listed" and not families:
        errors.append("scope_manifest.json: listed scope needs at least one outcome family")
    if mode == "full" and raw_families:
        errors.append("scope_manifest.json: full scope must use an empty family list; it does not restrict families")
    if manifest.get("result_basis") != "current_observed":
        errors.append("scope_manifest.json: result_basis must be current_observed")
    if type(manifest.get("include_observational")) is not bool:
        errors.append("scope_manifest.json: include_observational must be an explicit boolean")
    for field in ("source_accuracy_verified", "analysis_ready"):
        if manifest.get(field) is not False:
            errors.append(f"scope_manifest.json: {field} must remain false")
    for name, record in metadata:
        if "outcome_scope" in record and record["outcome_scope"] != manifest:
            errors.append(f"scope_manifest.json: differs from frozen {name}.outcome_scope")
        if "include_observational" in record and record["include_observational"] is not manifest.get("include_observational"):
            errors.append(f"scope_manifest.json: observational scope differs from {name}")
    if batch_row is not None and batch_row.get("scope_contract_version") == SCOPE_CONTRACT_VERSION:
        digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        if batch_row.get("scope_manifest_sha256") != digest:
            errors.append("scope_manifest.json: SHA-256 differs from frozen batch preparation")

    decisions_file = _read_json(decisions_path, errors)
    decisions = []
    if decisions_file is None:
        if required:
            blockers.append("source_scope_decisions.json: required; use an empty decisions array if no context exclusion needs review")
    elif decisions_file.get("format") != SOURCE_SCOPE_FORMAT or not isinstance(decisions_file.get("decisions"), list):
        errors.append("source_scope_decisions.json: expected ca_source_scope_decisions_1 and decisions array")
    else:
        decisions = decisions_file["decisions"]
    inventory = _read_inventory(folder, errors)
    # A frozen abstract explicitly mentioning input costs activates collection
    # of their reported components. Merely naming Cost in a legacy scope does
    # not silently widen that historical contract, and a changed abstract
    # decision cannot authorize an exclusion or a scope change.
    include_cost_components = False
    if (folder / "abstract_scope_decision.json").is_file():
        from abstract_scope import validate_abstract_output
        abstract = validate_abstract_output(folder)
        if abstract.get("active") and not abstract.get("errors"):
            decision = _read_json(folder / "abstract_scope_decision.json", errors)
            include_cost_components = any(
                target.get("family") == "Cost"
                and re.search(r"\b(?:input\s+costs?|cost\s+components?)\b", str(target.get("source_term", "")), re.I)
                for target in (decision or {}).get("targets", []) if isinstance(target, dict))

    def detect(label):
        return inventory_families(label, include_cost_components=include_cost_components)
    by_id = {}
    for row in inventory:
        sid = row.get("source_id", "")
        if not sid or sid in by_id:
            errors.append(f"scope contract: blank or duplicate source_id {sid!r}")
        by_id[sid] = row
    decisions_by_id = {}
    for decision in decisions:
        if not isinstance(decision, dict):
            errors.append("source_scope_decisions.json: each decision must be an object")
            continue
        sid = decision.get("source_id")
        label = f"source scope {sid}"
        if not isinstance(sid, str) or sid not in by_id or sid in decisions_by_id:
            errors.append(f"{label}: blank, unknown or duplicate source_id")
            continue
        decisions_by_id[sid] = decision
        row = by_id[sid]
        if row.get("in_scope") != "no" or row.get("coverage_status") != "out_of_scope":
            errors.append(f"{label}: exclusion decision cannot refer to an active/incomplete source")
        basis = decision.get("exclusion_basis")
        if not isinstance(basis, str) or basis not in EXCLUSION_BASES:
            errors.append(f"{label}: unknown exclusion_basis; missing values/units/identity are not scope exclusions")
        elif basis == "observational_excluded" and manifest.get("include_observational") is not False:
            errors.append(f"{label}: observational sources are included by the frozen scope")
        try:
            declared = decision.get("outcome_families")
            if not isinstance(declared, list):
                raise ValueError("decision outcome_families must be an array")
            decision_families = set(canonicalize_families(declared))
            detected = detect(row.get("outcome_family"))
            if decision_families != detected:
                errors.append(f"{label}: decision outcome_families must match the target tokens in the inventory label")
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
        for field in ("source_pdf_page", "evidence_image"):
            if not str(decision.get(field, "")).strip() or str(decision.get(field)) != str(row.get(field)):
                errors.append(f"{label}: {field} must match the source inventory")
        if not _image_exists(folder, decision.get("evidence_image")):
            errors.append(f"{label}: evidence_image must be an existing local paper file")
        if decision.get("review_status") != "reviewed" or not str(decision.get("reviewer", "")).strip():
            blockers.append(f"{label}: exclusion needs reviewed source evidence and the actual reviewer")
        if not str(decision.get("source_locator", "")).strip():
            blockers.append(f"{label}: precise source_locator required")
        quote = decision.get("source_quote")
        if not isinstance(quote, str) or not quote.strip():
            blockers.append(f"{label}: source_quote supporting the exclusion basis required")
        elif basis == "non_target_outcome":
            if mode != "listed":
                blockers.append(f"{label}: full scope cannot exclude by target family; use a substantive source-context basis")
            if detect(row.get("outcome_family")):
                errors.append(f"{label}: recognized target families cannot be relabelled non_target_outcome")
            measurement = decision.get("source_measurement")
            if (not isinstance(measurement, str) or len(measurement.strip()) < 2
                    or not any(char.isalpha() for char in measurement)):
                blockers.append(f"{label}: non-target judgment needs the actual source_measurement name")
            else:
                normalized_measurement = re.sub(r"\s+", " ", measurement.strip()).casefold()
                normalized_quote = re.sub(r"\s+", " ", quote.strip()).casefold()
                if normalized_measurement not in normalized_quote:
                    blockers.append(f"{label}: source_measurement must occur in the source_quote; no inferred replacement label")
            if not str(decision.get("scope_comparison", "")).strip():
                blockers.append(f"{label}: explicit comparison with the frozen selected outcomes required")
        elif isinstance(basis, str) and basis in _BASIS_SIGNALS:
            if not re.search(_BASIS_SIGNALS[basis], quote, re.I):
                blockers.append(f"{label}: source_quote lacks a supported explicit {basis} context; keep pending")
            if basis == "historical_secondary" and not re.search(r"\b(?:19|20)[0-9]{2}[a-z]?\b", quote):
                blockers.append(f"{label}: historical/secondary quote must include its cited source year")
        if row.get("review_status") != "reviewed":
            blockers.append(f"{label}: inventory exclusion is not reviewed")

    selected = set(families)
    for row in inventory:
        sid, label = row.get("source_id", ""), row.get("outcome_family", "")
        detected = detect(label)
        if not label.strip() or _OPAQUE_FAMILY.fullmatch(label.strip()):
            blockers.append(f"source scope {sid}: outcome_family must identify an actual measurement, not an opaque exclusion label")
        if row.get("in_scope") == "yes":
            if mode == "listed" and (not detected or not detected.issubset(selected)):
                blockers.append(f"source scope {sid}: active source family is not wholly inside the frozen listed scope")
        elif row.get("in_scope") == "no":
            if row.get("coverage_status") != "out_of_scope" or not str(row.get("notes", "")).strip():
                blockers.append(f"source scope {sid}: excluded source requires out_of_scope and a source-specific explanation")
            needs_context = (mode == "full" or bool(detected & selected)
                             or (not detected and not _known_non_target(label)))
            if needs_context and sid not in decisions_by_id:
                blockers.append(f"source scope {sid}: target/full-scope or unrecognized source cannot be excluded without a reviewed source_scope_decisions context record")
            if row.get("arm_observation_ids", "").strip():
                errors.append(f"source scope {sid}: excluded source cannot retain active core observation links")
        else:
            errors.append(f"source scope {sid}: in_scope must be yes/no")
    return result
