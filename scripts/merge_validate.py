#!/usr/bin/env python3
"""Validate every paper and merge to a NEW directory, without effect estimation.

Default: incomplete input produces reports only. --allow-incomplete exports a
clearly marked draft only if structure is valid, and still returns exit code 3.
Exit 2: invalid structure; exit 3: incomplete delivery; exit 0: declared delivery
gates complete. source_accuracy_verified/analysis_ready always remain false.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

from evidence_contract import OPTIONAL_SIDECARS, SCHEMA_VERSION, SIDECAR_HEADERS, TABLES
from path_safety import new_directory
from figure_pairing_bridge import freeze_papers
from dependency_contract import validate_dependency_contract, dependency_review_blockers
from validate_extraction import PACKAGE_DIR, load_json, read_csv, validate_paper, validate_relations, write_json_exclusive


def discover_paper_dirs(input_dir: Path) -> list[Path]:
    return sorted(path for path in input_dir.iterdir() if path.is_dir() and not path.name.startswith("_")
                  and (re.fullmatch(r"[A-Z][0-9]{4,6}", path.name)
                       or any((path / f"{table}.csv").exists() for table in TABLES)))


def write_csv(path: Path, header: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, extrasaction="raise", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    actual_header, actual_rows, issues = read_csv(path)
    if issues or actual_header != header or actual_rows != rows:
        raise ValueError(f"Write-after-read verification failed: {path.name}")


def merge(input_dir: Path, output_dir: Path, schema_dir: Path, allow_incomplete: bool = False, validation_cache=None) -> dict:
    """Create a fresh output folder, preserving every input file."""
    input_dir = input_dir.expanduser().resolve()
    if not input_dir.is_dir():
        raise ValueError(f"Input folder does not exist: {input_dir}")
    if not schema_dir.is_dir():
        raise ValueError(f"Schema folder does not exist: {schema_dir}")
    output_dir = new_directory(output_dir, inputs=(input_dir, schema_dir))
    folders = discover_paper_dirs(input_dir)
    reports = [validate_paper(folder, schema_dir) if validation_cache is None else
               validation_cache.validate(folder, schema_dir, validate_paper)
               for folder in folders]
    merged = {table: [] for table in TABLES}
    merged_scopes = []
    headers = {}
    errors: list[str] = []
    blockers: list[str] = []
    warnings: list[str] = []
    for table in TABLES:
        headers[table], _, issues = read_csv(schema_dir / f"{table}.csv")
        errors.extend(issues)
    if not folders:
        errors.append("No paper directories found")
    expected_ids = None
    batch_manifest = input_dir / "batch_preparation.json"
    if batch_manifest.exists():
        preparation, issues = load_json(batch_manifest)
        errors.extend(issues)
        records = preparation.get("papers")
        if preparation.get("schema_version") != SCHEMA_VERSION or not isinstance(records, list) or not records:
            errors.append("batch_preparation: schema_version or expected papers list is invalid")
        elif any(not isinstance(record, dict) or not isinstance(record.get("paper_id"), str)
                 or not re.fullmatch(r"[A-Z][0-9]{4,6}", record["paper_id"])
                 or record.get("folder") != record["paper_id"] for record in records):
            errors.append("batch_preparation: invalid expected paper_id/folder record")
        else:
            expected_ids = [record["paper_id"] for record in records]
            if len(set(expected_ids)) != len(expected_ids):
                errors.append("batch_preparation: duplicate expected paper IDs")
            actual_ids = {folder.name for folder in folders}
            for missing in sorted(set(expected_ids) - actual_ids):
                errors.append(f"Expected paper folder is missing: {missing}")
            for unexpected in sorted(actual_ids - set(expected_ids)):
                errors.append(f"Paper folder absent from batch_preparation manifest: {unexpected}")
    for folder, report in zip(folders, reports):
        for label, target in (("errors", errors), ("blockers", blockers), ("warnings", warnings)):
            target.extend(f"{folder.name}: {issue}" for issue in report[label])
        for table in TABLES:
            _, rows, _ = read_csv(folder / f"{table}.csv")
            merged[table].extend(rows)
        if (folder / "arm_scopes.csv").exists():
            merged_scopes.extend(read_csv(folder / "arm_scopes.csv")[1])
    errors.extend(validate_relations(merged, merged_scopes))
    errors.extend(validate_dependency_contract(merged["comparisons"]))
    blockers.extend(dependency_review_blockers(merged["comparisons"]))
    dois = Counter(row.get("doi", "").strip().lower().removeprefix("https://doi.org/") for row in merged["papers"])
    for doi, count in dois.items():
        if doi and count > 1:
            blockers.append(f"Duplicate DOI across paper folders requires publication/family reconciliation: {doi}")
    report = {
        "schema_version": SCHEMA_VERSION, "input_dir": str(input_dir), "output_dir": str(output_dir),
        "paper_ids": [folder.name for folder in folders],
        "expected_paper_ids": expected_ids,
        "row_counts": {table: len(rows) for table, rows in merged.items()},
        "errors": list(dict.fromkeys(errors)), "blockers": list(dict.fromkeys(blockers)),
        "warnings": list(dict.fromkeys(warnings)), "structure_valid": not errors,
        "analysis_holds": {item["paper_id"]: item["analysis_holds"] for item in reports if item.get("analysis_holds")},
        "analysis_policy_notes": {item["paper_id"]: item["analysis_policy_notes"] for item in reports if item.get("analysis_policy_notes")},
        "extraction_complete": bool(folders) and not errors and not blockers,
        "source_accuracy_verified": False, "analysis_ready": False,
        "allow_incomplete": allow_incomplete, "exported": False, "draft": False,
        "verification_boundary": "Structural checks, sidecar relationships and review declarations only. No source-value audit or effect estimation performed.",
        "per_paper": reports,
    }
    can_export = report["structure_valid"] and (report["extraction_complete"] or allow_incomplete)
    if can_export:
        for table in TABLES:
            write_csv(output_dir / f"{table}.csv", headers[table], merged[table])
        # Original paths are descriptive only. Pairing revalidates the internal
        # frozen source snapshot and never trusts a stale validation report.
        origins = {folder.name: str(folder) for folder in folders}
        write_json_exclusive(output_dir / "evidence_origins.json", origins)
        freeze_papers(folders, output_dir)
        for table, header in SIDECAR_HEADERS.items():
            if table in OPTIONAL_SIDECARS and not any((folder / f"{table}.csv").exists() for folder in folders):
                continue
            all_rows = []
            for folder in folders:
                if (folder / f"{table}.csv").exists():
                    _, rows, _ = read_csv(folder / f"{table}.csv")
                    all_rows.extend(rows)
            write_csv(output_dir / f"{table}.csv", header, all_rows)
        report["exported"] = True
        report["draft"] = not report["extraction_complete"]
        with (output_dir / "README.md").open("x", encoding="utf-8") as handle:
            handle.write("# CA meta 提取合并输出\n\n")
            handle.write("状态：未完成草稿。\n\n" if report["draft"] else "状态：声明的提取交付检查完成。\n\n")
            handle.write("source_accuracy_verified=false；analysis_ready=false。本输出未完成自动原文数值核验，也未运行效应估计。\n\n")
            handle.write("证据保存在 _evidence/ 内的独立快照；pairing_evidence_manifest.json 冻结其文件身份。配对会重新校验当前快照与合并表，不使用旧报告放行。evidence_origins.json 仅记录原始位置。不要把本批次目录作为单篇目录再次校验。\n")
    write_json_exclusive(output_dir / "validation_report.json", report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--schema-dir", type=Path, default=PACKAGE_DIR / "codebook")
    parser.add_argument("--allow-incomplete", action="store_true")
    args = parser.parse_args()
    try:
        report = merge(args.input_dir, args.output_dir, args.schema_dir, args.allow_incomplete)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({key: report[key] for key in ("structure_valid", "extraction_complete", "exported", "draft", "source_accuracy_verified", "analysis_ready")}, ensure_ascii=False))
    print(f"errors={len(report['errors'])}; blockers={len(report['blockers'])}; output={report['output_dir']}")
    return 2 if report["errors"] else 3 if not report["extraction_complete"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
