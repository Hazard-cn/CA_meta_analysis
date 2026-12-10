"""Source inventory, field-level acceptance and narrow, replay-safe corrections."""
import argparse
import copy
import hashlib
import json
import math
import os
import re
import tempfile
from pathlib import Path


class GateError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise GateError(message)


def canon(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canon(value)).hexdigest()


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"Duplicate JSON key {key!r}")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        name = stream.name
        stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))
    try:
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def index(entries, name):
    result = {}
    require(isinstance(entries, list), f"{name} must be a list")
    for entry in entries:
        require(isinstance(entry, dict), f"Malformed {name}")
        key = entry.get("id")
        require(nonblank(key) and key not in result, f"Invalid or repeated {name} ID {key}")
        result[key] = entry
    return result


DIMENSIONS = {"outcome", "treatment", "year", "depth", "timepoint"}


def freeze(inventory, registry=None):
    require(nonblank(inventory.get("paper_id")), "Missing paper ID")
    require(re.fullmatch("[a-fA-F0-9]{64}", inventory.get("pdf_sha256", "")), "Invalid source PDF hash")
    assets = index(inventory["assets"], "asset")
    require(assets, "Source asset review absent")
    for key, asset in assets.items():
        require(type(asset.get("page")) is int and asset["page"] > 0 and nonblank(asset.get("locator")), f"Unknown source location {key}")
        require(asset.get("disposition") in ("target", "outside") and nonblank(asset.get("basis")), f"Unreviewed asset {key}")
    if registry is not None:
        for entry in registry:
            asset = assets.get(entry["id"])
            require(asset and asset["page"] == entry["page"] and asset["locator"] == entry["locator"], f"Unreviewed source asset {entry['id']}")
    items = index(inventory["items"], "item")
    counts = {key: 0 for key in assets}
    identities = set()
    fields = 0
    for key, item in items.items():
        aid = item["asset_id"]
        require(aid in assets and assets[aid]["disposition"] == "target", f"Invalid asset for {key}")
        dims = item.get("dims")
        require(isinstance(dims, dict) and DIMENSIONS <= dims.keys() and all(nonblank(v) for v in dims.values()), f"Incomplete source dimensions for {key}")
        identity = (aid, canon(dims))
        require(identity not in identities, f"Duplicated source position {key}")
        identities.add(identity)
        kinds = item.get("fields")
        require(isinstance(kinds, list) and kinds and all(nonblank(v) for v in kinds) and len(set(kinds)) == len(kinds), f"Invalid field list for {key}")
        require(nonblank(item.get("unit")), f"Missing unit for {key}")
        counts[aid] += 1
        fields += len(kinds)
    for key, asset in assets.items():
        if asset["disposition"] == "target":
            require(counts[key] > 0, f"Target omitted: {key}")
        if "expected_positions" in asset:
            require(type(asset["expected_positions"]) is int and counts[key] == asset["expected_positions"], f"Incomplete source grid {key}")
    return {"paper_id": inventory["paper_id"], "pdf_sha256": inventory["pdf_sha256"], "inventory_digest": digest(inventory),
            "assets": len(assets), "positions": len(items), "fields": fields}


def same_source(inventory, record):
    require(all(inventory[k] == record.get(k) for k in ("paper_id", "pdf_sha256")), "Paper or PDF mismatch")


def binding_error(item, row):
    if not isinstance(row, dict):
        return "missing_position"
    for key in ("asset_id", "dims", "unit"):
        if item[key] != row.get(key):
            return "incorrect_" + key
    if not isinstance(row.get("values"), dict):
        return "missing_fields"
    return ""


def check_value(kind, raw, row, expected):
    data = raw if isinstance(raw, dict) else {"value": raw}
    if data.get("status") not in (None, "reported", "digitized", "printed", "source_limit"):
        return "unresolved_evidence"
    if not nonblank(data.get("source_ref") or row.get("source_ref")):
        return "missing_source_reference"
    if data.get("status") == "source_limit":
        if data.get("value") is not None or not (nonblank(data.get("reason")) and nonblank(data.get("source_ref"))):
            return "undocumented_source_limit"
        if expected and expected.get("status") != "source_limit":
            return "answerable_in_source"
        return "source_limit"
    if expected and expected.get("status") == "source_limit":
        return "unsupported_numeric_value"
    value = data.get("value")
    if not numeric(value):
        return "missing_numeric_value"
    if kind.lower() in {"se", "sd", "variance", "sem", "lsd"} and value < 0:
        return "negative_uncertainty"
    if kind.lower() in {"n", "replicates"} and (value < 1 or int(value) != value):
        return "invalid_count"
    if expected:
        tolerance = expected.get("tolerance", 0)
        require(numeric(expected.get("value")) and numeric(tolerance) and tolerance >= 0, "Invalid reference value/tolerance")
        if abs(expected["value"] - value) > tolerance + 1e-12:
            return "source_value_mismatch"
    return ""


def audit(inventory, observations, gold=None):
    seal = freeze(inventory)
    same_source(inventory, observations)
    items = index(inventory["items"], "item")
    rows = observations.get("items")
    require(isinstance(rows, dict), "Expected item mapping")
    require(not (rows.keys() - items.keys()), f"Unplanned extraction IDs: {sorted(rows.keys()-items.keys())}")
    references = (gold or {}).get("items", {})
    if gold is not None:
        for k in ("paper_id", "pdf_sha256"):
            require(k not in gold or gold[k] == inventory[k], f"Reference {k} mismatch")
        require(not (references.keys() - items.keys()), "Reference item outside plan")
        for key, values in references.items():
            require(not (values.keys() - set(items[key]["fields"])), f"Reference field outside plan: {key}")
    queue, limits, passed = [], [], []
    checked, correct = 0, 0
    for key, item in items.items():
        row = rows.get(key)
        problem = binding_error(item, row)
        if isinstance(row, dict) and isinstance(row.get("values"), dict):
            require(not (row["values"].keys()-set(item["fields"])), f"Unplanned field {key}")
        for field in item["fields"]:
            expect = references.get(key, {}).get(field)
            if expect is not None:
                checked += 1
            reason = problem
            if not reason:
                reason = check_value(field, row["values"].get(field), row, expect)
            marker = {"id": key, "field": field}
            if reason == "source_limit":
                limits.append(marker)
                if expect is not None:
                    correct += 1
            elif reason:
                queue.append(dict(marker, reason=reason))
            else:
                passed.append(marker)
                if expect is not None:
                    correct += 1
    counts = {"expected": seal["fields"], "passed": len(passed), "source_limited": len(limits),
              "queued": len(queue), "reference_fields": checked, "reference_agree": correct}
    return {**seal, "observation_digest": digest(observations),
            "status": "needs_rework" if queue else "closed_with_source_limits" if limits else "complete",
            "counts": counts, "queue": queue, "limits": limits, "passed_fields": passed}


def apply_patch(inventory, observations, patch, audit_result, gold=None):
    same_source(inventory, patch)
    verified = audit(inventory, observations, gold)
    require(verified == audit_result, "Audit was stale or modified")
    require(patch.get("base_digest") == verified["observation_digest"], "Patch was created for another revision")
    permitted = {(r["id"], r["field"]) for r in verified["queue"]}
    partial = patch.get("items")
    require(isinstance(partial, dict) and partial, "Empty patch")
    revised = copy.deepcopy(observations)
    items = index(inventory["items"], "item")
    for key, changes in partial.items():
        require(key in items and isinstance(changes, dict), f"Unknown patch position {key}")
        item = items[key]
        fields = changes.get("values")
        require(isinstance(fields, dict) and fields, f"No changes {key}")
        for field in fields:
            require((key, field) in permitted, f"Attempt to revise a closed field {key}/{field}")
        old = revised["items"].get(key, {})
        row = copy.deepcopy(old)
        surviving = any((key, f) not in permitted for f in item["fields"])
        for label in ("asset_id", "dims", "unit", "source_ref"):
            if label not in changes:
                continue
            if surviving and label == "source_ref" and changes[label] != old.get(label):
                continue  # Preserve the shared reference. Record the new one on repaired fields.
            if surviving:
                require(changes[label] == old.get(label), f"Attempt to rebind closed field {key}/{label}")
            row[label] = copy.deepcopy(changes[label])
        require(not (changes.keys() - {"values", "asset_id", "dims", "unit", "source_ref"}), f"Unexpected patch metadata {key}")
        require(not binding_error(item, dict(row, values={})), f"Invalid repaired dimensions {key}")
        if not isinstance(row.get("values"), dict):
            row["values"] = {}
        for field, value in fields.items():
            if changes.get("source_ref") and changes["source_ref"] != row.get("source_ref"):
                value = dict(value) if isinstance(value, dict) else {"value": value}
                value.setdefault("source_ref", changes["source_ref"])
            row["values"][field] = copy.deepcopy(value)
        revised["items"][key] = row
    after = audit(inventory, revised, gold)
    require({(r["id"], r["field"]) for r in after["queue"]} <= permitted, "Correction invalidated a closed field")
    return revised


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    for name in ("freeze", "audit", "patch"):
        cmd = sub.add_parser(name)
        cmd.add_argument("inventory")
        if name != "freeze":
            cmd.add_argument("observations")
            cmd.add_argument("--gold")
            cmd.add_argument("--seal")
        if name == "freeze":
            cmd.add_argument("--registry", help="Independent list of source assets and their physical pages")
        if name == "patch":
            cmd.add_argument("patch")
        cmd.add_argument("--output", required=True)
    args = parser.parse_args()
    inv = load(args.inventory)
    if args.op == "freeze":
        result = freeze(inv, load(args.registry) if args.registry else None)
    else:
        if args.seal:
            require(load(args.seal)["inventory_digest"] == digest(inv), "Frozen inventory changed")
        obs = load(args.observations)
        ref = load(args.gold) if args.gold else None
        result = audit(inv, obs, ref)
        if args.op == "patch":
            result = apply_patch(inv, obs, load(args.patch), result, ref)
    save(args.output, result)


if __name__ == "__main__":
    main()
