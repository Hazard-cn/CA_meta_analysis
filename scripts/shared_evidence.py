"""Lossless evidence work layer and conservative, source-scoped issue views.

Grouping changes presentation only. Raw messages, record states and final gates
are never removed. Identical wording alone is not a scientific equivalence.
"""
from __future__ import annotations
import argparse, collections, csv, hashlib, json, re
from pathlib import Path

CORE = ("papers", "experiments", "treatment_arms", "comparisons", "arm_observations")
IDENTIFIERS = {
    "papers": "paper_id", "experiments": "experiment_id",
    "treatment_arms": "arm_id", "comparisons": "comparison_id",
    "arm_observations": "arm_observation_id", "source_result_ledger": "result_id",
    "source_inventory": "source_id", "arm_scopes": "scope_id",
}
SCOPE_FIELDS = (
    "paper_id", "experiment_id", "arm_id", "treatment_scope_id", "source_pdf_page", "table_figure_id",
    "outcome_name_reported", "outcome_metric", "crop_name", "measurement_year",
    "measurement_start_date", "measurement_end_date", "soil_depth_top_cm",
    "soil_depth_bottom_cm", "unit_reported", "statistic_level", "result_type",
    "time_basis", "depth_basis", "measurement_method", "measurement_basis",
)
REF = re.compile(r"[A-Z]\d{4,6}(?:[_-][A-Za-z0-9]+)+")

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()

def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        return list(r.fieldnames or []), list(r)

def dump_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)

def record_index(folder):
    result = {}
    for table, pk in IDENTIFIERS.items():
        p = Path(folder) / (table + ".csv")
        if not p.exists():
            continue
        for row in read_csv(p)[1]:
            key = row.get(pk)
            if key:
                result[key] = {"table": table, "record": row}
    # Auxiliary annotations add identity facts, never replace source values.
    for name in ("observation_evidence", "observation_result_types"):
        p = Path(folder) / (name + ".csv")
        if p.exists():
            for row in read_csv(p)[1]:
                entry = result.get(row.get("arm_observation_id"))
                if entry:
                    entry.setdefault("annotations", {}).update(row)
    return result

def scope_for(entry):
    if not entry:
        return None
    row = {**entry.get("annotations", {}), **entry["record"]}
    return {"table": entry["table"], **{k: row.get(k, "") for k in SCOPE_FIELDS}}

def compact_metadata(folder, output):
    """Round-trip exact rows in exact order; group scope is explicit and hashed."""
    folder, output = Path(folder), Path(output)
    headers, rows = read_csv(folder / "metadata_evidence.csv")
    idx = record_index(folder)
    variable = {"record_id", "source_locator", "evidence_image"}
    grouped = collections.OrderedDict()
    for number, row in enumerate(rows):
        entry = idx.get(row.get("record_id"))
        scope = scope_for(entry)
        if scope is None:
            scope = {"unresolved_record": row.get("record_id")}
        common = {k: row[k] for k in headers if k not in variable}
        key = fingerprint({"common": common, "scope": scope})
        if key not in grouped:
            grouped[key] = {"group_id": "EG_" + key[:16], "common": common,
                            "scope": scope, "scope_verified_by_grouping": False,
                            "links": []}
        grouped[key]["links"].append({"row_index": number,
                                      **{k: row[k] for k in headers if k in variable}})
    groups = list(grouped.values())
    result = {
        "format": "shared_metadata_1", "headers": headers, "row_count": len(rows),
        "group_count": len(groups), "input_sha256": hashlib.sha256(
            (folder / "metadata_evidence.csv").read_bytes()).hexdigest(),
        "canonical_rows_sha256": fingerprint(rows), "groups": groups,
        "boundary": "Lossless representation only; no review status or source fact is inferred.",
    }
    result["groups_sha256"] = fingerprint(groups)
    restored = expand_metadata(result)
    if restored != rows:
        raise ValueError("Metadata round-trip changed a value or row order")
    dump_new(output, result)
    return result

def expand_metadata(bundle):
    if fingerprint(bundle["groups"]) != bundle["groups_sha256"]:
        raise ValueError("Shared evidence fingerprint changed")
    rows = [None] * bundle["row_count"]
    for group in bundle["groups"]:
        for link in group["links"]:
            i = link["row_index"]
            if not isinstance(i, int) or not 0 <= i < len(rows) or rows[i] is not None:
                raise ValueError("Missing/duplicate/out-of-range evidence link")
            row = {**group["common"], **{k: v for k, v in link.items() if k != "row_index"}}
            if set(row) != set(bundle["headers"]):
                raise ValueError("Evidence link fields differ from original contract")
            rows[i] = {k: row[k] for k in bundle["headers"]}
    if any(r is None for r in rows) or fingerprint(rows) != bundle["canonical_rows_sha256"]:
        raise ValueError("Shared evidence does not reconstruct the frozen original")
    return rows

def group_issues(folder, report, output):
    """No decision inheritance across crops, years, depths, units or definitions."""
    folder = Path(folder)
    idx = record_index(folder)
    groups = collections.OrderedDict()
    for severity in ("errors", "blockers", "warnings"):
        for number, raw in enumerate(report.get(severity, [])):
            message = str(raw)
            refs = sorted(set(REF.findall(message)))
            bound = [x for x in refs if x in idx]
            scopes = [scope_for(idx[x]) for x in bound]
            # Replace known IDs only. Never erase years, values, or unit numbers.
            pattern = message
            for ref in sorted(bound, key=len, reverse=True):
                pattern = pattern.replace(ref, "<record>")
            key = fingerprint({"severity": severity, "rule": pattern, "scopes": scopes})
            if key not in groups:
                groups[key] = {"group_id": "IG_" + key[:16], "severity": severity,
                               "rule": pattern, "source_scope": scopes,
                               "count": 0, "affected_record_ids": [], "members": [],
                               "classification": "requires_source_or_rule_review",
                               "clears_gate": False}
            g = groups[key]
            g["count"] += 1
            g["affected_record_ids"].extend(bound)
            g["members"].append({"raw_index": number, "message": message, "record_ids": bound})
    for g in groups.values():
        g["affected_record_ids"] = sorted(set(g["affected_record_ids"]))
        g["members_sha256"] = fingerprint(g["members"])
        g["scope_sha256"] = fingerprint(g["source_scope"])
    raw_counts = {k: len(report.get(k, [])) for k in ("errors", "blockers", "warnings")}
    data = {"format": "source_scoped_issue_groups_1", "raw_counts": raw_counts,
            "groups": list(groups.values()), "raw_report_sha256": fingerprint(report),
            "extraction_complete": report.get("extraction_complete", False),
            "source_accuracy_verified": False, "analysis_ready": False}
    for severity in raw_counts:
        assert sum(g["count"] for g in data["groups"] if g["severity"] == severity) == raw_counts[severity]
    dump_new(output, data)
    return data

def model_view(grouped, previous=None):
    previous = {g["group_id"]: g["members_sha256"] for g in (previous or {}).get("groups", [])}
    return {
        "raw_counts_unchanged": grouped["raw_counts"],
        "groups": [{k: v for k, v in g.items()
                    if k not in ("members", "affected_record_ids")} |
                   {"record_examples": g["affected_record_ids"][:2],
                    "unchanged_since_previous": previous.get(g["group_id"]) == g["members_sha256"]}
                   for g in grouped["groups"]],
        "boundary": "Open the group file for every record ID and raw finding. No status is approved by this view.",
    }

def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["metadata", "issues", "expand", "show"])
    p.add_argument("--paper", type=Path)
    p.add_argument("--input", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--group-id")
    a = p.parse_args()
    if a.command == "metadata":
        x = compact_metadata(a.paper, a.output)
        print(canonical({k: x[k] for k in ("row_count", "group_count", "canonical_rows_sha256")}))
    elif a.command == "issues":
        x = group_issues(a.paper, json.loads(a.input.read_text(encoding="utf-8-sig")), a.output)
        print(canonical({"raw_counts": x["raw_counts"], "group_count": len(x["groups"])}))
    elif a.command == "expand":
        b = json.loads(a.input.read_text(encoding="utf-8-sig"))
        rows = expand_metadata(b)
        with a.output.open("x", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=b["headers"], lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        print(canonical({"rows": len(rows), "source_review_status_changed": False}))
    else:
        b = json.loads(a.input.read_text(encoding="utf-8-sig"))
        matches = [g for g in b["groups"] if g["group_id"] == a.group_id]
        if len(matches) != 1:
            raise ValueError("Group ID must identify exactly one group")
        print(json.dumps(matches[0], ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
