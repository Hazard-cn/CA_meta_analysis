"""Read-only audit of a ten-column correction log against immutable snapshots.

CSV row order is correction order. All comparisons use exact stored strings;
format-only corrections are auditable too. New/deleted records and primary-key
changes are explicitly unsupported by this field-revision contract.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from pathlib import Path, PureWindowsPath

CONTRACT_VERSION = "2.5"
TABLE_KEYS = dict(zip(("papers", "experiments", "treatment_arms", "comparisons", "arm_observations"),
                     ("paper_id", "experiment_id", "arm_id", "comparison_id", "arm_observation_id")))
CHANGE_LOG_HEADER = "source_version,table,record_id,field,old_value,new_value,source_pdf_page,table_figure_id,reason,review_status".split(",")
INITIAL_CHANGE_LOG_MANIFEST = {"contract_version": CONTRACT_VERSION, "mode": "initial_extraction", "source_version": "", "baseline": None}


def is_link_or_junction(path):
    path = Path(path)
    return path.is_symlink() or bool(getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400)


def safe_baseline_path(folder, relative):
    """Resolve a real in-folder snapshot file; reject links before resolution."""
    folder = Path(folder).absolute()
    if not isinstance(relative, str) or not relative or relative != relative.strip():
        raise ValueError("baseline path must be a nonblank relative path")
    win = PureWindowsPath(relative)
    parts = relative.replace("\\", "/").split("/")
    if win.drive or win.root or any(p in {"", ".", ".."} for p in parts) or ":" in relative:
        raise ValueError("baseline path must be relative without traversal or a drive")
    if is_link_or_junction(folder):
        raise ValueError("paper folder must not be a symlink or junction")
    path = folder
    for part in parts:
        path = path / part
        if is_link_or_junction(path):
            raise ValueError("baseline path contains a symlink or junction")
    resolved = path.resolve(strict=True)
    if folder.resolve() not in resolved.parents or not resolved.is_file():
        raise ValueError("baseline path must point to a file inside the paper folder")
    for table in TABLE_KEYS:
        current = folder / f"{table}.csv"
        if current.exists() and resolved.samefile(current):
            raise ValueError("baseline must be a distinct snapshot, not a current core file or hard link")
    return resolved


def strict_csv_bytes(payload, expected_header):
    reader = csv.reader(io.StringIO(payload.decode("utf-8-sig")), strict=True)
    header = next(reader, [])
    if header != list(expected_header):
        raise ValueError("snapshot header differs from the canonical core schema")
    rows = []
    for line, values in enumerate(reader, 2):
        if len(values) != len(header) or not any(values):
            raise ValueError(f"snapshot row {line} is blank or ragged")
        rows.append(dict(zip(header, values)))
    return rows


def _index(rows, table, errors, origin):
    result = {}
    key = TABLE_KEYS[table]
    for row in rows:
        rid = row.get(key, "")
        if not rid or rid != rid.strip() or rid in result:
            errors.append(f"change_log {origin}.{table}: blank, padded or duplicate primary key {rid!r}")
        result[rid] = row
    return result


def _valid_pages(value):
    for part in re.split(r"[;,]", value.strip()):
        match = re.fullmatch(r"([1-9][0-9]*)(?:\s*-\s*([1-9][0-9]*))?", part.strip())
        if not match:
            return False
        if match[2] and not int(match[1]) <= int(match[2]) <= int(match[1]) + 1000:
            return False
    return bool(value.strip())


def validate_change_log(folder, data, rows, manifest, headers, required=True):
    """Return errors/blockers/warnings/baseline_files; never modify any file.

    A missing legacy manifest is only a warning when no log exists and the
    caller explicitly sets required=False. Present logs always require a
    baseline; release markers must be checked by the integrating caller.
    """
    errors, blockers, warnings = [], [], []
    result = {"errors": errors, "blockers": blockers, "warnings": warnings, "baseline_files": {}}
    if manifest is None:
        if required or rows:
            errors.append("change_log_manifest.json: required for the correction contract; an existing log cannot be accepted without its baseline")
        else:
            warnings.append("Legacy input: no change-log baseline contract; past corrections and omitted changes have not been verified.")
        return result
    if not isinstance(manifest, dict):
        errors.append("change_log_manifest.json: root must be an object")
        return result
    if manifest.get("contract_version") != CONTRACT_VERSION:
        errors.append("change_log_manifest.contract_version: expected 2.5")
    mode = manifest.get("mode")
    if mode == "initial_extraction":
        if rows:
            errors.append("change_log: initial_extraction requires an empty log; corrections require revision mode and a source baseline")
        if manifest.get("baseline") is not None or manifest.get("source_version", ""):
            errors.append("change_log_manifest: initial_extraction must have null baseline and empty source_version")
        return result
    if mode != "revision":
        errors.append("change_log_manifest.mode: expected initial_extraction or revision")
        return result
    source_version = manifest.get("source_version")
    if not isinstance(source_version, str) or not source_version.strip() or source_version != source_version.strip():
        errors.append("change_log_manifest.source_version: revision requires an explicit source version without surrounding whitespace")
    baseline = manifest.get("baseline")
    table_specs = baseline.get("tables") if isinstance(baseline, dict) else None
    if not isinstance(table_specs, dict) or set(table_specs) != set(TABLE_KEYS):
        errors.append("change_log_manifest.baseline.tables: exactly all five core snapshots are required")
        return result
    previous, current = {}, {}
    for table in TABLE_KEYS:
        if table not in headers or table not in data:
            errors.append(f"change_log: missing current core schema/data for {table}")
            continue
        current[table] = _index(data[table], table, errors, "current")
        spec = table_specs[table]
        try:
            if not isinstance(spec, dict) or set(spec) != {"path", "sha256"}:
                raise ValueError("snapshot entry must contain exactly path and sha256")
            digest = spec["sha256"]
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("snapshot sha256 must be 64 lowercase hexadecimal characters")
            path = safe_baseline_path(folder, spec["path"])
            payload = path.read_bytes()
            if hashlib.sha256(payload).hexdigest() != digest:
                raise ValueError("snapshot sha256 mismatch; source baseline has changed")
            prior_rows = strict_csv_bytes(payload, headers[table])
            previous[table] = _index(prior_rows, table, errors, "baseline")
            result["baseline_files"][table] = str(path)
        except (OSError, ValueError, UnicodeError, csv.Error, TypeError) as exc:
            errors.append(f"change_log baseline {table}: {exc}")
    if len(previous) != len(TABLE_KEYS) or len(current) != len(TABLE_KEYS):
        return result
    for table in TABLE_KEYS:
        added, removed = set(current[table]) - set(previous[table]), set(previous[table]) - set(current[table])
        if added:
            errors.append(f"change_log {table}: unsupported record additions {sorted(added)}; explicit record-lifecycle protocol required")
        if removed:
            errors.append(f"change_log {table}: unsupported record deletions {sorted(removed)}; explicit record-lifecycle protocol required")

    chains = {}
    for line, row in enumerate(rows, 2):
        prefix = f"change_log.csv:{line}"
        if not isinstance(row, dict) or set(row) != set(CHANGE_LOG_HEADER) or any(not isinstance(v, str) for v in row.values()):
            errors.append(f"{prefix}: expected the original ten string-valued fields")
            continue
        if row["source_version"] != source_version:
            errors.append(f"{prefix}: source_version does not match the immutable baseline manifest")
        for field in ("source_version", "table", "record_id", "field", "source_pdf_page", "table_figure_id", "reason", "review_status"):
            if not row[field].strip():
                errors.append(f"{prefix}: {field} is required")
        if not _valid_pages(row["source_pdf_page"]):
            errors.append(f"{prefix}: source_pdf_page must specify positive one-based PDF pages")
        status = row["review_status"]
        if status not in {"pending", "reviewed", "unresolved"}:
            errors.append(f"{prefix}: invalid review_status")
        elif status != "reviewed":
            blockers.append(f"{prefix}: correction is {status}; original-source review remains incomplete")
        table, rid, field = row["table"], row["record_id"], row["field"]
        if table not in TABLE_KEYS:
            errors.append(f"{prefix}: unknown core table {table!r}")
            continue
        if field not in headers[table]:
            errors.append(f"{prefix}: unknown field {table}.{field}")
            continue
        if field == TABLE_KEYS[table]:
            errors.append(f"{prefix}: primary-key revisions are unsupported; record identity must remain stable")
            continue
        if rid not in current[table] or rid not in previous[table]:
            errors.append(f"{prefix}: record {table}.{rid} must exist in both baseline and current tables")
            continue
        if row["old_value"] == row["new_value"]:
            errors.append(f"{prefix}: old_value and new_value must differ")
        key = table, rid, field
        expected_old = chains.get(key, previous[table][rid].get(field, ""))
        if row["old_value"] != expected_old:
            errors.append(f"{prefix}: old_value does not match baseline or preceding revision for {table}.{rid}.{field}")
        chains[key] = row["new_value"]
    for (table, rid, field), value in chains.items():
        if current[table][rid].get(field, "") != value:
            errors.append(f"change_log {table}.{rid}.{field}: final new_value does not match the current table")
    for table in TABLE_KEYS:
        for rid in set(current[table]) & set(previous[table]):
            for field in headers[table]:
                if current[table][rid].get(field, "") != previous[table][rid].get(field, "") and (table, rid, field) not in chains:
                    errors.append(f"change_log {table}.{rid}.{field}: changed value is missing from the correction log")
    return result


def snapshot_manifest(folder, source_version, headers):
    """Describe already-created baseline files; this helper does not write them."""
    manifest = {"contract_version": CONTRACT_VERSION, "mode": "revision", "source_version": source_version, "baseline": {"tables": {}}}
    for table in TABLE_KEYS:
        relative = f"baseline/{table}.csv"
        payload = safe_baseline_path(folder, relative).read_bytes()
        strict_csv_bytes(payload, headers[table])
        manifest["baseline"]["tables"][table] = {"path": relative, "sha256": hashlib.sha256(payload).hexdigest()}
    return manifest
