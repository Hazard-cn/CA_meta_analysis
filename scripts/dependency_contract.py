"""Validate comparison dependency labels without estimating effects.

Shared controls and multiarm designs are different relationships. A connected
comparison graph cannot be split into unrelated multiarm labels; a factorial
multiarm label may legitimately contain different control arms or disconnected
contrasts within one experiment. Cross-paper reuse needs source adjudication.
"""
from __future__ import annotations

from collections import defaultdict


def _dependency_findings(comparisons):
    rows = list(comparisons)
    errors = defaultdict(list)
    blockers = defaultdict(list)

    def add(target, members, message):
        for row in members:
            cid = row.get("comparison_id", "")
            if message not in target[cid]:
                target[cid].append(message)

    controls, shared, multiarm, experiments = (defaultdict(list) for _ in range(4))
    for row in rows:
        pid, eid = row.get("paper_id", ""), row.get("experiment_id", "")
        control = row.get("control_arm_id", "")
        controls[(pid, eid, control)].append(row)
        experiments[(pid, eid)].append(row)
        for field, groups in (("shared_control_id", shared), ("multiarm_set_id", multiarm)):
            value = row.get(field, "")
            if value and value != value.strip():
                add(errors, [row], f"{field}: whitespace around grouping identifier")
            if value:
                groups[value].append(row)

    for identity, members in controls.items():
        labels = {r.get("shared_control_id", "") for r in members if r.get("shared_control_id")}
        if len(labels) > 1:
            add(errors, members, "shared_control_id: same paper/experiment/control arm has conflicting grouping identifiers")
        if len(members) > 1 and any(not r.get("shared_control_id") for r in members):
            add(errors, members, "shared_control_id: reused control requires an explicit consistent identifier on every comparison")

    for label, members in shared.items():
        by_paper = defaultdict(list)
        for row in members:
            by_paper[row.get("paper_id", "")].append(row)
        for same_paper in by_paper.values():
            identities = {(r.get("experiment_id", ""), r.get("control_arm_id", "")) for r in same_paper}
            if len(identities) > 1:
                add(errors, same_paper, f"shared_control_id {label!r}: reused for different experiment/control identities within one paper")
        if len(by_paper) > 1:
            add(blockers, members, f"shared_control_id {label!r}: cross-paper reuse requires source review of the same underlying control measurements; no automatic alias approval")

    for label, members in multiarm.items():
        identities = {(r.get("paper_id", ""), r.get("experiment_id", "")) for r in members}
        if len(identities) > 1:
            add(errors, members, f"multiarm_set_id {label!r}: grouping crosses paper/experiment boundaries")

    for members in experiments.values():
        parent = {}

        def root(arm):
            parent.setdefault(arm, arm)
            while parent[arm] != arm:
                parent[arm] = parent[parent[arm]]
                arm = parent[arm]
            return arm

        usable = []
        for row in members:
            treatment, control = row.get("treatment_arm_id", ""), row.get("control_arm_id", "")
            if not treatment or not control or treatment == control:
                # Core relational checks diagnose missing/invalid arms.
                continue
            parent[root(treatment)] = root(control)
            usable.append(row)
        components = defaultdict(list)
        for row in usable:
            components[root(row["treatment_arm_id"])].append(row)
        for component in components.values():
            if len(component) <= 1:
                continue
            labels = {r.get("multiarm_set_id", "") for r in component if r.get("multiarm_set_id")}
            if len(labels) > 1:
                add(errors, component, "multiarm_set_id: connected comparisons have conflicting multiarm grouping identifiers")
            if any(not r.get("multiarm_set_id") for r in component):
                add(errors, component, "multiarm_set_id: connected comparisons require an explicit consistent identifier on every comparison")
    return rows, errors, blockers


def dependency_issues_by_comparison(comparisons):
    """Return all blocking issues by comparison_id, suitable for the pairing API."""
    rows, errors, blockers = _dependency_findings(comparisons)
    return {r.get("comparison_id", ""): errors[r.get("comparison_id", "")] + blockers[r.get("comparison_id", "")]
            for r in rows}


def validate_dependency_contract(comparisons):
    """Return structural errors with comparison IDs; does not alter supplied rows."""
    _, errors, _ = _dependency_findings(comparisons)
    return [f"comparisons {cid}: {message}" for cid, messages in errors.items() for message in messages]


def dependency_review_blockers(comparisons):
    """Return evidence-dependent issues separately from structural contradictions."""
    _, _, blockers = _dependency_findings(comparisons)
    return [f"comparisons {cid}: {message}" for cid, messages in blockers.items() for message in messages]
