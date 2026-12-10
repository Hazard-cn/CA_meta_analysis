"""Source-bound WUE/NUE formula identities for review-only pairing.

This validates record identity and evidence availability, not the scientific
truth of a reading. Missing formula evidence remains pending; broad labels,
equal units, or equal definition IDs cannot authorize an efficiency pair.
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from source_definition_contract import _asset

FILE_NAME = "outcome_formula_evidence.csv"
BINDING_FIELDS = "arm_observation_id,paper_id,experiment_id,arm_id,outcome_name_reported,value_raw,unit_reported,source_pdf_page,table_figure_id,source_row_or_text".split(",")
IDENTITY_FIELDS = "formula_family,formula_type,numerator,denominator,reference_basis,yield_basis,time_basis".split(",")
HEADERS = BINDING_FIELDS + IDENTITY_FIELDS + "formula_reported,definition_status,pending_reason,source_pdf_sha256,definition_pdf_page,source_locator,source_quote,evidence_image,evidence_image_sha256,review_status,reviewer".split(",")
UNRESOLVED = {"", "unknown", "unclear", "pending", "not_reported", "na", "n/a"}
FORMULA_TYPES = {
    "WUE": {"irrigation_water_productivity", "total_water_productivity", "evapotranspiration_water_use_efficiency", "other_reported_water_efficiency"},
    "NUE": {"agronomic_efficiency", "recovery_efficiency", "partial_factor_productivity", "internal_utilization_efficiency", "physiological_efficiency", "other_reported_nitrogen_efficiency"},
}
# Canonical scientific components, not blanket synonyms for reported names.
EXPECTED_COMPONENTS = {
    "irrigation_water_productivity": (None, {"irrigation_water"}),
    "total_water_productivity": (None, {"irrigation_plus_rainfall", "total_water_input"}),
    "evapotranspiration_water_use_efficiency": (None, {"evapotranspiration"}),
    "agronomic_efficiency": ({"yield_increment"}, {"nitrogen_applied"}),
    "recovery_efficiency": ({"nitrogen_uptake_increment"}, {"nitrogen_applied"}),
    "partial_factor_productivity": ({"yield"}, {"nitrogen_applied"}),
    "internal_utilization_efficiency": ({"yield"}, {"nitrogen_uptake"}),
    "physiological_efficiency": ({"yield_increment"}, {"nitrogen_uptake_increment"}),
}


class SourcePending(ValueError):
    """A reported formula is unresolved; it is not a corrupt source file."""


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def formula_family(row):
    """Recognize target families without manufacturing a specific formula."""
    code = str(row.get("outcome_id", "")).strip().upper()
    text = " ".join(normalized(row.get(k)) for k in ("outcome_name_standard", "outcome_name_reported", "outcome_metric"))
    if code in {"WT06", "WUE", "WPI", "WPI+R"} or re.search(r"\bwue\b|water[_ ](?:use[_ ])?(?:efficiency|productivity)|\bwpi(?:\+r)?\b|水分?利用效率|水生产率", text):
        return "WUE"
    if code in {"NT06", "NUE"} or re.search(r"\bnue\b|(?:nitrogen|\bn)[_ ]use[_ ]efficiency|agronomic[_ ]efficiency|recovery[_ ]efficiency|partial[_ ]factor[_ ]productivity|氮.*(?:效率|生产力)", text):
        return "NUE"
    return None


def identity(record):
    # Retain the full source equation as well as the structured components.
    # A generic term such as total_water_input must not erase a reported
    # rainfall/storage/drainage component or a different reference expression.
    return {field: normalized(record.get(field)) for field in IDENTITY_FIELDS + ["formula_reported"]}


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        if len(header) != len(set(header)) or set(HEADERS) - set(header):
            raise ValueError("formula evidence has missing/duplicate columns")
        result = []
        for row in reader:
            if None in row or any(v is None for v in row.values()):
                raise ValueError("formula evidence has malformed CSV rows")
            if any(row.values()):
                result.append(row)
        return result


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_formula_contract(folder, data, required=False):
    """Return validated formula identities and source-pending observation IDs.

    `required` activates the v2.8 extraction contract. Pairing always requires
    this evidence for recognized WUE/NUE, including legacy inputs. Optional
    absence does not invalidate old extraction bundles but grants no formula.
    """
    folder = Path(folder).resolve()
    observations = data.get("arm_observations", [])
    obs = {r.get("arm_observation_id"): r for r in observations}
    required_ids = {oid for oid, row in obs.items() if formula_family(row)}
    result = {"errors": [], "blockers": [], "formula_by_observation": {},
              "issues_by_observation": {}, "pending_observation_ids": [],
              "source_accuracy_verified": False, "analysis_ready": False}

    def pending(oid, message):
        result["issues_by_observation"].setdefault(oid, []).append(message)
        if oid not in result["pending_observation_ids"]:
            result["pending_observation_ids"].append(oid)
        if required:
            result["blockers"].append(f"formula source pending {oid}: {message}")

    if len(obs) != len(observations) or None in obs or "" in obs:
        result["errors"].append("formula contract requires unique nonblank observation IDs")
        return result
    path = folder / FILE_NAME
    if not path.exists():
        for oid in sorted(required_ids):
            pending(oid, "WUE/NUE requires source-bound formula evidence; broad definitions cannot authorize pairing")
        return result
    try:
        rows = _rows(_asset(folder, FILE_NAME))
        records = {}
        for record in rows:
            oid = record["arm_observation_id"]
            if oid in records or oid not in obs:
                raise ValueError("formula evidence has duplicate/orphan observation IDs")
            records[oid] = record
        papers = {r.get("paper_id"): r for r in data.get("papers", [])}
        render = None
        for oid, record in records.items():
            row = obs[oid]
            try:
                for field in BINDING_FIELDS:
                    if record.get(field, "") != row.get(field, ""):
                        raise ValueError(f"source binding differs from core observation: {field}")
                family = formula_family(row)
                if not family or record["formula_family"] != family:
                    raise ValueError("formula family differs from observation identity")
                status = record["definition_status"]
                if status == "source_pending":
                    if not record["pending_reason"].strip():
                        raise ValueError("source_pending requires a concrete missing source fact")
                    pending(oid, record["pending_reason"])
                    continue
                if status != "source_resolved_as_reported":
                    raise ValueError("definition status must describe source evidence, not approval")
                if record["review_status"] != "reviewed" or normalized(record["reviewer"]) in UNRESOLVED:
                    raise SourcePending("resolved formula requires an actual source reviewer")
                for field in IDENTITY_FIELDS + ["formula_reported", "source_locator", "source_quote"]:
                    if normalized(record[field]) in UNRESOLVED:
                        raise SourcePending(f"resolved formula requires explicit {field}")
                typ = record["formula_type"]
                if typ not in FORMULA_TYPES[family]:
                    raise SourcePending("unknown formula_type; preserve as source_pending until classified from source")
                expected = EXPECTED_COMPONENTS.get(typ)
                if expected:
                    for field, allowed in zip(("numerator", "denominator"), expected):
                        if allowed and record[field] not in allowed:
                            raise SourcePending(f"{typ} conflicts with {field}")
                if typ in {"agronomic_efficiency", "recovery_efficiency", "physiological_efficiency"} and normalized(record["reference_basis"]) == "not_applicable":
                    raise SourcePending("increment-based efficiency requires the reported reference basis")
                if family == "WUE" and record["numerator"] not in {"yield", "biomass", "economic_output", "other_reported_output"}:
                    raise SourcePending("WUE numerator must state the actual reported output")
                if record["numerator"] in {"yield", "yield_increment"} and normalized(record["yield_basis"]) == "not_applicable":
                    raise SourcePending("yield numerator requires actual or equivalent yield basis")
                if not re.fullmatch(r"[0-9a-f]{64}", record["source_pdf_sha256"]):
                    raise ValueError("formula evidence requires source PDF fingerprint")
                paper = papers.get(row.get("paper_id"), {})
                if paper.get("source_pdf_sha256") != record["source_pdf_sha256"]:
                    raise ValueError("formula PDF fingerprint differs from paper")
                if render is None:
                    render = json.loads(_asset(folder, "source/render_manifest.json").read_text(encoding="utf-8-sig"))
                if render.get("pdf_sha256") != record["source_pdf_sha256"]:
                    raise ValueError("formula source PDF differs from rendered source")
                if not record["definition_pdf_page"].isdigit() or int(record["definition_pdf_page"]) < 1:
                    raise ValueError("formula definition requires a positive physical PDF page")
                pages = [p for p in render.get("pages", []) if str(p.get("page")) == record["definition_pdf_page"]]
                if len(pages) != 1:
                    raise ValueError("formula definition page absent/duplicated in render manifest")
                image = _asset(folder, record["evidence_image"])
                if image != _asset(folder, "source/" + pages[0].get("image", "")):
                    raise ValueError("formula evidence image does not identify the definition page")
                actual = _sha(image)
                if record["evidence_image_sha256"] != actual or (pages[0].get("image_sha256") and pages[0]["image_sha256"] != actual):
                    raise ValueError("formula page image fingerprint changed")
                result["formula_by_observation"][oid] = dict(record)
            except SourcePending as exc:
                pending(oid, str(exc))
            except (ValueError, OSError, TypeError, KeyError) as exc:
                result["errors"].append(f"formula evidence {oid}: {exc}")
                pending(oid, str(exc))
        for oid in sorted(required_ids - records.keys()):
            pending(oid, "WUE/NUE formula record is missing")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["errors"].append(f"formula evidence: {exc}")
        result["formula_by_observation"] = {}
        for oid in sorted(required_ids):
            pending(oid, "formula evidence file failed validation")
    # Malformed rows can never be used to authorize a different row in this file.
    if result["errors"]:
        result["formula_by_observation"] = {}
    return result
