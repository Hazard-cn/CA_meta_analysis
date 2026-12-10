"""Typed semantic plans, source-cell statistics, and local evidence expansion.

The model supplies source judgments once. This module checks schemas before
writing, preserves unresolved expressions, and synchronizes provenance locally.
It never guesses n, author intent, an effect size, or independent human review.
"""
from __future__ import annotations
import argparse, copy, csv, hashlib, itertools, json, re
from pathlib import Path
from compile_semantics import materialize, load, digest, normalize, CORE
from shared_evidence import canonical, fingerprint, read_csv
from source_uncertainty import binding_for
from external_table_sources import load_packet, validate_evidence as external_evidence, labeled_statistic_components

PACKAGE = Path(__file__).resolve().parents[1]
NUMERIC = re.compile(r"^([+\-−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?)([A-Za-z*•·†]*)$")

def write_json(path, data):
    with Path(path).open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def write_csv(path, rows, fields):
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)

def enum_schema():
    rows = read_csv(PACKAGE / "codebook/variable_codebook.csv")[1]
    return {(r["table"], r["variable"]): r for r in rows}

def plan_field_sets(plan):
    yield "papers", plan.get("paper", {}).get("fields", {}), "/paper/fields"
    for i, e in enumerate(plan.get("experiments", [])):
        yield "experiments", e.get("fields", {}), f"/experiments/{i}/fields"
        yield "treatment_arms", e.get("arm_defaults", {}), f"/experiments/{i}/arm_defaults"
        for j, f in enumerate(e.get("factors", [])):
            for k, level in enumerate(f.get("levels", [])):
                yield "treatment_arms", level.get("fields", {}), f"/experiments/{i}/factors/{j}/levels/{k}/fields"
    for name in ("samples", "contexts", "outcomes"):
        for key, item in plan.get(name, {}).items():
            yield "arm_observations", item.get("fields", {}), f"/{name}/{key}/fields"
    for name in ("table_groups", "text_results"):
        for i, item in enumerate(plan.get(name, [])):
            yield "arm_observations", item.get("fields", {}), f"/{name}/{i}/fields"
            for child in ("rows", "columns"):
                for j, value in enumerate(item.get(child, [])):
                    yield "arm_observations", value.get("fields", {}), f"/{name}/{i}/{child}/{j}/fields"
    for i, item in enumerate(plan.get("comparisons", [])):
        yield "comparisons", item.get("fields", {}), f"/comparisons/{i}/fields"

def validate_plan_fields(plan):
    schema = enum_schema()
    problems = []
    for table, fields, path in plan_field_sets(plan):
        if not isinstance(fields, dict):
            problems.append({"path": path, "problem": "fields must be an object"})
            continue
        for key, value in fields.items():
            rule = schema.get((table, key))
            if rule is None:
                problems.append({"path": path + "/" + key, "problem": "unknown field"})
                continue
            if isinstance(value, (dict, list, bool)) or value is None:
                problems.append({"path": path + "/" + key, "problem": "use a scalar string or number; missing is empty string"})
                continue
            if str(value) and rule["data_type"] == "categorical" and "|" in rule["allowed_values_or_range"]:
                choices = rule["allowed_values_or_range"].split("|")
                if str(value) not in choices:
                    problems.append({"path": path + "/" + key, "problem": "invalid enum", "value": value, "allowed": choices})
    for i, e in enumerate(plan.get("experiments", [])):
        baseline = [k for k, v in e.get("fields", {}).items() if k.startswith("baseline_")
                    and str(v) not in ("", "unknown", "unclear", "not_reported", "not_applicable")]
        if baseline:
            proof = e.get("baseline_justification", {})
            if proof.get("timing_relation") != "pretreatment_explicit" or not proof.get("evidence"):
                problems.append({"path": f"/experiments/{i}", "problem": "baseline values need explicit pretreatment source support; otherwise preserve site properties in metadata_facts", "fields": baseline})
    if problems:
        raise ValueError(canonical({"plan_field_errors": problems}))

def check_source_evidence(paper, evidence):
    page = evidence.get("page")
    if type(page) is not int or page < 1:
        raise ValueError("Evidence needs a physical PDF page integer")
    if not (Path(paper) / f"source/pages/page_{page:04d}.png").is_file():
        raise ValueError("Evidence page image absent")
    if not evidence.get("locator") or not evidence.get("quote"):
        raise ValueError("Evidence locator and original quote or labelled paraphrase required")
    from v32_body_sources import validate_union
    if validate_union(evidence):
        for fragment in evidence['evidence_set']:
            check_source_evidence(paper,fragment)
        return page
    if external_evidence(paper, evidence):
        return page
    from v32_body_sources import validate as validate_body_evidence
    if validate_body_evidence(paper,evidence):
        return page
    if evidence.get("exact_quote") is True:
        body = (Path(paper) / f"source/text/page_{page:04d}.txt").read_text(encoding="utf-8-sig")
        if normalize(str(evidence["quote"])) not in normalize(body):
            from v32_source_evidence import exact_quote_in_v32_pdf
            if not exact_quote_in_v32_pdf(paper, page, str(evidence["quote"])):
                raise ValueError(f"Exact quote not found on page {page}")
    return page

def apply_review(plan, review, paper, validate_fields=True):
    """Preconditioned JSON-pointer edits; every scientific edit cites a source."""
    if review.get("input_plan_sha256") != fingerprint(plan):
        raise ValueError("Review is for a different initial semantic plan")
    result = copy.deepcopy(plan)
    logs = []
    for p in review.get("patches", []):
        path = p.get("path", "")
        if not path.startswith("/") or path in ("/paper_id", "/packet_sha256", "/external_table_package_sha256", "/viewed_pages", "/figure_pages"):
            raise ValueError("Protected/invalid plan patch path")
        if p.get("op") not in ("replace", "add", "remove") or not p.get("reason"):
            raise ValueError("Patch operation and reason required")
        check_source_evidence(paper, p["evidence"])
        keys = [s.replace("~1", "/").replace("~0", "~") for s in path[1:].split("/")]
        target = result
        for key in keys[:-1]:
            target = target[int(key)] if isinstance(target, list) else target[key]
        key = int(keys[-1]) if isinstance(target, list) and keys[-1] != "-" else keys[-1]
        exists = (key != "-" and 0 <= key < len(target)) if isinstance(target, list) else key in target
        old = target[key] if exists else None
        if p["op"] in ("replace", "remove") and (not exists or old != p.get("old_value")):
            raise ValueError("Patch old-value precondition failed: " + path)
        if p["op"] == "add" and exists:
            raise ValueError("add cannot overwrite an existing field; use replace with old_value")
        if p["op"] == "remove":
            if isinstance(target, list):
                target.pop(key)
            else:
                del target[key]
        elif isinstance(target, list) and p["op"] == "add":
            if key != "-":
                raise ValueError("Append list items using /-; avoid shifting existing identities")
            target.append(p["value"])
        else:
            target[key] = p["value"]
        logs.append({"path": path, "old_value": old, "new_value": p.get("value"),
                     "operation": p["op"], "reason": p["reason"], "evidence": p["evidence"]})
    if validate_fields:validate_plan_fields(result)
    return result, logs

def review_targets(plan):
    targets = []
    for name in ("table_groups", "text_results", "statistics_groups", "metadata_facts", "management_rules"):
        targets.extend(f"{name}/{i}" for i in range(len(plan.get(name, []))))
    for name in ("samples", "outcomes", "contexts"):
        targets.extend(f"{name}/{key}" for key in plan.get(name, {}))
    targets += ["paper", "experiments", "comparisons", "source_limitations", "text_statistics", "narrative_inventory"]
    if plan.get("missing_metadata_rules"):
        targets += ["missing_metadata_rules"]
    return targets

def verify_review_coverage(plan, review, paper):
    declared = review.get("reviewed_targets", [])
    if len(declared) != len(set(declared)):
        raise ValueError("Duplicate source review target declaration")
    expected = set(review_targets(plan))
    missing = sorted(expected - set(declared))
    invalid = sorted(set(declared) - expected)
    pages = review.get("page_reviews", [])
    actual = [x.get("page") for x in pages if x.get("note") and x.get("reviewed") is True]
    expected_pages = list(range(1, load(Path(paper) / "semantic_input/source_lines.json")["pages"] + 1))
    if sorted(actual) != expected_pages or len(actual) != len(set(actual)):
        missing.append("page-by-page source review declarations")
    if review.get("review_kind") != "model_semantic_source_review":
        missing.append("honest model review kind")
    for finding in review.get("remaining_findings", []):
        if finding.get("category") not in (
                "source_unreported", "source_conflict", "interface_hold",
                "needs_external_review", "fixable"):
            raise ValueError("Unknown remaining-finding category")
        if not finding.get("reason"):
            raise ValueError("Remaining finding needs a reason")
        check_source_evidence(paper, finding["evidence"])
        if finding["category"] == "fixable":
            missing.append("Source-resolvable remaining finding: " + finding["reason"])
    if invalid:
        raise ValueError("Unknown source review targets: " + canonical(invalid))
    return {"required_targets": len(expected), "declared_targets": len(declared),
            "missing": missing, "source_review_declared_complete": not missing,
            "independent_human_review": False}

def expand_statistics(paper, plan):
    packet = load_packet(paper, plan)
    mean_cells = {(r["line"], c["index"]) for g in plan.get("table_groups", [])
                  for r in g["rows"] for c in g["columns"]}
    uncertainty_cells = set()
    for group in plan.get("table_groups", []):
        for row in group["rows"]:
            for column in group["columns"]:
                binding = binding_for(group, row, column)
                if isinstance(binding, dict) and binding.get("mode") == "separate_cell":
                    uncertainty_cells.add((binding.get("line"), binding.get("index")))
    overrides = {}
    for o in plan.get("glyph_overrides", []):
        key = (o["line"], o["index"])
        if key in overrides:
            raise ValueError("Duplicate glyph override")
        original = packet["rows"][o["line"]]["cells"][o["index"]]["raw"]
        if packet["rows"][o["line"]].get("origin") == "external_table":
            raise ValueError("Accepted external glyphs are immutable; supply a new source package for corrections")
        first, second = NUMERIC.fullmatch(original), NUMERIC.fullmatch(o["raw"])
        if not first or not second or first.group(1) != second.group(1):
            raise ValueError("Glyph override may preserve numeric value and only repair a source-read marker")
        check_source_evidence(paper, o["evidence"])
        if o["evidence"]["page"] != packet["rows"][o["line"]]["page"]:
            raise ValueError("Glyph override evidence is on another page")
        overrides[key] = o
    output, seen, counts = [], set(), {}
    for i, group in enumerate(plan.get("statistics_groups", [])):
        check_source_evidence(paper, group["evidence"])
        for row in group["rows"]:
            line = packet["rows"][row["line"]]
            for col in group["columns"]:
                index = col["index"]
                if type(index) is not int or not 0 <= index < len(line["cells"]):
                    raise ValueError("Statistics cell index out of range")
                key = (row["line"], index)
                if key in mean_cells or key in uncertainty_cells:
                    raise ValueError("One source cell cannot be both a treatment result and comparison statistic")
                if key in seen:
                    raise ValueError("Statistical source cell selected twice")
                seen.add(key)
                raw = overrides.get(key, {}).get("raw", line["cells"][index]["raw"])
                if line["cells"][index].get("origin") == "external_table" and line["cells"][index].get("slot_status") != "anchor":
                    raise ValueError("Covered/missing external cell cannot supply a statistic")
                compound = (labeled_statistic_components(raw)
                            if line["cells"][index].get("origin") == "external_table" else None)
                # A standalone star is a printed significance marker, never a
                # numeric result, SD or inferred p-value. Preserve it verbatim.
                marker_only = bool(re.fullmatch(r"\s*\$?\s*\*{1,3}\s*\$?\s*[a-z]?\s*", raw))
                opaque_comparison = (line['cells'][index].get('origin')=='external_table' and
                    bool(re.search(r'\bLSD\s*[:=]\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)',raw,re.IGNORECASE)))
                if raw.lower() != "ns" and NUMERIC.fullmatch(raw) is None and not compound and not marker_only and not opaque_comparison:
                    raise ValueError("Statistics must retain a source numeric/significance expression or ns: " +
                                     canonical({"group": i, "line": row["line"], "index": index, "raw": raw}))
                item = {
                    "source_table": group["table"], "source_pdf_page": str(line["page"]),
                    "row": row.get("label", line["text"]),
                    "comparison": col.get("comparison") or row.get("comparison") or group.get("comparison", ""),
                    "outcome": col.get("outcome") or row.get("outcome") or group.get("outcome", ""),
                    "raw": raw, "statistic_type": col.get("statistic_type", group.get("statistic_type", "comparison_statistic")),
                    "source_line": row["line"], "source_cell_index": str(index),
                    "evidence_image": f"source/pages/page_{line['page']:04d}.png",
                    "source_locator": group["evidence"]["locator"],
                    "source_quote": group["evidence"]["quote"],
                    "plan_target": f"statistics_groups/{i}", "review_status": "source_mapped",
                    "note": "Not arm SD/SE. Raw number is from frozen source token; explicit glyph repair is separately logged.",
                }
                if not item["comparison"] or not item["outcome"]:
                    raise ValueError("Statistic comparison and outcome scope must be explicit")
                if opaque_comparison and not compound:
                    item['note'] += ' Compound comparison cell retained verbatim and uninterpreted; no numeric components, p thresholds, SD/SE or scope inferred.'
                output.append(item)
                counts[group["table"]] = counts.get(group["table"], 0) + 1
    expected = plan.get("statistics_expected_counts")
    if (not isinstance(expected, dict) or any(type(n) is not int or n < 0 for n in expected.values()) or
            counts != {name:n for name,n in expected.items() if n != 0}):
        raise ValueError("Statistics coverage must match separately source-counted per-table expectations: " +
                         canonical({"actual": counts, "expected": expected}))
    unused = set(overrides) - seen
    if unused:
        raise ValueError("Glyph override does not bind a selected statistic")
    return output

def expand_management(paper, plan, output):
    """Explicit reviewed rules -> original arm/period/dimension contract."""
    from management_contract import _scoped_periods, DIMENSIONS, FORMAT, PERIOD
    data = {n: read_csv(Path(output) / (n + ".csv"))[1]
            for n in ("papers", "treatment_arms", "arm_observations", "arm_scopes")}
    arms = {x["arm_id"]: x for x in data["treatment_arms"]}
    periods, unresolved = _scoped_periods(data, arms)
    factors = {}
    for ei, exp in enumerate(plan["experiments"], 1):
        names = [f["name"] for f in exp["factors"]]
        for ai, levels in enumerate(itertools.product(*(f["levels"] for f in exp["factors"])), 1):
            factors[f'{plan["paper_id"]}_E{ei:02d}_A{ai:02d}'] = {
                "experiment": exp["key"],
                "selector": dict(zip(names, (x["code"] for x in levels)))}
    render = load(Path(paper) / "source/render_manifest.json")
    rules = plan.get("management_rules", [])
    sources = {}
    for i, rule in enumerate(rules):
        if rule.get("dimension") not in DIMENSIONS or rule.get("status") not in (
                "reported", "source_pending", "not_reported", "not_applicable"):
            raise ValueError("Invalid management dimension/status")
        page = check_source_evidence(paper, rule["evidence"])
        sources[i] = {"physical_page": page, "locator": rule["evidence"]["locator"],
                      "source_quote": rule["evidence"]["quote"],
                      "source_pdf_sha256": render["pdf_sha256"],
                      "page_image": f"source/pages/page_{page:04d}.png",
                      "page_image_sha256": digest(Path(paper) / f"source/pages/page_{page:04d}.png")}
    records, missing = [], []
    def matches(value, criterion):
        return value in criterion if isinstance(criterion, list) else value == criterion
    for aid in sorted(periods):
        for period in sorted(periods[aid]):
            for dimension in DIMENSIONS:
                candidates = []
                for i, rule in enumerate(rules):
                    if rule["dimension"] != dimension or rule["experiment"] != factors[aid]["experiment"]:
                        continue
                    if not all(k in factors[aid]["selector"] and matches(factors[aid]["selector"][k], v)
                               for k, v in rule.get("selector", {}).items()):
                        continue
                    pd = dict(zip(PERIOD, period))
                    from v32_record_semantics import year_matches
                    if not all(k in pd and (year_matches(pd[k],v) if plan.get('v32_semantic_compilation') and k=='measurement_year' else matches(pd[k], v)) for k, v in rule.get("period", {}).items()):
                        continue
                    candidates.append((len(rule.get("selector", {})) + len(rule.get("period", {})), i, rule))
                if not candidates:
                    missing.append({"arm_id": aid, "period": period, "dimension": dimension})
                    continue
                best = max(x[0] for x in candidates)
                chosen = [x for x in candidates if x[0] == best]
                if len(chosen) != 1:
                    raise ValueError("Overlapping equally specific management rules: " +
                                     canonical({"arm_id": aid, "period": period, "dimension": dimension,
                                                "rules": [x[1] for x in chosen]}))
                _, i, rule = chosen[0]
                value = str(rule.get("value_reported", ""))
                if rule.get("value_from_arm"):
                    if rule["value_from_arm"] not in arms[aid]:
                        raise ValueError("Unknown arm field in management rule")
                    value = arms[aid][rule["value_from_arm"]]
                if rule["status"] != "reported" and value:
                    raise ValueError("Pending/unreported management cannot carry a known value")
                if rule["status"] == "reported" and not value:
                    raise ValueError("Reported management needs an explicit source value")
                record = {"arm_id": aid, **dict(zip(PERIOD, period)),
                          "dimension": dimension, "status": rule["status"],
                          "value_reported": value, "unit_reported": rule.get("unit", ""),
                          "basis": rule.get("basis", ""), "reason": rule.get("reason", ""),
                          "source": sources[i], "source_shared_rule": f"management_rules/{i}"}
                if rule.get("comparison_key"):
                    record.update(comparison_key=rule["comparison_key"],
                                  comparison_definition=rule.get("comparison_definition", ""))
                records.append(record)
    write_json(Path(output) / "management_evidence.json", {
        "format": FORMAT, "semantic_contract_version": 1, "paper_id": plan["paper_id"],
        "coverage_status": "source_pending" if missing or any(r["status"] == "source_pending" for r in records) else "complete",
        "records": records, "source_accuracy_verified": False, "analysis_ready": False})
    coverage = {"required_slots": sum(len(p) for p in periods.values()) * len(DIMENSIONS),
                "generated_slots": len(records), "missing_rule_slots": missing,
                "unresolved_scope_observations": unresolved,
                "shared_rules": len(rules), "all_slots_source_disposed": not missing and not unresolved}
    write_json(Path(output) / "management_expansion_coverage.json", coverage)
    return coverage

def expand_nonmeans(paper, plan, output):
    """Use existing nonmean contracts; unsupported author expressions stay raw."""
    from repair_contracts import NONMEAN_TYPES
    headers, ledger = read_csv(Path(output) / "source_result_ledger.csv")
    inv_header, inventory = read_csv(Path(output) / "source_inventory.csv")
    payloads, pending = [], []
    for i, item in enumerate(plan.get("text_results", [])):
        if item.get("interpretation_resolved", True) and item["result_type"] in (
                "mean", "composition_ratio", "relative_contrast"):
            continue
        kind = item["result_type"]
        if kind not in NONMEAN_TYPES or not item.get("interpretation_resolved", True) or not item.get("payload"):
            pending.append({"plan_target": f"text_results/{i}", "kind": kind,
                            "reason": ("source interpretation unresolved" if not item.get("interpretation_resolved", True)
                                       else "unsupported nonmean type retained in full source register" if kind not in NONMEAN_TYPES
                                       else "typed nonmean payload still needed"),
                            "source": item})
            continue
        page = check_source_evidence(paper, item)
        oid = item["outcome"]
        fields = dict(plan["outcomes"][oid]["fields"])
        sample_key = plan["outcomes"][oid].get("sample")
        if sample_key:
            fields.update(plan["samples"][sample_key]["fields"])
        for ck in item.get("contexts", []):
            fields.update(plan["contexts"][ck]["fields"])
        fields.update(item.get("fields", {}))
        source_id = f'{plan["paper_id"]}_NONMEAN_SRC{i:04d}'
        image = f"source/pages/page_{page:04d}.png"
        inventory.append({k: "" for k in inv_header} | {
            "source_id": source_id, "paper_id": plan["paper_id"], "source_pdf_page": str(page),
            "table_figure_id": item["locator"], "source_kind": "text", "outcome_family": "multiple",
            "in_scope": "yes", "expected_observation_count": "0", "coverage_status": "partial",
            "evidence_image": image, "review_status": "reviewed", "notes": "Typed nonmean retained in source ledger; no independent arm mean invented."})
        rid = f'{plan["paper_id"]}_NM{i:04d}'
        depth = (str(fields.get("soil_depth_top_cm", "")) + "-" + str(fields.get("soil_depth_bottom_cm", ""))
                 if fields.get("soil_depth_top_cm", "") != "" else "not_applicable: not a soil layer result")
        raw = str(item["value"])
        if kind == "range" and NUMERIC.fullmatch(raw):
            raise ValueError("Range value must preserve the full original range expression, not one scalar endpoint")
        value = "" if kind == "range" else str(item["payload"].get("value", ""))
        row = {k: "" for k in headers} | {
            "result_id": rid, "source_id": source_id, "paper_id": plan["paper_id"],
            "source_locator": item["locator"], "evidence_image": image,
            "value_raw": raw, "value_reported": value, "unit_reported": fields["unit_reported"],
            "result_type": kind, "approximate": "yes" if item.get("approximate") is True else "no",
            "denominator": item.get("denominator") or "not_applicable: source-reported nonmean",
            "definition_id": plan["paper_id"] + "_NONMEAN_" + str(i),
            "measurement_basis": item.get("definition", fields["outcome_name_reported"]),
            "measurement_method": fields.get("measurement_method") or "not reported explicitly",
            "treatment_scope_id": "source_scope:" + canonical({
                "experiment": item.get("experiment"), "selector": item.get("selector", {}),
                "domain": item.get("domain", {}), "definition": item.get("definition", ""),
                "denominator": item.get("denominator", ""), "payload": item["payload"]}),
            "time_basis": "; ".join(str(fields[k]) for k in (
                "measurement_year", "measurement_start_date", "measurement_end_date") if fields.get(k))
                or item.get("time_basis") or "not reported explicitly",
            "depth_basis": depth, "statistic_level": "reported nonmean",
            "disposition": "nonmean", "review_status": "reviewed",
            "reviewer": "codex_source_semantic_plan", "notes": "Typed source expression, never a treatment mean."}
        if plan.get('v32_semantic_compilation'):
            from v32_record_semantics import resolve,time_identity
            semantic=resolve(plan,oid,item.get('table','Results text'),None,item.get('contexts',[]),fields,
                             lambda e:check_source_evidence(paper,e),kind)
            row['time_basis']=time_identity(fields,semantic,item.get('time_basis') or 'not reported explicitly')
        ledger.append(row)
        payloads.append({"result_id": rid, "result_type": kind, "source_locator": item["locator"],
                         "evidence_image": image, "review_status": "reviewed",
                         "reviewer": "codex_source_semantic_plan", "source_value_raw": raw,
                         "unit": fields["unit_reported"], "payload": item["payload"],
                         "source_quote": item["quote"]})
    write_csv(Path(output) / "source_result_ledger.csv", ledger, headers)
    write_csv(Path(output) / "source_inventory.csv", inventory, inv_header)
    write_json(Path(output) / "nonmean_source_evidence.json", {"version": "1", "records": payloads})
    write_json(Path(output) / "nonmean_interface_pending.json", pending)
    from repair_contracts import validate_nonmean
    errors, blockers = [], []
    for row in ledger:
        if row["result_type"] in NONMEAN_TYPES:
            validate_nonmean(Path(output), row, errors, blockers,
                             lambda path, label: (Path(paper) / path).is_file())
    if errors or blockers:
        raise ValueError(canonical({"nonmean_plan_errors": errors, "nonmean_plan_blockers": blockers}))
    return pending

def augment(paper, plan, output, review=None):
    output, paper = Path(output), Path(paper)
    stats = expand_statistics(paper, plan)
    write_csv(output / "table_comparison_statistics.csv", stats,
              list(stats[0]) if stats else ["source_table", "source_pdf_page", "row", "comparison", "outcome", "raw"])
    compound_stats = [{**row, "components": labeled_statistic_components(row["raw"]),
                       "external_table_package_sha256": plan["external_table_package_sha256"],
                       "derived_sd_se": False}
                      for row in stats if row["source_line"].startswith("xt_") and labeled_statistic_components(row["raw"])]
    if compound_stats:
        write_json(output / "external_statistic_components.json", compound_stats)
    metadata = []
    for i, fact in enumerate(plan.get("metadata_facts", [])):
        page = check_source_evidence(paper, fact["evidence"])
        for key in ("field", "reported_value", "scope"):
            if not str(fact.get(key, "")).strip():
                raise ValueError("Metadata fact requires " + key)
        metadata.append({"field": fact["field"], "reported_value": str(fact["reported_value"]),
                         "unit": str(fact.get("unit", "")), "scope": str(fact["scope"]),
                         "source_pdf_page": str(page), "source_locator": fact["evidence"]["locator"],
                         "source_quote": fact["evidence"]["quote"],
                         "evidence_image": f"source/pages/page_{page:04d}.png",
                         "plan_target": f"metadata_facts/{i}", "review_status": "source_mapped"})
    write_csv(output / "metadata_source_review.csv", metadata,
              list(metadata[0]) if metadata else ["field", "reported_value", "unit", "scope", "source_pdf_page", "source_locator", "source_quote"])
    for item in plan.get("text_statistics", []):
        check_source_evidence(paper, item["evidence"])
        if not item.get("reported_value") or not item.get("scope"):
            raise ValueError("Text statistic requires original value and scope")
    write_json(output / "text_comparison_statistics.json", plan.get("text_statistics", []))
    inventory = plan.get("narrative_inventory", [])
    if sorted(x.get("page", 0) for x in inventory) != list(range(1, len(plan["viewed_pages"]) + 1)):
        raise ValueError("Every page needs a current-study narrative/metadata census, including explicit non-result pages")
    if any(not x.get("scope") or not x.get("disposition") for x in inventory):
        raise ValueError("Narrative page census needs actual scope and disposition")
    write_json(output / "narrative_page_census.json", inventory)
    write_json(output / "glyph_source_overrides.json", plan.get("glyph_overrides", []))
    write_json(output / "narrative_repetitions.json", plan.get("narrative_repetitions", []))
    # Original raw text expressions are retained even where the legacy ledger
    # cannot yet legally represent them. No invented AO or in-scope exclusion.
    write_json(output / "full_source_nonmean_register.json", [
        {"plan_target": f"text_results/{i}", **x} for i, x in enumerate(plan.get("text_results", []))
        if not x.get("interpretation_resolved", True) or
        x["result_type"] not in ("mean", "composition_ratio", "relative_contrast")])
    facts = load(output / "expanded_source_facts.json")
    from shared_local_sync import dependency_ids, missing_metadata
    cheaders, comparisons = read_csv(output / "comparisons.csv")
    dependency_changes = dependency_ids(comparisons)
    write_csv(output / "comparisons.csv", comparisons, cheaders)
    aheaders, observations = read_csv(output / "arm_observations.csv")
    schema = enum_schema()
    reasons = set(schema[("arm_observations", "missing_reason")]["allowed_values_or_range"].split("|")) - {""}
    generated, missing_links = missing_metadata(
        observations, facts, plan.get("missing_metadata_rules", []),
        lambda e: check_source_evidence(paper, e), reasons, plan.get('missing_metadata_fields',[]),bool(plan.get('v32_semantic_compilation')))
    mheaders, existing_metadata = read_csv(output / "metadata_evidence.csv")
    reason_sync=[]
    if plan.get('v32_semantic_compilation'):
        indexed={r['arm_observation_id']:r for r in observations};touched={x['record_id'] for x in missing_links}
        for record in existing_metadata:
            if record['table']=='arm_observations' and record['field']=='missing_reason' and record['record_id'] in touched:
                actual=indexed[record['record_id']]['missing_reason']
                if record['normalized_value']!=actual:
                    reason_sync.append({'record_id':record['record_id'],'old_value':record['normalized_value'],'new_value':actual,
                        'original_evidence':dict(record),'reason':'Several field-specific missing states coexist; original unscoped reason retained, no missing value filled'})
                    record['normalized_value']=actual
                    record['definition']+='; Local combined missing-state label; individual reasons retained in local_field_sync_log.'
    existing_keys = {(x["table"], x["record_id"], x["field"]) for x in existing_metadata}
    if any((x["table"], x["record_id"], x["field"]) in existing_keys for x in generated):
        raise ValueError("Missing metadata expansion would overwrite existing evidence")
    write_csv(output / "arm_observations.csv", observations, aheaders)
    write_csv(output / "metadata_evidence.csv", existing_metadata + generated, mheaders)
    write_json(output / "local_field_sync_log.json", {
        "dependency_identifiers": dependency_changes,
        "missing_metadata_links": missing_links,
        **({'combined_missing_reason_sync':reason_sync} if plan.get('v32_semantic_compilation') else {}),
        "source_rules_sha256": fingerprint(plan.get("missing_metadata_rules", [])),
        "scientific_values_imputed": False, "comparison_eligibility_approved": False})
    by_cell = {(r["line"], c["index"]): f"table_groups/{i}"
               for i, g in enumerate(plan["table_groups"]) for r in g["rows"] for c in g["columns"]}
    text_targets = iter(f"text_results/{i}" for i, x in enumerate(plan.get("text_results", []))
                        if x.get("interpretation_resolved", True) and
                        x["result_type"] in ("mean", "composition_ratio", "relative_contrast"))
    bindings = []
    for fact in facts:
        cell = fact["source_cell"]
        target = by_cell[(cell["line"], cell["index"])] if cell else next(text_targets)
        bindings.append({"record_id": fact["observation_id"], "plan_target": target,
                         "source_cell": cell, "scope": {k: fact[k] for k in ("outcome", "sample", "selector", "domain")},
                         "source_plan_sha256": fingerprint(plan)})
    write_json(output / "semantic_record_bindings.json", bindings)
    management = expand_management(paper, plan, output)
    nonmean_pending = expand_nonmeans(paper, plan, output)
    coverage = verify_review_coverage(plan, review, paper) if review else {
        "missing": review_targets(plan), "source_review_declared_complete": False,
        "independent_human_review": False}
    if review:
        declared = set(review["reviewed_targets"])
        checked = {b["record_id"] for b in bindings if b["plan_target"] in declared}
        headers, rows = read_csv(output / "observation_evidence.csv")
        for row in rows:
            if row["arm_observation_id"] in checked:
                row["cross_source_checked"] = "yes"
                row["reviewer"] = "codex_model_semantic_review"
        write_csv(output / "observation_evidence.csv", rows, headers)
        for rows, path in [(metadata, "metadata_source_review.csv"), (stats, "table_comparison_statistics.csv")]:
            for row in rows:
                if row["plan_target"] in declared:
                    row["review_status"] = "model_source_reviewed"
            if rows:
                write_csv(output / path, rows, list(rows[0]))
    if not management["all_slots_source_disposed"]:
        coverage["missing"].append("management source rules do not cover all required periods/dimensions")
        coverage["source_review_declared_complete"] = False
    if any(x["reason"] == "typed nonmean payload still needed" for x in nonmean_pending):
        coverage["missing"].append("source-resolvable typed nonmean payloads not supplied")
        coverage["source_review_declared_complete"] = False
    write_json(output / "semantic_review_coverage.json", coverage)
    return {"statistics": len(stats), "metadata_facts": len(metadata),
            "management_slots": management["generated_slots"],
            "missing_management_rule_slots": len(management["missing_rule_slots"]),
            "source_review_coverage": coverage, "analysis_ready": False}

def build(paper, plan_path, output, review_path=None):
    plan = load(plan_path)
    review = load(review_path) if review_path else None
    edits = []
    if review:
        plan, edits = apply_review(plan, review, paper)
    validate_plan_fields(plan)
    # Validate extensions before the legacy compiler creates its output.
    for exp in plan.get("experiments", []):
        if exp.get("baseline_justification"):
            check_source_evidence(paper, exp["baseline_justification"]["evidence"])
    expand_statistics(paper, plan)
    if review:
        verify_review_coverage(plan, review, paper)
    output = Path(output)
    # The patched plan is a new immutable artifact, never overwrite initial plan.
    effective = output.parent / (output.name + "_plan.json")
    write_json(effective, plan)
    result = materialize(paper, effective, output)
    result["shared_extension"] = augment(paper, plan, output, review)
    if plan.get('v32_semantic_compilation'):
        from v32_record_semantics import formulas
        result['v32_formula_rows']=formulas(paper,plan,output)
    # Extension sidecars and metadata rules add rows after the base compiler.
    # The delivery manifest must describe the actual emitted files.
    result["row_counts"] = {p.stem: len(read_csv(p)[1]) for p in output.glob("*.csv")}
    write_json(output / "plan_patch_log.json", edits)
    write_json(output / "effective_semantic_plan.json", plan)
    write_json(output / "shared_materialization.json", result)
    return result

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--paper", type=Path, required=True)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--review", type=Path)
    a = p.parse_args()
    try:
        result = build(a.paper, a.plan, a.output, a.review)
        print(canonical({k: result[k] for k in ("paper_id", "row_counts", "shared_extension")}))
    except (ValueError, KeyError, IndexError, TypeError) as e:
        print(canonical({"build_failed": True, "actionable_plan_error": str(e)}))
        raise SystemExit(2)

if __name__ == "__main__":
    main()
