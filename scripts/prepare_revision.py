#!/usr/bin/env python3
"""Prepare an independent correction copy and verifiable five-table baseline."""
from __future__ import annotations

import argparse
import copy
import csv
import json
import shutil
from pathlib import Path

from change_log_contract import CHANGE_LOG_HEADER, TABLE_KEYS, is_link_or_junction, snapshot_manifest, strict_csv_bytes
from evidence_contract import INTEGRITY_CONTRACT_VERSION, PAPER_REVIEW_TEMPLATE, RELEASE_VERSION, REVIEW_CONTRACT_VERSION, VISUAL_CONTRACT_VERSION
from path_safety import check_output_location

PACKAGE = Path(__file__).resolve().parents[1]


def prepare_revision(input_dir, output_dir, source_version):
    """Copy a single paper exclusively, preserving previous correction history.

    Parent-directory junctions are resolved by the existing path-safety policy.
    Entries inside the source paper must be real files/directories, never links.
    No command changes the input directory or applies a correction automatically.
    """
    requested_source = Path(input_dir).expanduser().absolute()
    if is_link_or_junction(requested_source):
        raise ValueError("input-dir itself must not be a symlink or junction")
    source = requested_source.resolve(strict=True)
    if not source.is_dir():
        raise ValueError("input-dir must be a single paper directory")
    from abstract_scope import freeze_abstract_capsule, validate_abstract_output
    abstract = validate_abstract_output(source)
    if abstract["errors"]:
        raise ValueError("Source abstract contract invalid before revision: " + "; ".join(abstract["errors"]))
    if not isinstance(source_version, str) or not source_version.strip() or source_version != source_version.strip():
        raise ValueError("source-version must explicitly identify the input snapshot")
    destination = check_output_location(output_dir, inputs=(source,))
    if destination.exists():
        raise FileExistsError(f"Refusing to overwrite existing output: {destination}")
    # Fully inspect before copying. Path.rglob does not deliberately follow
    # links, and every encountered reparse point is rejected before any writes.
    for entry in source.rglob("*"):
        if is_link_or_junction(entry):
            raise ValueError(f"Input contains a symlink/junction: {entry.relative_to(source)}")
        if not entry.is_file() and not entry.is_dir():
            raise ValueError(f"Input contains a non-regular entry: {entry.relative_to(source)}")
    for name in ("baseline", "revision_history"):
        if (source / name).exists() and not (source / name).is_dir():
            raise ValueError(f"Input {name} must be a directory")
    for name in ("change_log.csv", "change_log_manifest.json"):
        if (source / name).exists() and not (source / name).is_file():
            raise ValueError(f"Input {name} must be a file")
    headers = {}
    source_rows = {}
    for table in TABLE_KEYS:
        with (PACKAGE / "codebook" / f"{table}.csv").open(encoding="utf-8-sig", newline="") as handle:
            headers[table] = next(csv.reader(handle))
        source_rows[table] = strict_csv_bytes((source / f"{table}.csv").read_bytes(), headers[table])
    papers = source_rows["papers"]
    if len(papers) != 1 or not papers[0].get("paper_id"):
        raise ValueError("input-dir must contain exactly one paper_id")
    paper_id = papers[0]["paper_id"]
    if destination.name != paper_id:
        raise ValueError(f"output-dir final folder name must match paper_id {paper_id!r}")
    for table, rows in source_rows.items():
        if any(row.get("paper_id") != paper_id for row in rows):
            raise ValueError(f"{table}: another paper_id appears in a single-paper revision")
    review = copy.deepcopy(PAPER_REVIEW_TEMPLATE)
    if (source / "paper_review.json").exists():
        prior_review = json.loads((source / "paper_review.json").read_text(encoding="utf-8-sig"))
        if not isinstance(prior_review, dict):
            raise ValueError("input paper_review.json must be an object")
        review.update(prior_review)
    review.update(paper_id=paper_id, release_version=RELEASE_VERSION,
                  integrity_contract_version=INTEGRITY_CONTRACT_VERSION,
                  review_contract_version=REVIEW_CONTRACT_VERSION,
                  visual_contract_version=VISUAL_CONTRACT_VERSION,
                  scope_contract_version="1",
                  review_status="pending", independent_review_status="pending",
                  reviewer="", independent_reviewer="", full_text_crosscheck_complete=False)
    pending = review.get("pending_items")
    pending = list(pending) if isinstance(pending, list) else []
    pending.append(f"本次独立修订必须核对原文、完成更正台账，并补齐 v{RELEASE_VERSION} 契约后重新自检；准备副本不代表复核完成。")
    review["pending_items"] = pending

    shutil.copytree(source, destination, dirs_exist_ok=False)
    # Freeze the original abstract authority before task files move into the
    # revision history. The original decision stays unchanged at paper root.
    freeze_abstract_capsule(source, destination)
    # Legacy inputs lack the newer frozen scope contract. Preserve a mappable
    # prior family selection; otherwise retain full coverage and pending review.
    # This creates no source exclusion decisions or source approval.
    if not (destination / "scope_manifest.json").exists():
        from scope_contract import canonicalize_families
        try:
            families = canonicalize_families(review.get("scope_outcome_families", []))
        except ValueError:
            families = []
        scope = {"format": "ca_outcome_scope_1", "mode": "listed" if families else "full",
                 "outcome_families": families, "result_basis": "current_observed",
                 "include_observational": bool(review.get("include_observational", False)),
                 "source_accuracy_verified": False, "analysis_ready": False}
        with (destination / "scope_manifest.json").open("x", encoding="utf-8") as handle:
            json.dump(scope, handle, ensure_ascii=False, indent=2)
    if not (destination / "source_scope_decisions.json").exists():
        with (destination / "source_scope_decisions.json").open("x", encoding="utf-8") as handle:
            json.dump({"format": "ca_source_scope_decisions_1", "decisions": []}, handle)
    historical_names = {"change_log.csv", "change_log_manifest.json", "baseline", "paper_review.json",
                        "task_paths.json", "actual_task_paths.json", "task_prompt.md", "execution_result.json",
                        "revision_provenance.json"}
    historical_names.update(p.name for p in destination.glob("validation*.json") if p.is_file())
    historical = [destination / name for name in sorted(historical_names) if (destination / name).exists()]
    if historical:
        history = destination / "revision_history"
        history.mkdir(exist_ok=True)
        serial = 1
        while (history / f"previous_contract_{serial:03d}").exists():
            serial += 1
        archive = history / f"previous_contract_{serial:03d}"
        archive.mkdir()
        for path in historical:
            # Both endpoints were constructed under this newly created copy.
            if destination not in path.resolve().parents or destination not in archive.resolve().parents:
                raise ValueError("History move escaped the new revision directory")
            path.rename(archive / path.name)
        for table in TABLE_KEYS:
            shutil.copy2(destination / f"{table}.csv", archive / f"{table}.csv")
    baseline = destination / "baseline"
    baseline.mkdir()
    for table in TABLE_KEYS:
        shutil.copy2(source / f"{table}.csv", baseline / f"{table}.csv")
    manifest = snapshot_manifest(destination, source_version, headers)
    with (destination / "change_log_manifest.json").open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with (destination / "change_log.csv").open("x", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerow(CHANGE_LOG_HEADER)
    with (destination / "paper_review.json").open("x", encoding="utf-8") as handle:
        json.dump(review, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    provenance = {"paper_id": paper_id, "release_version": RELEASE_VERSION,
                  "integrity_contract_version": INTEGRITY_CONTRACT_VERSION,
                  "operation": "prepare_revision", "source_directory": str(source),
                  "output_directory": str(destination), "source_version": source_version,
                  "model_execution_started": False, "source_accuracy_verified": False,
                  "analysis_ready": False}
    with (destination / "revision_provenance.json").open("x", encoding="utf-8") as handle:
        json.dump(provenance, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"input_dir": str(source), "output_dir": str(destination), "paper_id": paper_id,
            "source_version": source_version, "mode": "revision", "corrections_applied": False,
            "analysis_ready": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--source-version", required=True)
    args = parser.parse_args()
    try:
        result = prepare_revision(args.input_dir, args.output_dir, args.source_version)
    except (OSError, ValueError, UnicodeError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
