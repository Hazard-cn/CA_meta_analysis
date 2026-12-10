"""Localize legacy messages without changing the validator's scientific rules.

Identifiers are opaque table keys, including spaces and punctuation. Comparison
failures belong to the two specified arms and periods, not every comparison that
shares either arm. Unrecognized or inconsistent messages keep the C fallback.
"""
from __future__ import annotations

import json
import re

from management_contract import DIMENSIONS, _period, _scoped_periods


def subject_id(message, identities):
    prefixes = ("", "management ", "visual position ", "visual panel ", "result ",
                "result type ", "nonmean ", "formula source pending ", "baseline ",
                "baseline reconciliation ", "source scope ", "experiments.",
                "treatment_arms.", "arm_observations.")
    # Consider only anchored subjects, with longest match winning. Work scales
    # with message length rather than the number of observations in a delivery.
    found = set()
    for prefix in prefixes:
        if message.startswith(prefix):
            tail = message[len(prefix):]
            for sep in re.finditer(r"[:.]", tail):
                candidate = tail[:sep.start()]
                if candidate in identities:
                    found.add(candidate)
    return min(found, key=lambda s: (-len(s), s)) if found else ""


def source_rule(message, inventory):
    rid = subject_id(message, inventory)
    if not rid or not message.startswith(rid + ": "):
        return None
    body = message[len(rid) + 2:]
    if body == "in-scope source not fully extracted/reviewed":
        return "source_incomplete", "coverage", {"id": rid}
    if body == "in-scope source has no linked observations":
        return "source_unlinked", "coverage_gap", {"id": rid}
    return None


def observation_members(row, data):
    arm = row.get("arm_id", "")
    arms = {r["arm_id"] for r in data["treatment_arms"]}
    if arm in arms:
        return {arm}
    scope = next((r for r in data["arm_scopes"] if r["scope_id"] == arm), None)
    if scope is None:
        return set()
    try:
        raw = scope.get("member_arm_ids", scope.get("arm_ids", ""))
        members = (raw if isinstance(raw, list) else
                   json.loads(raw) if isinstance(raw, str) and raw.lstrip().startswith("[") else
                   re.split(r"[;|]", raw))
    except (ValueError, TypeError):
        return set()
    if not isinstance(members, list) or not all(isinstance(a, str) and a.strip() in arms for a in members):
        return set()
    return {a.strip() for a in members}


PERIOD_MISMATCH = "arm observation periods differ; unmatched periods remain source pending"


def comparison_route(message, data):
    comparisons = {r["comparison_id"]: r for r in data["comparisons"]}
    cid = subject_id(message, comparisons)
    if not cid or not message.startswith("management " + cid + ": "):
        return None
    comp = comparisons[cid]
    arms = {r["arm_id"] for r in data["treatment_arms"]}
    t, c = comp.get("treatment_arm_id"), comp.get("control_arm_id")
    if t not in arms or c not in arms or t == c:
        return None
    body = message[len("management " + cid + ": "):]
    periods, unresolved = _scoped_periods(data, arms)
    common = periods.get(t, set()) & periods.get(c, set())
    period_mismatch = body == PERIOD_MISMATCH
    if period_mismatch and (unresolved or periods.get(t, set()) == periods.get(c, set())):
        return None  # Cannot reconcile this message with the supplied delivery.
    affected = []
    for row in data["arm_observations"]:
        if observation_members(row, data) & {t, c}:
            if not period_mismatch or _period(row) not in common:
                affected.append(row["arm_observation_id"])
    return {"comparison_id": cid, "treatment_arm_id": t, "control_arm_id": c,
            "period_mismatch": period_mismatch, "common_periods": common,
            "observation_ids": affected}


def affected_pairs(route, pairs, data):
    observations = {r["arm_observation_id"]: r for r in data["arm_observations"]}
    out = []
    for pair in pairs:
        a, b = observations[pair["treatment_obs_id"]], observations[pair["control_obs_id"]]
        am, bm = observation_members(a, data), observation_members(b, data)
        t, c = route["treatment_arm_id"], route["control_arm_id"]
        if not ((t in am and c in bm) or (c in am and t in bm)):
            continue
        if route["period_mismatch"] and _period(a) in route["common_periods"] and _period(b) in route["common_periods"]:
            continue
        out.append(pair)
    return out


def missing_management_targets(message, data):
    match = re.fullmatch(r"management evidence missing (\d+) arm/period/dimension slots; "
                         r"first-year values cannot cover unrecorded periods", message)
    records = data.get("management_records")
    if not match or records is None:
        return None
    arms = {r["arm_id"] for r in data["treatment_arms"]}
    periods, unresolved = _scoped_periods(data, arms)
    if unresolved or any(not observation_members(row, data) for row in data["arm_observations"]):
        return None
    expected = {(a, p, d) for a, ps in periods.items() for p in ps for d in DIMENSIONS}
    recorded = {(r.get("arm_id"), _period(r), r.get("dimension"))
                for r in records if isinstance(r, dict)}
    missing = expected - recorded
    if len(missing) != int(match[1]):
        return None
    missing_periods = {(a, p) for a, p, _ in missing}
    return sorted(row["arm_observation_id"] for row in data["arm_observations"]
                  if any((a, _period(row)) in missing_periods for a in observation_members(row, data)))


def evidence_category(message):
    """Audit labels describe unresolved evidence, never certify its correctness."""
    if message.startswith("baseline "):
        return "baseline_covariate"
    if "study_designs" in message or "study design remains unclear" in message:
        return "study_design"
    if message.startswith("formula source pending "):
        return "formula_definition"
    if message.startswith("management "):
        return "management"
    if "metadata" in message or "coordinate anomaly" in message:
        return "metadata"
    if message.startswith(("visual ", "result ", "nonmean ")):
        return "result_identity_or_value"
    if ("source" in message or "observations but linked" in message
            or "observation count" in message or "in-scope figure" in message):
        return "source_coverage_or_context"
    return "unclassified_evidence"
