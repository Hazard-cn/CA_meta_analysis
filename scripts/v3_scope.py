"""v3 analysis scope: outcome family/tier classification and rule-based mapping.

Deterministic and local. Rules come from config/analysis_scope.json and
codebook/outcome_mapping_rules.csv. A model-supplied outcome_id is never
overwritten; rules only fill blanks with explicit, versioned synonyms, and
conditional concepts (Total C, SOM) are never auto-mapped.
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
CONFIG_PATH = PACKAGE / "config" / "analysis_scope.json"
RULES_PATH = PACKAGE / "codebook" / "outcome_mapping_rules.csv"
ONTOLOGY_PATH = PACKAGE / "codebook" / "outcome_ontology.csv"


@lru_cache(maxsize=4)
def load_config(path: str | None = None) -> dict:
    data = json.loads(Path(path or CONFIG_PATH).read_text(encoding="utf-8-sig"))
    if data.get("format") != "ca_analysis_scope_v3":
        raise ValueError("analysis scope config must use format ca_analysis_scope_v3")
    return data


@dataclass(frozen=True)
class MappingRule:
    rule_id: str
    include: re.Pattern
    exclude: re.Pattern | None
    unit: re.Pattern | None
    metrics: tuple[str, ...]
    outcome_id: str
    condition: str
    note: str


@lru_cache(maxsize=4)
def load_rules(path: str | None = None) -> tuple[MappingRule, ...]:
    rules = []
    with Path(path or RULES_PATH).open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            flags = re.IGNORECASE
            rules.append(MappingRule(
                rule_id=row["rule_id"],
                include=re.compile(row["include_regex"], flags),
                exclude=re.compile(row["exclude_regex"], flags) if row.get("exclude_regex") else None,
                unit=re.compile(row["unit_regex"], flags) if row.get("unit_regex") else None,
                metrics=tuple(m for m in (row.get("metric_in") or "").split("|") if m),
                outcome_id=row.get("outcome_id", ""),
                condition=row.get("condition", "auto"),
                note=row.get("note", ""),
            ))
    return tuple(rules)


@lru_cache(maxsize=4)
def load_ontology(path: str | None = None) -> dict[str, dict]:
    with Path(path or ONTOLOGY_PATH).open(encoding="utf-8-sig", newline="") as handle:
        return {row["outcome_id"]: row for row in csv.DictReader(handle)}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("₂", "2").replace("−", "-")).strip()


def outcome_to_family(outcome_id: str, config: dict | None = None) -> tuple[str, str]:
    """Return (family, tier) for a mapped outcome id; ('', '') if not targeted."""
    config = config or load_config()
    for family, spec in config["families"].items():
        if outcome_id in spec["outcome_ids"]:
            return family, spec["tier"]
    for name, spec in config.get("auxiliary_fields", {}).items():
        if outcome_id in spec.get("outcome_ids", []):
            return name, "auxiliary"
    return "", ""


def keyword_family(name: str, config: dict | None = None) -> tuple[str, str]:
    """Keyword fallback used only to decide scope of an unmapped record."""
    config = config or load_config()
    text = _norm(name).casefold()
    for family, spec in config["families"].items():
        if any(k in text for k in spec.get("exclude_keywords", [])):
            continue
        if any(re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", text) for k in spec["keywords"]):
            return family, spec["tier"]
    for aux, spec in config.get("auxiliary_fields", {}).items():
        if any(k in text for k in spec.get("keywords", [])):
            return aux, "auxiliary"
    return "", ""


def apply_rules(row: dict, rules: tuple[MappingRule, ...] | None = None) -> dict:
    """Propose a mapping for one arm_observations row.

    Returns {outcome_id, rule_id, condition, note, source} where source is
    'model' (kept), 'rule' (filled), 'conditional' (needs source evidence)
    or '' (no rule).
    """
    rules = rules or load_rules()
    existing = (row.get("outcome_id") or "").strip()
    if existing:
        return {"outcome_id": existing, "rule_id": "", "condition": "", "note": "model mapping kept", "source": "model"}
    name = _norm(row.get("outcome_name_reported", ""))
    metric = (row.get("outcome_metric") or "").strip()
    unit = row.get("unit_reported", "") or ""
    for rule in rules:
        if not rule.include.search(name):
            continue
        if rule.exclude and rule.exclude.search(name):
            continue
        if rule.unit and not rule.unit.search(unit):
            continue
        if rule.condition != "auto":
            return {"outcome_id": "", "rule_id": rule.rule_id, "condition": rule.condition, "note": rule.note, "source": "conditional"}
        if rule.metrics and metric not in rule.metrics:
            continue
        return {"outcome_id": rule.outcome_id, "rule_id": rule.rule_id, "condition": "auto", "note": rule.note, "source": "rule"}
    return {"outcome_id": "", "rule_id": "", "condition": "", "note": "", "source": ""}


def classify(row: dict, config: dict | None = None, rules=None) -> dict:
    """Mapping + family/tier for one observation row."""
    config = config or load_config()
    mapping = apply_rules(row, rules)
    family, tier = outcome_to_family(mapping["outcome_id"], config) if mapping["outcome_id"] else ("", "")
    if not family:
        family, tier = keyword_family(row.get("outcome_name_reported", ""), config)
        if family and mapping["outcome_id"]:
            # A mapped id outside targets wins over a loose keyword hit.
            family, tier = "", ""
    scope = "in_scope" if tier in ("main", "secondary") else "auxiliary" if tier == "auxiliary" else "registry"
    return {**mapping, "family": family, "tier": tier or "registry", "scope": scope}


def metric_allowed(family: str, metric: str, config: dict | None = None) -> bool:
    config = config or load_config()
    spec = config["families"].get(family)
    if not spec:
        return True
    allowed = spec.get("allowed_metrics") or []
    return not allowed or metric in allowed


def plausible(outcome_id: str, unit: str, value: str, config: dict | None = None) -> bool | None:
    """True/False when a range is configured for (outcome, unit); None otherwise."""
    config = config or load_config()
    ranges = config.get("plausible_ranges", {}).get(outcome_id, {})
    bounds = ranges.get((unit or "").strip())
    if not bounds:
        return None
    try:
        number = float(str(value).replace("−", "-"))
    except ValueError:
        return None
    return bounds[0] <= number <= bounds[1]
