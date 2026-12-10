"""Source-location validation and conservative routing, no scientific certification."""
from __future__ import annotations

import json
from sources import normal

TYPES = {"field_experiment", "survey", "mixed", "other", "unclear"}
TA = {f"TA{i:02d}" for i in range(1, 9)}
FT = {f"E{i:02d}" for i in range(1, 15)}
DEFER = {"E03", "E07", "E08", "E09", "E10", "E11", "E14"}


def validate_decision(raw, packet):
    obj = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(obj, dict):
        raise ValueError("screening_response_not_object")
    for key in ("paper_id", "stage", "decision", "primary_reason", "study_type", "rationale", "evidence", "uncertainties"):
        if key not in obj:
            raise ValueError("screening_missing_" + key)
    if obj["paper_id"] != packet["paper_id"] or obj["stage"] != packet["stage"]:
        raise ValueError("screening_identity_mismatch")
    if obj["decision"] not in {"include", "exclude", "uncertain"} or obj["study_type"] not in TYPES:
        raise ValueError("screening_invalid_enumeration")
    if not isinstance(obj["rationale"], str) or not obj["rationale"].strip():
        raise ValueError("screening_empty_rationale")
    if not isinstance(obj["uncertainties"], list) or not all(isinstance(x, str) for x in obj["uncertainties"]):
        raise ValueError("screening_invalid_uncertainties")
    if not isinstance(obj["evidence"], list):
        raise ValueError("screening_invalid_evidence")
    lookup = {u["source_id"]: normal(u["text"]) for u in packet["sources"]}
    evidence, flags = [], []
    for item in obj["evidence"]:
        if not isinstance(item, dict) or not isinstance(item.get("quote"), str):
            raise ValueError("screening_invalid_evidence_item")
        quote = normal(item["quote"])
        verified = len(quote) >= 8 and quote in lookup.get(item.get("source_id"), "")
        evidence.append({**item, "text_location_verified": verified})
        if not verified:
            flags.append("evidence_not_located_in_text")
    requested = obj["decision"]
    decision, reason = requested, obj["primary_reason"]
    allowed = TA if packet["stage"] == "title_abstract" else FT
    if requested == "exclude":
        if reason not in allowed:
            flags.append("unsupported_exclusion_code")
        if reason in DEFER:
            flags.append("exclusion_requires_further_evidence")
        if not evidence or not any(e["text_location_verified"] for e in evidence):
            flags.append("exclusion_without_traceable_quote")
        if not packet["complete"]:
            flags.append("incomplete_source_cannot_exclude")
        if obj["study_type"] in {"survey", "mixed"} and reason in {"TA04", "TA07", "E01", "E02", "E03", "E12"}:
            flags.append("survey_retained_by_user_policy")
        if flags:
            decision = "uncertain"
    elif reason:
        flags.append("non_exclusion_reason_cleared")
    return {**obj, "decision": decision, "primary_reason": reason if decision == "exclude" else "",
            "model_decision": requested, "model_primary_reason": reason, "evidence": evidence,
            "automatic_flags": sorted(set(flags)), "source_accuracy_verified": False, "analysis_ready": False}


def route(ta, ft):
    if ta and ta.get("decision") == "exclude":
        return "excluded_title_abstract"
    if not ft:
        return "pending_full_text"
    if ft.get("decision") == "exclude":
        return "excluded_full_text"
    if ft.get("study_type") == "survey":
        return "retained_survey"
    return "retained_uncertain" if ft["decision"] == "uncertain" else "retained_for_extraction"
