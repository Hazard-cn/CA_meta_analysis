"""v3 triage: scope filtering, root-cause aggregation, A/B/C grades and pairs.

Runs after the unchanged full validator. It never edits the delivery folder
and never changes a numeric value; it reads the five tables plus sidecars and
writes a new output directory:

    v3_triage_summary.json   counts, root causes, triggers, paper status
    v3_observations.csv      every observation + v3 columns (mapping, tier, grade)
    v3_core_observations.csv in-scope + auxiliary rows (this round's core table)
    v3_registry.csv          out-of-scope outcomes registered by location only
    v3_pairs.csv             candidate CA-vs-control pairs with pair grade
    pending_human_review.csv grade-C root causes kept for a later human pass
    v3_triggers.json         fixable issues that justify one targeted patch

Grades (no human step in the current mode):
    A  in scope, no open flag
    B  usable with recorded flags (marginal mean with conservative n, unknown
       time basis, derived n, ...); main analysis + flagged sensitivity
    C  unresolved or unusable for lnRR (unmapped, relative contrast, missing
       depth/mean/n, implausible value, ...); kept, excluded from main analysis
"""
from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import re
from pathlib import Path

import v3_scope
import v3_message_routing as routing
import v3_field_eligibility as field_eligibility

GRADE_ORDER = {"A": 0, "B": 1, "C": 2}
RELATIVE_TYPES = {"relative_contrast", "reported_contrast", "absolute_difference", "range"}
STRUCTURAL_NONMEAN = {"range", "absolute_difference", "relative_contrast", "reported_contrast", "qualitative"}
SOIL_FAMILIES = {"SOC", "SWC", "MBC", "bulk_density"}
V3_COLUMNS = ["v3_outcome_id", "v3_mapping_source", "v3_mapping_rule", "v3_family", "v3_tier", "v3_scope",
              "v3_statistic_level", "v3_n", "v3_n_basis", "v3_grade", "v3_c_reasons", "v3_b_flags", "v3_field_restriction_ids"]
PENDING_FIELDS = ["paper_id", "reason", "family", "outcome_name_reported", "table_figure_id", "pages",
                  "record_count", "example_ids", "suggested_options", "issue_levels", "pair_count",
                  "observation_ids", "pair_ids", "message_ids", "field_restriction_ids", "dispositions"]


def read_csv(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def save_json(path: Path, data) -> None:
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def number(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------
# Message classification
# --------------------------------------------------------------------------
ID = r"(?P<id>[A-Z]\d{4}[_\-][A-Za-z0-9_\-]+)"
MESSAGE_RULES = [
    # (key, regex, kind) kind: ontology | metric | unknown_identity | relative | management | coverage | process | record
    ("ontology_candidate", re.compile(ID + r": outcome candidate requires ontology review"), "ontology"),
    ("ontology_unknown_id", re.compile(ID + r": outcome_id .* requires an explicitly reviewed ontology extension"), "ontology_unknown"),
    ("metric_differs", re.compile(ID + r": outcome metric differs from ontology"), "metric"),
    ("unknown_identity", re.compile(r"^result " + ID + r": (?P<field>\w+) identity is explicitly unknown"), "unknown_identity"),
    ("relative_contrast_baseline", re.compile(r"^result " + ID + r": relative contrast needs"), "relative"),
    ("management_pending", re.compile(r"^management (?P<id>[^/]+)/[^/]*/[^/]*/.*/(?P<dim>\w+): (?P<status>\w+): (?P<reason>.*)$"), "management"),
    ("management_period", re.compile(r"^management observation year is unspecified"), "management_paper"),
    ("source_incomplete", re.compile(ID + r": in-scope source not fully extracted/reviewed"), "coverage"),
    ("source_unlinked", re.compile(ID + r": in-scope source has no linked observations"), "coverage_gap"),
    ("process_declaration", re.compile(r"^(paper_review[.:]|source_context_evidence\.json|source manifest|source/render_manifest|scope_manifest\.json|experiments\.\S+: traceable metadata)"), "process"),
    ("process_declaration", re.compile(ID + r": (arm_names|study_designs) source evidence missing"), "process"),
    ("process_declaration", re.compile(r"(?P<id>[A-Z]\d{4,6}(?:[_\-][A-Za-z0-9_\-]+)?): (core extraction_completeness is not complete|study/experiment family must be recorded)"), "process"),
    ("shared_control_ids", re.compile(ID + r": shared control requires dependency identifiers"), "process"),
    ("carbon_definition_pending", re.compile(ID + r": carbon definition source pending"), "record_c:total_carbon_requires_inorganic_evidence"),
    ("value_expression_ambiguous", re.compile(ID + r": core value_raw: ambiguous or unsupported printed expression"), "record_c:value_expression_ambiguous"),
    ("digitization_provenance", re.compile(ID + r": (digitized figure needs digitization_id|no matching digitization log)"), "record_c:digitization_provenance_missing"),
    ("parse_unresolved", re.compile(ID + r": (numerical extraction remains incomplete|parsing or source review is unresolved)"), "record_c:parse_unresolved"),
    ("record_metadata_flag", re.compile(ID + r": (evidence (?P<field>\w+) missing or unclear|core value_raw: significance annotation is unresolved|uncertainty type given without value|significance_letter: metadata evidence)"), "record_b"),
    ("record_review_declaration", re.compile(ID + r": (observation evidence not reviewed|table/text/figure cross-source check not complete)"), "record_note"),
]
WARNING_RULES = [
    ("marginal_mean", re.compile(ID + r": marginal_mean must remain separate"), "marginal"),
    ("reported_contrast", re.compile(ID + r": reported_contrast must remain separate"), "reported_contrast"),
    ("scope_observation", re.compile(ID + r": scope observation is retained separately"), "scope_obs"),
]


def template(message: str) -> str:
    text = re.sub(r"[A-Z]\d{4}[_\-][A-Za-z0-9_\-]+", "<ID>", message)
    text = re.sub(r"\d+(\.\d+)?", "#", text)
    return text[:200]


def classify_message(message: str, rules=MESSAGE_RULES):
    for key, pattern, kind in rules:
        match = pattern.search(message)
        if match:
            return key, kind, match.groupdict()
    match = re.match(ID + r": (?P<msg>.*)$", message)
    if match:
        return "unclassified_record", "record", match.groupdict()
    return "unclassified_paper", "paper", {}


# --------------------------------------------------------------------------
# Core triage
# --------------------------------------------------------------------------
def load_delivery(folder: Path) -> dict:
    data = {name: read_csv(folder / f"{name}.csv") for name in (
        "arm_observations", "treatment_arms", "experiments", "comparisons", "arm_scopes",
        "observation_result_types", "source_inventory", "source_result_ledger", "visual_value_positions", "visual_panels")}
    for name in ("papers", "context_table_text_values", "metadata_evidence"):
        try:
            data[name] = read_csv(folder / f"{name}.csv")
        except (OSError, UnicodeError, csv.Error):
            # Unreadable field evidence cannot authorize a narrower disposition.
            # The unchanged validator retains the actual structural error.
            data[name] = []
    register = folder / "full_source_nonmean_register.json"
    try:
        loaded = json.loads(register.read_text(encoding="utf-8-sig")) if register.is_file() else []
    except json.JSONDecodeError:
        loaded = []
    data["nonmean_register"] = [item for item in loaded if isinstance(item, dict)] if isinstance(loaded, list) else []
    plan_registry = []
    for name in ("effective_semantic_plan.json", "extraction_plan.json"):
        path = folder / name
        if path.is_file():
            try:
                plan = json.loads(path.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError:
                continue
            plan_registry = [x for x in plan.get("outcome_registry", []) if isinstance(x, dict)]
            break
    data["plan_registry"] = plan_registry
    path = folder / "management_evidence.json"
    try:
        management = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
        records = management.get("records") if isinstance(management, dict) else None
        data["management_records"] = records if isinstance(records, list) else None
    except (ValueError, OSError):
        data["management_records"] = None
    return data


def derive_n(row, experiments, policy):
    raw = (row.get("n") or "").strip()
    if number(raw):
        return raw, "reported"
    if policy in ("", "none"):
        return "", "missing"
    exp = experiments.get(row.get("experiment_id", ""), {})
    for field in ("number_blocks", "replicate_units"):
        value = number(exp.get(field, ""))
        if value and value.is_integer():
            arm = row.get("arm_id", "")
            basis = "number_blocks_full_cell" if not re.search(r"_S\d+$", arm) else "number_blocks_conservative_marginal"
            return str(int(value)), basis
    return "", "missing"


def validation_targets(data):
    """Resolve validator identities through explicit table links, never ID similarity."""
    targets = collections.defaultdict(set)
    for name, key in (("treatment_arms", "arm_id"), ("arm_scopes", "scope_id"), ("experiments", "experiment_id")):
        for row in data[name]:
            targets[row[key]]
    for row in data["arm_observations"]:
        oid = row["arm_observation_id"]
        for key in ("arm_observation_id", "arm_id", "experiment_id", "paper_id"):
            if row.get(key):
                targets[row[key]].add(oid)
    for row in data["source_result_ledger"]:
        for key in ("result_id", "source_id"):
            if row.get(key):
                targets[row[key]]  # A known pending source can have no core observation.
        oid = row.get("arm_observation_id")
        if oid and oid in targets:
            for key in ("result_id", "source_id"):
                if row.get(key):
                    targets[row[key]].add(oid)
    for row in data["source_inventory"]:
        targets[row["source_id"]]
        for oid in filter(None, row.get("arm_observation_ids", "").split(";")):
            if oid in targets:
                targets[row["source_id"]].add(oid)
    for row in data["comparisons"]:
        for key in ("treatment_arm_id", "control_arm_id"):
            targets[row["comparison_id"]].update(targets.get(row.get(key, ""), ()))
    for row in data.get("visual_value_positions", []):
        linked = targets[row["position_id"]]
        linked.update(targets.get(row.get("arm_observation_id", ""), ()))
        linked.update(targets.get(row.get("mean_result_id", ""), ()))
        if row.get("panel_id"):
            targets[row["panel_id"]].update(linked)
    for row in data.get("visual_panels", []):
        linked = targets[row["panel_id"]]
        if row.get("source_id"):
            linked.update(targets.get(row["source_id"], ()))
            targets[row["source_id"]].update(linked)
    return targets


def triage(folder: Path, report: dict, config: dict | None = None) -> dict:
    config = config or v3_scope.load_config()
    data = load_delivery(folder)
    obs = data["arm_observations"]
    from v32_record_semantics import triage_policies
    mapping_holds,record_identities=triage_policies(folder,obs)
    data['v32_pairing_dimensions']={oid:r.get('pairing_dimensions',{}) for oid,r in record_identities.items()}
    experiments = {r.get("experiment_id", ""): r for r in data["experiments"]}
    result_types = {r["arm_observation_id"]: r.get("result_type", "") for r in data["observation_result_types"]}
    scopes = {r["scope_id"]: r for r in data["arm_scopes"]}
    result_to_obs = {r["result_id"]: r.get("arm_observation_id", "") for r in data["source_result_ledger"] if r.get("result_id")}
    obs_ids = {r["arm_observation_id"] for r in obs}
    target_index = validation_targets(data)
    metrics = {r["arm_observation_id"]: r.get("outcome_metric", "") for r in obs}
    policy = config.get("statistics", {}).get("marginal_mean_n_policy", "none")

    c_reasons = collections.defaultdict(set)
    b_flags = collections.defaultdict(set)
    root = collections.OrderedDict()
    unresolved_messages = []
    comparison_messages = []
    field_policy = field_eligibility.FieldPolicy(folder, data)
    field_restrictions = {}
    observation_fields = collections.defaultdict(set)

    def add_root(key, kind, severity, message, record=None, extra=None):
        signature = (key, template(message) if kind not in ("management",) else (extra or {}).get("reason", "")[:200])
        entry = root.setdefault(signature, {"rule": key, "kind": kind, "severity": severity,
                                            "template": signature[1], "count": 0, "records": []})
        if kind == "comparison" and severity == "grade_c":
            entry["severity"] = "grade_c"
        entry["count"] += 1
        if record and len(entry["records"]) < 2000:
            entry["records"].append(record)

    def retain_problem(message, severity, reason, rid="", *, targets=None, impact_scope=None,
                       disposition="grade_c", routing_rule="explicit_identity"):
        subject = routing.subject_id(message, target_index)
        ids = {subject} if subject else {rid} if rid else set()
        affected = set().union(*(target_index.get(i, set()) for i in ids)) if ids else set()
        scope = "linked_records" if affected else "source_without_observations" if ids & target_index.keys() else "paper"
        if scope == "paper":
            affected = set(obs_ids)
        if targets is not None:
            affected = set(targets)
        scope = impact_scope or scope
        if scope == "paper":
            routing_rule = "conservative_paper_fallback"
        active = sorted(i for i in affected if classified[i]["scope"] != "registry")
        if disposition == "grade_c":
            for oid in active:
                c_reasons[oid].add(reason)
        mid = "MSG_" + hashlib.sha256((severity + "\n" + message).encode("utf-8")).hexdigest()[:20]
        unresolved_messages.append({"message_id": mid, "severity": severity, "reason": reason,
                                    "message": message, "impact_scope": scope,
                                    "observation_ids": active, "linked_ids": sorted(ids),
                                    "pair_ids": [], "disposition": disposition,
                                    "routing_rule": routing_rule, "evidence_category": routing.evidence_category(message)})
        return active

    # --- per-observation classification ---------------------------------
    classified = {}
    for row in obs:
        oid = row["arm_observation_id"]
        info = v3_scope.classify(row, config)
        if oid in mapping_holds:
            hold=mapping_holds[oid];family=hold['target_family']
            if family not in config['families']:raise ValueError('Unknown held target family')
            info={**info,'outcome_id':'','source':'conditional','rule_id':'v32_source_mapping_hold','condition':hold['reason'],
                  'note':hold['reason'],'family':family,'tier':config['families'][family]['tier'],'scope':'in_scope'}
        statistic = result_types.get(oid, "")
        if re.search(r"_S\d+$", row.get("arm_id", "")):
            scope_type = scopes.get(row["arm_id"], {}).get("scope_type", "scope")
            statistic = scope_type if statistic == "mean" else statistic
        n_value, n_basis = derive_n(row, experiments, policy)
        semantic=record_identities.get(oid,{}).get('source_semantics',{})
        if semantic.get('n_policy')=='withhold' or semantic.get('statistic_level')=='pooled_across_years':n_value,n_basis='','source_withheld'
        if semantic.get('statistic_level')=='pooled_across_years' and statistic=='mean':statistic='pooled_across_years'
        classified[oid] = {**info, "statistic": statistic or "mean", "n": n_value, "n_basis": n_basis}
    for oid,hold in mapping_holds.items():
        message=oid+': '+hold['reason']
        retain_problem(message,'blockers','source_mapping_pending',oid,targets={oid},impact_scope='linked_records')
        add_root('source_mapping_pending','ontology','grade_c',message,oid)
    for oid,record in record_identities.items():
        reason=record.get('source_semantics',{}).get('analysis_hold')
        if reason:
            message=oid+': '+reason
            retain_problem(message,'blockers','source_statistic_pending',oid,targets={oid},impact_scope='linked_records')
            add_root('source_statistic_pending','record','grade_c',message,oid)

    # --- validator messages -> root causes --------------------------------
    paper_notes = []
    coverage_gaps = []
    nonmean_gaps = []
    inventory = {r["source_id"]: r for r in data["source_inventory"]}
    management_core = collections.defaultdict(set)
    for severity in ("errors", "blockers"):
        for message in report.get(severity, []):
            key, kind, groups = routing.source_rule(message, inventory) or classify_message(message)
            rid = groups.get("id", "")
            oid = result_to_obs.get(rid, rid) if kind in ("unknown_identity", "relative") else rid
            if severity == "errors":
                retain_problem(message, severity, "validation_error:" + template(message).replace(";", ","), rid)
                add_root(key, kind, "error", message, oid)
                continue
            restriction = field_policy.classify(message)
            if restriction is not None:
                targets = field_policy.targets(restriction)
                active = retain_problem(message, severity, restriction["reason"], restriction["record_id"],
                                        targets=targets, impact_scope="field", disposition="field_unavailable",
                                        routing_rule="field_usage_separation_v1")
                dependencies = set(field_policy.dependencies(restriction, active))
                entry = field_restrictions.setdefault(restriction["restriction_id"], {**restriction,
                    "observation_ids": set(), "pair_ids": set(), "message_ids": set(),
                    "dependency_blocked_observation_ids": set(), "dependency_blocked_pair_ids": set()})
                entry["observation_ids"].update(active)
                entry["dependency_blocked_observation_ids"].update(dependencies)
                msg = unresolved_messages[-1]
                msg["field_restriction_ids"] = [restriction["restriction_id"]]
                msg["field_source_pages"] = restriction["source_pages"]
                msg["dependency_blocked_observation_ids"] = sorted(dependencies)
                entry["message_ids"].add(msg["message_id"])
                for target in active:
                    observation_fields[target].add(restriction["restriction_id"])
                    b_flags[target].add(restriction["reason"])
                    if target in dependencies:
                        c_reasons[target].add("field_dependency_unresolved:" + restriction["owner_table"] + "." + restriction["field"])
                add_root("field_usage_separation", "field", "flag", message, restriction["record_id"])
                continue
            comparison = routing.comparison_route(message, data)
            if comparison is not None:
                reason = "unclassified:" + template(message).replace(";", ",")
                retain_problem(message, severity, reason, comparison["comparison_id"],
                               targets=comparison["observation_ids"], impact_scope="comparison",
                               disposition="comparison_pending", routing_rule="comparison_arms_and_periods")
                comparison_messages.append((comparison, unresolved_messages[-1]))
                continue
            missing_targets = routing.missing_management_targets(message, data)
            if missing_targets is not None:
                retain_problem(message, severity, "unclassified:" + template(message).replace(";", ","),
                               targets=missing_targets, impact_scope="management_periods",
                               routing_rule="reconciled_missing_management_slots")
                add_root("management_missing_slots", "management", "grade_c", message)
                continue
            if kind == "ontology":
                info = classified.get(oid)
                if info is None:
                    add_root(key, kind, "note", message, oid)
                elif info["source"] == "rule":
                    add_root("ontology_resolved_by_rule", kind, "resolved", message, oid)
                elif info["scope"] == "registry":
                    add_root("ontology_out_of_scope_registry", kind, "note", message, oid)
                else:
                    reason = {"requires_source_evidence": "total_carbon_requires_inorganic_evidence",
                              "separate_outcome": "som_kept_separate"}.get(info["condition"], "unmapped_in_scope")
                    if info["statistic"] in RELATIVE_TYPES:
                        # Relative contrasts carry no arm mean; ontology mapping is cleared by design.
                        reason = "relative_contrast"
                    c_reasons[oid].add(reason)
                    add_root("ontology_in_scope_unmapped" if reason != "relative_contrast" else "relative_contrast_unmapped",
                             kind, "grade_c", message, oid)
            elif kind == "ontology_unknown":
                c_reasons[oid].add("unknown_outcome_id")
                add_root(key, kind, "grade_c", message, oid)
            elif kind == "metric":
                info = classified.get(oid, {})
                if info and v3_scope.metric_allowed(info.get("family", ""), metrics.get(oid, ""), config):
                    add_root("metric_allowed_by_scope", kind, "resolved", message, oid)
                else:
                    c_reasons[oid].add("metric_not_allowed")
                    add_root(key, kind, "grade_c", message, oid)
            elif kind == "unknown_identity":
                field = groups.get("field", "")
                if oid in obs_ids:
                    if field == "treatment_scope_id":
                        c_reasons[oid].add("treatment_scope_unknown")
                    else:
                        b_flags[oid].add("unknown_" + field)
                add_root(f"unknown_{field}", kind, "flag" if oid in obs_ids else "note", message, oid)
            elif kind == "relative":
                if oid in obs_ids:
                    c_reasons[oid].add("relative_contrast_no_baseline")
                add_root(key, kind, "grade_c" if oid in obs_ids else "note", message, oid)
            elif kind == "management":
                dim = groups.get("dim", "")
                if dim in config.get("management_core_dimensions", []):
                    management_core[groups.get("reason", "")[:200]].add(groups.get("id", ""))
                add_root(key, kind, "note", message, groups.get("id", ""), groups)
            elif kind == "coverage_gap":
                retain_problem(message, severity, key, rid, disposition="source_pending")
                src = inventory.get(rid, {})
                if src.get("source_kind", "") in ("table", "figure") and not rid.split("_", 1)[-1].startswith("NONMEAN"):
                    coverage_gaps.append(rid)
                    add_root(key, kind, "trigger", message, rid)
                else:
                    # Non-mean text results (ranges, differences, unclear statistics) are retained in the
                    # non-mean register; they cannot become arm means, so they do not trigger a patch.
                    nonmean_gaps.append(rid)
                    add_root("nonmean_source_not_in_core", kind, "note", message, rid)
            elif kind in ("coverage", "process", "management_paper"):
                if kind == "coverage":
                    retain_problem(message, severity, key, rid, disposition="source_pending")
                add_root(key, kind, "note", message, rid)
            elif kind.startswith("record_c:"):
                affected = target_index.get(rid, set())
                for target in affected:
                    c_reasons[target].add(kind.split(":", 1)[1])
                if not affected:
                    retain_problem(message, severity, kind.split(":", 1)[1], rid)
                add_root(key, kind, "grade_c", message, rid)
            elif kind == "record_b":
                if rid in obs_ids:
                    field = groups.get("field") or ""
                    b_flags[rid].add(f"evidence_{field}_unclear" if field else key)
                add_root(key, kind, "flag" if rid in obs_ids else "note", message, rid)
            elif kind == "record_note":
                add_root(key, kind, "note", message, rid)
            elif kind == "record":
                retain_problem(message, severity, "unclassified:" + template(groups.get("msg", message)).replace(";", ","), rid)
                add_root(key, kind, "grade_c", message, rid)
            else:
                paper_notes.append(message)
                retain_problem(message, severity, "unclassified:" + template(message).replace(";", ","), rid)
                add_root(key, kind, "grade_c", message)

    for message in report.get("warnings", []):
        key, kind, groups = classify_message(message, WARNING_RULES)
        rid = groups.get("id", "")
        if kind == "marginal" and rid in obs_ids:
            b_flags[rid].add("marginal_mean")
        elif kind == "reported_contrast" and rid in obs_ids:
            c_reasons[rid].add("relative_contrast")
        add_root(key, kind, "attribute" if kind in ("marginal", "scope_obs", "reported_contrast") else "note", message, rid)

    # --- deterministic per-record checks (in scope + auxiliary) ----------
    for row in obs:
        oid = row["arm_observation_id"]
        info = classified[oid]
        if info["scope"] == "registry":
            continue
        if info["statistic"] in RELATIVE_TYPES:
            c_reasons[oid].add("relative_contrast")
        if info["statistic"] in ("composition_ratio",):
            b_flags[oid].add("composition_ratio")
        if not (row.get("mean_value") or "").strip():
            c_reasons[oid].add("mean_missing")
        if info["family"] in SOIL_FAMILIES and not (row.get("soil_depth_top_cm") and row.get("soil_depth_bottom_cm")):
            c_reasons[oid].add("depth_missing")
        if info["outcome_id"] and (row.get("mean_value") or "").strip():
            ok = v3_scope.plausible(info["outcome_id"], row.get("unit_reported", ""), row["mean_value"], config)
            if record_identities.get(oid,{}).get('source_semantics',{}).get('aggregation')=='cumulative':
                ok=None;b_flags[oid].add('cumulative_range_not_configured')
            if ok is False:
                c_reasons[oid].add("implausible_value")
        if info["family"] and info["outcome_id"] and not v3_scope.metric_allowed(info["family"], row.get("outcome_metric", ""), config):
            c_reasons[oid].add("metric_not_allowed")
        if row.get("parse_status") == "parse_failed_needs_review":
            c_reasons[oid].add("parse_failed")
        if not info["n"]:
            c_reasons[oid].add("n_missing")
        elif info["n_basis"] != "reported":
            b_flags[oid].add("n_" + info["n_basis"])
        if not (row.get("measurement_year") or "").strip() and not (row.get("season_label") or "").strip():
            b_flags[oid].add("year_missing")
        if info["source"] == "rule":
            b_flags[oid].add("mapped_by_rule")

    # --- grades ------------------------------------------------------------
    rows_out = []
    for row in obs:
        oid = row["arm_observation_id"]
        info = classified[oid]
        if info["scope"] == "registry":
            grade = ""
        elif c_reasons[oid]:
            grade = "C"
        elif b_flags[oid] - {"mapped_by_rule"}:
            grade = "B"
        else:
            grade = "A"
        rows_out.append({**row,
                         "v3_outcome_id": info["outcome_id"], "v3_mapping_source": info["source"],
                         "v3_mapping_rule": info["rule_id"], "v3_family": info["family"], "v3_tier": info["tier"],
                         "v3_scope": info["scope"], "v3_statistic_level": info["statistic"],
                         "v3_n": info["n"], "v3_n_basis": info["n_basis"], "v3_grade": grade,
                         "v3_c_reasons": ";".join(sorted(c_reasons[oid])) if grade else "",
                         "v3_b_flags": ";".join(sorted(b_flags[oid])) if grade else "",
                         "v3_field_restriction_ids": json.dumps(sorted(observation_fields[oid]))})

    pairs = build_pairs(rows_out, data, config)
    for comparison, message in comparison_messages:
        for pair in routing.affected_pairs(comparison, pairs, data):
            pair["pair_grade"] = "C"
            reasons = set(filter(None, pair["pair_c_reasons"].split(";")))
            pair["pair_c_reasons"] = ";".join(sorted(reasons | {message["reason"]}))
            message["pair_ids"].append(pair["pair_id"])
        if message["pair_ids"]:
            message["disposition"] = "pair_grade_c"
        add_root("comparison_pending", "comparison", "grade_c" if message["pair_ids"] else "note",
                 message["message"], comparison["comparison_id"])
    for pair in pairs:
        ids = observation_fields[pair["treatment_obs_id"]] | observation_fields[pair["control_obs_id"]]
        pair["field_restriction_ids"] = json.dumps(sorted(ids))
        for fid in ids:
            field_restrictions[fid]["pair_ids"].add(pair["pair_id"])
            if (field_restrictions[fid]["dependency_blocked_observation_ids"] & {pair["treatment_obs_id"], pair["control_obs_id"]}
                    or field_policy.pair_dependency(field_restrictions[fid], pair)):
                field_restrictions[fid]["dependency_blocked_pair_ids"].add(pair["pair_id"])
                pair["pair_grade"] = "C"
                reason = field_restrictions[fid]["reason"].replace("field_unavailable:", "field_dependency_unresolved:", 1)
                pair["pair_c_reasons"] = ";".join(sorted(set(filter(None, pair["pair_c_reasons"].split(";"))) | {reason}))
    for message in unresolved_messages:
        if message.get("disposition") == "field_unavailable":
            message["pair_ids"] = sorted({pid for fid in message["field_restriction_ids"] for pid in field_restrictions[fid]["pair_ids"]})
            message["dependency_blocked_pair_ids"] = sorted({pid for fid in message["field_restriction_ids"] for pid in field_restrictions[fid]["dependency_blocked_pair_ids"]})
    registry = build_registry(rows_out, data, coverage_gaps, nonmean_gaps)
    pending = build_pending(rows_out, coverage_gaps, data, nonmean_gaps, pairs, unresolved_messages, folder.name)
    triggers = build_triggers(rows_out, report, coverage_gaps, config)

    roots = list(root.values())
    for entry in roots:
        entry["examples"] = entry["records"][:5]
        entry["record_count"] = len(set(entry["records"]))
        del entry["records"]
    grades = collections.Counter(r["v3_grade"] for r in rows_out if r["v3_scope"] != "registry")
    summary = {
        "format": "ca_v3_triage_1",
        "scope_version": config.get("version"),
        "paper_id": folder.name,
        "input_dir": str(folder),
        "legacy_counts": {k: len(report.get(k, [])) for k in ("errors", "blockers", "warnings")},
        "structure_valid": not report.get("errors"),
        "root_cause_counts": collections.Counter(e["severity"] for e in roots),
        "root_causes": sorted(roots, key=lambda e: (["error", "trigger", "grade_c", "flag", "note", "attribute", "resolved"].index(e["severity"])
                                                    if e["severity"] in ("error", "trigger", "grade_c", "flag", "note", "attribute", "resolved") else 9, -e["count"])),
        "observations": {
            "total": len(rows_out),
            "by_scope": collections.Counter(r["v3_scope"] for r in rows_out),
            "by_family": collections.Counter(r["v3_family"] or "(registry)" for r in rows_out),
            "grades_in_scope_and_auxiliary": grades,
            "c_reasons": collections.Counter(reason for r in rows_out for reason in r["v3_c_reasons"].split(";") if reason),
            "b_flags": collections.Counter(flag for r in rows_out for flag in r["v3_b_flags"].split(";") if flag),
        },
        "pairs": {
            "total": len(pairs),
            "by_grade": collections.Counter(p["pair_grade"] for p in pairs),
            "c_reasons": collections.Counter(r for p in pairs for r in p["pair_c_reasons"].split(";") if r),
            "by_family_component_grade": collections.Counter(f'{p["family"]}|{p["component"]}|{p["pair_grade"]}' for p in pairs),
        },
        "registry_entries": len(registry),
        "pending_human_review_groups": len(pending),
        "pending_pair_count": sum(p["pair_grade"] == "C" for p in pairs),
        "unresolved_validation_messages": len(unresolved_messages),
        "unavailable_fields": len(field_restrictions),
        "field_restrictions_by_field": collections.Counter(r["field"] for r in field_restrictions.values()),
        "management_core_pending_reasons": {reason: sorted(arms) for reason, arms in management_core.items()},
        "triggers": triggers,
        "paper_status": "structure_error" if report.get("errors") else ("needs_patch" if triggers else "delivered_auto"),
        "boundary": "Automated mode: no human verification. Grades are rule outcomes, not certified accuracy. Numeric values are untouched.",
    }
    return {"summary": summary, "observations": rows_out, "pairs": pairs, "registry": registry,
            "pending": pending, "triggers": triggers, "unresolved_messages": unresolved_messages,
            "treatment_identity": field_policy.identity_audit(),
            "field_restrictions": [{**r, **{k: sorted(v) for k, v in r.items() if isinstance(v, set)}}
                                   for r in field_restrictions.values()]}


# --------------------------------------------------------------------------
# Pairs, registry, pending, triggers
# --------------------------------------------------------------------------
CA_ATTRIBUTES = (("tillage", "tillage_category"), ("residue", "residue_management"), ("rotation", "crop_diversity_category"))
CONTROL_LEVELS = {"tillage": {"CT", "conventional", "conventional_till"},
                  "residue": {"removed", "removal", "burned", "none", "no_residue"},
                  "rotation": {"monoculture", "continuous", "mono"}}
# Columns that legitimately differ with the CA component or only identify the arm.
NON_COFACTOR_PREFIXES = ("tillage_", "residue_", "cover_crop_", "rotation_", "species_richness", "crop_diversity",
                         "crop_sequence", "crop_establishment", "soil_inversion", "fallow_", "arm_", "is_default",
                         "classification_", "paper_id", "experiment_id", "herbicide_regime")


def _cofactor_columns(arms: dict) -> list[str]:
    columns = next(iter(arms.values()), {}).keys()
    return [c for c in columns if not c.startswith(NON_COFACTOR_PREFIXES)]


def _members(scope: dict) -> list[str]:
    try:
        return json.loads(scope.get("member_arm_ids") or "[]")
    except json.JSONDecodeError:
        return []


def _profile(arm_ids, arms):
    return {name: sorted({arms.get(a, {}).get(col, "") for a in arm_ids}) for name, col in CA_ATTRIBUTES}


def _other_profile(arm_ids, arms):
    cols = _cofactor_columns(arms)
    return sorted(tuple(arms.get(a, {}).get(c, "") for c in cols) for a in arm_ids)


UNKNOWN_LEVELS = {"unclear", "other", "mixed", ""}


def _contrast(a_ids, b_ids, arms):
    """Classify a pair of arm sets as a CA-vs-conventional contrast.

    The control side must be conventional tillage (all members CT). The
    treatment side must differ in at least one CA attribute (tillage, residue,
    rotation) and must not be less conservation-oriented on any attribute with
    known levels. Returns (component, control_is_b, issues); component is e.g.
    "tillage+residue", or "" when the pair is not such a contrast.
    """
    pa, pb = _profile(a_ids, arms), _profile(b_ids, arms)
    a_ct, b_ct = pa["tillage"] == ["CT"], pb["tillage"] == ["CT"]
    if not a_ct and not b_ct:
        return "", None, []
    if b_ct and not a_ct:
        candidates = [(True, pa, pb)]
    elif a_ct and not b_ct:
        candidates = [(False, pb, pa)]
    else:
        candidates = [(True, pa, pb), (False, pb, pa)]
    for control_is_b, treat, ctrl in candidates:
        differing = [name for name, _ in CA_ATTRIBUTES if treat[name] != ctrl[name]]
        if not differing:
            continue
        if any(set(treat[n]) & set(ctrl[n]) for n in differing):
            continue  # overlapping level sets: not a clean contrast
        issues, component, worse = [], [], False
        for name in differing:
            t_known = set(treat[name]) - UNKNOWN_LEVELS
            c_known = set(ctrl[name]) - UNKNOWN_LEVELS
            if not t_known or not c_known:
                issues.append(f"{name}_level_unclear")
                component.append(name + "?")
                continue
            t_ctrl_level = bool(t_known & CONTROL_LEVELS[name])
            c_ctrl_level = bool(c_known & CONTROL_LEVELS[name])
            if t_ctrl_level and not c_ctrl_level:
                worse = True
                break
            if t_ctrl_level == c_ctrl_level and name != "tillage":
                issues.append(f"{name}_direction_unclear")
            component.append(name)
        if worse or all(c.endswith("?") for c in component):
            continue
        if _other_profile(a_ids, arms) != _other_profile(b_ids, arms):
            issues.append("cointervention_differs")
        return "+".join(component), control_is_b, issues
    return "", None, []


def build_pairs(rows, data, config):
    arms = {r["arm_id"]: r for r in data["treatment_arms"]}
    scopes = {r["scope_id"]: r for r in data["arm_scopes"]}
    units = {arm_id: [arm_id] for arm_id in arms}
    for scope_id, scope in scopes.items():
        if scope.get("scope_type") == "marginal_mean":
            units[scope_id] = _members(scope)
    key_fields = ("v3_outcome_id", "outcome_name_reported", "crop_name", "measurement_year", "season_label",
                  "timepoint_within_year", "soil_depth_top_cm", "soil_depth_bottom_cm", "unit_reported",
                  "table_figure_id", "sampling_event_id")
    buckets = collections.defaultdict(list)
    for row in rows:
        if row["v3_scope"] != "in_scope" or row["arm_id"] not in units:
            continue
        dimensions=data.get('v32_pairing_dimensions',{}).get(row['arm_observation_id'],{})
        buckets[tuple(row.get(f, "") for f in key_fields) + (row.get("experiment_id", ""),json.dumps(dimensions,sort_keys=True))].append(row)
    pairs = []
    for members in buckets.values():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                sa, sb = scopes.get(a["arm_id"], {}), scopes.get(b["arm_id"], {})
                if sa.get("averaged_over_factors", "") != sb.get("averaged_over_factors", ""):
                    continue
                component, control_is_b, issues = _contrast(units[a["arm_id"]], units[b["arm_id"]], arms)
                if not component:
                    continue
                treatment, control = (a, b) if control_is_b else (b, a)
                grade = max(treatment["v3_grade"], control["v3_grade"], key=lambda g: GRADE_ORDER.get(g, 3))
                flags = sorted(set(filter(None, (treatment["v3_b_flags"] + ";" + control["v3_b_flags"]).split(";"))) | set(issues))
                c_reasons = set(filter(None, (treatment["v3_c_reasons"] + ";" + control["v3_c_reasons"]).split(";")))
                if "cointervention_differs" in issues:
                    grade = "C"
                    c_reasons.add("cointervention_differs")
                elif issues and grade == "A":
                    grade = "B"
                pairs.append({
                    "pair_id": treatment["paper_id"] + "_P" + hashlib.sha256(
                        json.dumps([treatment["experiment_id"], treatment["arm_observation_id"],
                                    control["arm_observation_id"]], separators=(",", ":")).encode("utf-8")).hexdigest()[:20],
                    "paper_id": treatment["paper_id"], "experiment_id": treatment["experiment_id"],
                    "family": treatment["v3_family"], "tier": treatment["v3_tier"], "component": component,
                    "outcome_id": treatment["v3_outcome_id"], "outcome_name_reported": treatment["outcome_name_reported"],
                    "crop_name": treatment["crop_name"], "measurement_year": treatment["measurement_year"],
                    "soil_depth_top_cm": treatment["soil_depth_top_cm"], "soil_depth_bottom_cm": treatment["soil_depth_bottom_cm"],
                    "unit_reported": treatment["unit_reported"], "table_figure_id": treatment["table_figure_id"],
                    "treatment_obs_id": treatment["arm_observation_id"], "control_obs_id": control["arm_observation_id"],
                    "treatment_source_pdf_page": treatment.get("source_pdf_page", ""),
                    "control_source_pdf_page": control.get("source_pdf_page", ""),
                    "treatment_unit": treatment["arm_id"], "control_unit": control["arm_id"],
                    "treatment_mean": treatment["mean_value"], "control_mean": control["mean_value"],
                    "treatment_n": treatment["v3_n"], "control_n": control["v3_n"],
                    "statistic_level": treatment["v3_statistic_level"],
                    "effect_cluster_id": treatment.get("effect_cluster_id", ""),
                    "pair_grade": grade, "pair_flags": ";".join(flags),
                    "pair_c_reasons": ";".join(sorted(c_reasons)),
                })
    # A treatment observation with at least one cofactor-matched control does not
    # also keep confounded pairs (e.g. different N rate); system comparisons with
    # no matched alternative stay as grade C so they remain visible.
    matched = {p["treatment_obs_id"] for p in pairs if "cointervention_differs" not in p["pair_flags"]}
    matched_controls = {p["control_obs_id"] for p in pairs if "cointervention_differs" not in p["pair_flags"]}
    pairs = [p for p in pairs if "cointervention_differs" not in p["pair_flags"]
             or (p["treatment_obs_id"] not in matched and p["control_obs_id"] not in matched_controls)]
    # Marginal-mean pairs that duplicate available cell-mean pairs for the same
    # outcome/crop/year/layer would double count the same plots: keep, but grade C.
    cell_keys = {(p["outcome_name_reported"], p["crop_name"], p["measurement_year"], p["soil_depth_top_cm"],
                  p["soil_depth_bottom_cm"], p["unit_reported"]) for p in pairs if p["statistic_level"] == "mean"}
    for p in pairs:
        key = (p["outcome_name_reported"], p["crop_name"], p["measurement_year"], p["soil_depth_top_cm"],
               p["soil_depth_bottom_cm"], p["unit_reported"])
        if p["statistic_level"] != "mean" and key in cell_keys:
            p["pair_grade"] = "C"
            p["pair_c_reasons"] = ";".join(sorted(set(filter(None, p["pair_c_reasons"].split(";"))) | {"superseded_by_cell_means"}))
    return pairs


def build_registry(rows, data, coverage_gaps, nonmean_gaps=()):
    groups = collections.OrderedDict()
    for row in rows:
        if row["v3_scope"] != "registry":
            continue
        key = (row["outcome_name_reported"], row.get("table_figure_id", ""), row.get("source_pdf_page", ""))
        entry = groups.setdefault(key, {"paper_id": row["paper_id"], "outcome_name_reported": key[0],
                                        "mapped_outcome_id": row["v3_outcome_id"], "table_figure_id": key[1],
                                        "source_pdf_page": key[2], "presentation": set(), "years": set(),
                                        "layers": set(), "crops": set(), "record_count": 0,
                                        "registry_status": "out_of_scope", "reason": "outside analysis scope v3"})
        entry["presentation"].add(row.get("data_location_type", ""))
        entry["years"].add(row.get("measurement_year", ""))
        if row.get("soil_depth_top_cm"):
            entry["layers"].add(f'{row["soil_depth_top_cm"]}-{row.get("soil_depth_bottom_cm", "")}')
        entry["crops"].add(row.get("crop_name", ""))
        entry["record_count"] += 1
    out = []
    for entry in groups.values():
        out.append({**entry, **{k: ";".join(sorted(v - {""})) for k, v in entry.items() if isinstance(v, set)}})
    inventory = {r["source_id"]: r for r in data["source_inventory"]}
    for source_id in coverage_gaps:
        src = inventory.get(source_id, {})
        out.append({"paper_id": src.get("paper_id", ""), "outcome_name_reported": src.get("outcome_family", ""),
                    "mapped_outcome_id": "", "table_figure_id": src.get("table_figure_id", source_id),
                    "source_pdf_page": src.get("source_pdf_page", ""), "presentation": src.get("source_kind", ""),
                    "years": "", "layers": "", "crops": "", "record_count": 0,
                    "registry_status": "in_scope_not_yet_extracted", "reason": f"{source_id}: in-scope source without linked observations"})
    for source_id in nonmean_gaps:
        src = inventory.get(source_id, {})
        out.append({"paper_id": src.get("paper_id", ""), "outcome_name_reported": src.get("outcome_family", ""),
                    "mapped_outcome_id": "", "table_figure_id": src.get("table_figure_id", source_id),
                    "source_pdf_page": src.get("source_pdf_page", ""), "presentation": src.get("source_kind", ""),
                    "years": "", "layers": "", "crops": "", "record_count": 0,
                    "registry_status": "in_scope_nonmean_retained",
                    "reason": f"{source_id}: non-mean source result kept in the non-mean register, not an arm mean"})
    for item in data.get("plan_registry", []):
        status = item.get("status") or "out_of_scope"
        out.append({"paper_id": data["arm_observations"][0]["paper_id"] if data["arm_observations"] else "",
                    "outcome_name_reported": str(item.get("name", "")), "mapped_outcome_id": "",
                    "table_figure_id": str(item.get("locator", "")), "source_pdf_page": str(item.get("page", "")),
                    "presentation": str(item.get("presentation", "")), "years": str(item.get("years", "")),
                    "layers": str(item.get("layers", "")), "crops": str(item.get("crops", "")), "record_count": 0,
                    "registry_status": status if status in ("out_of_scope", "in_scope_source_missing", "in_scope_not_yet_extracted") else "out_of_scope",
                    "reason": "registered by extraction plan (location only, values not extracted)"})
    for item in data.get("nonmean_register", []):
        name = " ".join(str(item.get(k, "")) for k in ("outcome", "definition", "quote"))
        family, tier = v3_scope.keyword_family(name)
        if tier not in ("main", "secondary"):
            continue
        fields = item.get("fields") or {}
        out.append({"paper_id": data["arm_observations"][0]["paper_id"] if data["arm_observations"] else "",
                    "outcome_name_reported": f'{family}: {item.get("outcome", "")}', "mapped_outcome_id": "",
                    "table_figure_id": item.get("locator", ""), "source_pdf_page": str(item.get("page", "")),
                    "presentation": "text", "years": "", "crops": "",
                    "layers": f'{fields.get("soil_depth_top_cm", "")}-{fields.get("soil_depth_bottom_cm", "")}' if fields.get("soil_depth_top_cm") else "",
                    "record_count": 1, "registry_status": "in_scope_nonmean_retained",
                    "reason": f'value {item.get("value", "")}; result_type {item.get("result_type", "")}; selector {json.dumps(item.get("selector", {}), ensure_ascii=False)}; statistic identity unresolved, not imported as arm mean'})
    return out


def build_pending(rows, coverage_gaps, data, nonmean_gaps=(), pairs=(), messages=(), paper_id=""):
    groups = collections.OrderedDict()
    by_id = {r["arm_observation_id"]: r for r in rows}

    def group(reason, row, level):
        key = (reason, row.get("v3_family", row.get("family", "")), row.get("outcome_name_reported", ""), row.get("table_figure_id", ""))
        if reason.startswith(("unclassified:", "validation_error:")):
            key = (reason, "", "", "")  # One validation root, even if it affects several outcome tables.
        entry = groups.setdefault(key, {"paper_id": row.get("paper_id", paper_id), "reason": reason, "family": key[1],
            "outcome_name_reported": key[2], "table_figure_id": key[3], "pages": set(),
            "observation_ids": set(), "pair_ids": set(), "message_ids": set(), "issue_levels": set(),
            "field_restriction_ids": set(), "dispositions": set()})
        entry["issue_levels"].add(level)
        return entry

    for row in rows:
        if row["v3_grade"] != "C":
            continue
        for reason in row["v3_c_reasons"].split(";"):
            entry = group(reason, row, "observation")
            entry["pages"].add(row.get("source_pdf_page", ""))
            entry["observation_ids"].add(row["arm_observation_id"])
    for pair in pairs:
        if pair["pair_grade"] != "C":
            continue
        for reason in filter(None, pair["pair_c_reasons"].split(";")):
            entry = group(reason, pair, "pair")
            entry["pair_ids"].add(pair["pair_id"])
            for key in ("treatment_obs_id", "control_obs_id"):
                oid = pair[key]
                entry["observation_ids"].add(oid)
                entry["pages"].add(by_id.get(oid, {}).get("source_pdf_page", ""))
    inventory = {r["source_id"]: r for r in data["source_inventory"]}
    for message in messages:
        targets = [by_id[i] for i in message["observation_ids"]]
        if message.get("disposition") == "field_unavailable":
            entry = group(message["reason"], {"paper_id": paper_id}, "field")
            entry["issue_levels"].add("validation")
            entry["dispositions"].add("field_unavailable")
            entry["message_ids"].add(message["message_id"])
            entry["field_restriction_ids"].update(message["field_restriction_ids"])
            entry["pages"].update(message.get("field_source_pages", []))
            entry["pair_ids"].update(message["pair_ids"])
            for row in targets:
                entry["observation_ids"].add(row["arm_observation_id"])
                entry["pages"].add(row.get("source_pdf_page", ""))
            dependency_reason = message["reason"].replace("field_unavailable:", "field_dependency_unresolved:", 1)
            dependent = set(message.get("dependency_blocked_observation_ids", []))
            for row in targets:
                if row["arm_observation_id"] in dependent:
                    dep = group(dependency_reason, row, "validation")
                    dep["field_restriction_ids"].update(message["field_restriction_ids"])
                    dep["message_ids"].add(message["message_id"])
                    dep["dispositions"].add("dependent_observation_blocked")
            for pair in pairs:
                if pair["pair_id"] in message.get("dependency_blocked_pair_ids", []) or dependent & {pair["treatment_obs_id"], pair["control_obs_id"]}:
                    dep = group(dependency_reason, pair, "validation")
                    dep["field_restriction_ids"].update(message["field_restriction_ids"])
                    dep["message_ids"].add(message["message_id"])
                    dep["dispositions"].add("dependent_pair_blocked")
            continue
        if message.get("disposition") == "source_pending":
            # A source coverage gap is one source-level cause even when its
            # linked observations span several outcomes, years or tables.
            for rid in message.get("linked_ids", []) or [""]:
                src = inventory.get(rid, {})
                context = {"paper_id": src.get("paper_id", paper_id), "table_figure_id": rid}
                entry = group(message["reason"], context, "source")
                entry["issue_levels"].add("validation")
                entry["message_ids"].add(message["message_id"])
                entry["pages"].add(src.get("source_pdf_page", ""))
                for row in targets:
                    entry["observation_ids"].add(row["arm_observation_id"])
                    entry["pages"].add(row.get("source_pdf_page", ""))
            continue
        if not targets:
            for rid in message.get("linked_ids", []):
                if rid in inventory:
                    src = inventory[rid]
                    targets.append({"paper_id": src.get("paper_id", paper_id),
                                    "table_figure_id": src.get("table_figure_id") or rid,
                                    "source_pdf_page": src.get("source_pdf_page", "")})
        targets = targets or [{"paper_id": paper_id}]
        for row in targets:
            entry = group(message["reason"], row, "validation")
            entry["message_ids"].add(message["message_id"])
            entry["pages"].add(row.get("source_pdf_page", ""))
            if message.get("impact_scope") == "comparison":
                entry["issue_levels"].add("comparison")
            if row.get("arm_observation_id"):
                entry["observation_ids"].add(row["arm_observation_id"])
        for pair in pairs:
            if pair["pair_id"] in message.get("pair_ids", []):
                entry = group(message["reason"], pair, "validation")
                entry["message_ids"].add(message["message_id"])
    out = [{**e, "pages": ";".join(sorted(e["pages"] - {""})),
            "record_count": len(e["observation_ids"]), "pair_count": len(e["pair_ids"]),
            "example_ids": ";".join(sorted(e["observation_ids"])[:5]),
            "observation_ids": json.dumps(sorted(e["observation_ids"])),
            "pair_ids": json.dumps(sorted(e["pair_ids"])), "message_ids": json.dumps(sorted(e["message_ids"])),
            "field_restriction_ids": json.dumps(sorted(e["field_restriction_ids"])),
            "dispositions": ";".join(sorted(e["dispositions"])),
            "issue_levels": ";".join(sorted(e["issue_levels"])),
            "suggested_options": OPTIONS.get(e["reason"].split(":")[0], "review source and choose: accept / correct / exclude")}
           for e in groups.values()]
    inventory = {r["source_id"]: r for r in data["source_inventory"]}
    for source_id in coverage_gaps:
        src = inventory.get(source_id, {})
        out.append({"paper_id": src.get("paper_id", ""), "reason": "coverage_gap", "family": src.get("outcome_family", ""),
                    "outcome_name_reported": "", "table_figure_id": src.get("table_figure_id", source_id),
                    "pages": src.get("source_pdf_page", ""), "record_count": 0, "example_ids": source_id,
                    "suggested_options": OPTIONS["coverage_gap"]})
    for source_id in nonmean_gaps:
        types = {r.get("result_type", "") for r in data["source_result_ledger"] if r.get("source_id") == source_id}
        if types and types <= STRUCTURAL_NONMEAN:
            continue  # ranges/differences can never become arm means: registry only
        src = inventory.get(source_id, {})
        out.append({"paper_id": src.get("paper_id", ""), "reason": "nonmean_in_scope_unresolved", "family": src.get("outcome_family", ""),
                    "outcome_name_reported": "", "table_figure_id": src.get("table_figure_id", source_id),
                    "pages": src.get("source_pdf_page", ""), "record_count": 0, "example_ids": source_id,
                    "suggested_options": OPTIONS["nonmean_in_scope_unresolved"]})
    for item in out:
        item.setdefault("issue_levels", "source")
        item.setdefault("pair_count", 0)
        item.setdefault("dispositions", "")
        for key in ("observation_ids", "pair_ids", "message_ids", "field_restriction_ids"):
            item.setdefault(key, "[]")
    return out


OPTIONS = {
    "unmapped_in_scope": "map to an existing outcome_id / add a reviewed mapping rule / keep separate",
    "total_carbon_requires_inorganic_evidence": "source states inorganic C negligible or removed -> SOC / TC and IC reported -> derive SOC / keep as total C",
    "som_kept_separate": "keep SOM separate / source states SOM = SOC x factor -> back-calculate SOC",
    "relative_contrast": "keep as reported contrast only (no arm means) / locate arm means in table",
    "relative_contrast_no_baseline": "keep as reported contrast only / identify comparison time and baseline",
    "depth_missing": "find layer bounds in methods/table / exclude",
    "n_missing": "find replicate count / exclude from replicate-weighted analysis",
    "implausible_value": "check unit and decimal against source / correct / exclude",
    "metric_not_allowed": "correct outcome_metric / keep separate",
    "treatment_scope_unknown": "identify treatment set / exclude",
    "mean_missing": "locate value / keep missing",
    "coverage_gap": "extract in-scope source / confirm source has no usable result",
    "nonmean_in_scope_unresolved": "confirm statistic identity (arm mean / marginal / descriptive) -> import as observation / keep in non-mean register",
    "cointervention_differs": "retain candidate as C / locate a source-supported cointervention-matched control",
    "superseded_by_cell_means": "retain marginal pair as C; trace overlapping cell-mean pairs before analysis",
}


def build_triggers(rows, report, coverage_gaps, config):
    fixable = set(config.get("triggers", {}).get("fixable_reasons", []))
    triggers = []
    if report.get("errors") and "structure_error" in fixable:
        triggers.append({"reason": "structure_error", "count": len(report["errors"]), "examples": report["errors"][:5]})
    counter = collections.Counter()
    examples = collections.defaultdict(list)
    for row in rows:
        for reason in row["v3_c_reasons"].split(";"):
            if reason in fixable:
                counter[reason] += 1
                if len(examples[reason]) < 8:
                    examples[reason].append({"id": row["arm_observation_id"], "page": row.get("source_pdf_page", ""),
                                             "table": row.get("table_figure_id", ""), "name": row["outcome_name_reported"]})
    for reason, count in counter.items():
        triggers.append({"reason": reason, "count": count, "examples": examples[reason]})
    if coverage_gaps and "in_scope_source_without_observations" in fixable:
        triggers.append({"reason": "in_scope_source_without_observations", "count": len(coverage_gaps), "examples": coverage_gaps[:8]})
    return triggers


def write_outputs(result: dict, output: Path) -> None:
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"{output} exists; triage never overwrites")
    output.mkdir(parents=True)
    obs = result["observations"]
    base_fields = list(obs[0].keys()) if obs else V3_COLUMNS
    write_csv(output / "v3_observations.csv", obs, base_fields)
    write_csv(output / "v3_core_observations.csv", [r for r in obs if r["v3_scope"] != "registry"], base_fields)
    reg_fields = ["paper_id", "outcome_name_reported", "mapped_outcome_id", "table_figure_id", "source_pdf_page",
                  "presentation", "years", "layers", "crops", "record_count", "registry_status", "reason"]
    write_csv(output / "v3_registry.csv", result["registry"], reg_fields)
    pair_fields = list(result["pairs"][0].keys()) if result["pairs"] else ["paper_id", "family", "pair_grade"]
    write_csv(output / "v3_pairs.csv", result["pairs"], pair_fields)
    write_csv(output / "pending_human_review.csv", result["pending"], PENDING_FIELDS)
    save_json(output / "v3_unresolved_messages.json", result.get("unresolved_messages", []))
    restrictions = [{**r, **{k: json.dumps(v, ensure_ascii=False) for k, v in r.items() if isinstance(v, (list, bool))}}
                    for r in result.get("field_restrictions", [])]
    write_csv(output / "v3_field_restrictions.csv", restrictions, field_eligibility.FIELDS)
    save_json(output / "v3_treatment_identity.json", result.get("treatment_identity", {}))
    save_json(output / "v3_triggers.json", result["triggers"])
    save_json(output / "v3_triage_summary.json", result["summary"])


def triage_batch(root: Path, output: Path, config: dict | None = None) -> dict:
    """Triage every paper folder under root (validator run fresh) into output/<paper_id>/."""
    from validate_extraction import validate_paper
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"{output} exists; triage never overwrites")
    output.mkdir(parents=True)
    papers, all_pairs, all_pending = [], [], []
    for folder in sorted(p for p in Path(root).iterdir() if p.is_dir() and re.fullmatch(r"[A-Z]\d{4,6}", p.name)):
        if not (folder / "arm_observations.csv").is_file():
            papers.append({"paper_id": folder.name, "paper_status": "no_core_tables"})
            continue
        report = validate_paper(folder)
        result = triage(folder.resolve(), report, config)
        write_outputs(result, output / folder.name)
        s = result["summary"]
        papers.append({"paper_id": s["paper_id"], "paper_status": s["paper_status"], "legacy": s["legacy_counts"],
                       "root_causes": s["root_cause_counts"], "observations": s["observations"]["total"],
                       "by_scope": s["observations"]["by_scope"],
                       "grades": s["observations"]["grades_in_scope_and_auxiliary"],
                       "c_reasons": s["observations"]["c_reasons"], "pairs": s["pairs"]["total"],
                       "pending_groups": s["pending_human_review_groups"],
                       "triggers": [t["reason"] for t in s["triggers"]]})
        all_pairs.extend(result["pairs"])
        all_pending.extend(result["pending"])
    totals = {
        "papers": len(papers),
        "legacy_blockers": sum(p.get("legacy", {}).get("blockers", 0) for p in papers),
        "legacy_errors": sum(p.get("legacy", {}).get("errors", 0) for p in papers),
        "observations": sum(p.get("observations", 0) for p in papers),
        "in_scope_grades": dict(sum((collections.Counter(p.get("grades", {})) for p in papers), collections.Counter())),
        "pairs": len(all_pairs),
        "pairs_by_grade": dict(collections.Counter(p["pair_grade"] for p in all_pairs)),
        "pending_groups": len(all_pending),
        "papers_needing_patch": [p["paper_id"] for p in papers if p.get("paper_status") == "needs_patch"],
        "papers_structure_error": [p["paper_id"] for p in papers if p.get("paper_status") == "structure_error"],
    }
    if all_pairs:
        write_csv(output / "batch_pairs.csv", all_pairs, list(all_pairs[0].keys()))
    write_csv(output / "batch_pending_human_review.csv", all_pending,
              PENDING_FIELDS)
    summary = {"format": "ca_v3_triage_batch_1", "root": str(root), "totals": totals, "papers": papers}
    save_json(output / "batch_summary.json", summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input-dir", type=Path, help="delivered paper folder (five tables + sidecars)")
    parser.add_argument("--batch-dir", type=Path, help="folder whose subfolders are paper deliveries")
    parser.add_argument("--validation", type=Path, help="existing full_validation.json; default: run validate_paper")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    config = v3_scope.load_config(str(args.config)) if args.config else v3_scope.load_config()
    if args.batch_dir:
        summary = triage_batch(args.batch_dir, args.output_dir, config)
        print(json.dumps(summary["totals"], ensure_ascii=False))
        return 0
    if not args.input_dir:
        parser.error("--input-dir or --batch-dir required")
    if args.validation:
        report = json.loads(args.validation.read_text(encoding="utf-8-sig"))
    else:
        from validate_extraction import validate_paper
        report = validate_paper(args.input_dir)
    result = triage(args.input_dir.resolve(), report, config)
    write_outputs(result, args.output_dir)
    s = result["summary"]
    print(json.dumps({"paper_id": s["paper_id"], "paper_status": s["paper_status"], "legacy": s["legacy_counts"],
                      "root_causes": s["root_cause_counts"], "grades": s["observations"]["grades_in_scope_and_auxiliary"],
                      "pairs": s["pairs"]["total"], "pending_groups": s["pending_human_review_groups"],
                      "triggers": [t["reason"] for t in s["triggers"]]}, ensure_ascii=False))
    return 2 if s["paper_status"] == "structure_error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
