"""Revalidate existing extractions into a new, explicitly incomplete review package.

This is an evidence-preserving replay, never a new model extraction or blind read.
Old declarations stay historical. Current checks and pending reasons are written
separately; no source numeric value, unit factor or review flag is filled in.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import re
import shutil

from evidence_contract import RELEASE_VERSION
from figure_delivery import delivery_review_status
from figure_pairing_bridge import digest, files_under
from merge_validate import merge
from path_safety import new_directory
from run_extraction import verify_frozen_bundle
from validate_extraction import PACKAGE_DIR, validate_paper, write_json_exclusive


def frozen_preparation_record(source):
    """Resolve the external preparation anchor, never trust task path labels."""
    source = Path(source)
    frozen = source / "figure_bundle/freeze_manifest.json"
    batch = source.parent / "batch_preparation.json"
    record = None
    if batch.exists():
        obj = json.loads(batch.read_text(encoding="utf-8-sig"))
        matches = [p for p in obj.get("papers", []) if p.get("paper_id") == source.name and p.get("folder") == source.name]
        if len(matches) != 1:
            raise ValueError("Source preparation must identify this paper exactly once")
        record = matches[0].get("figure_bundle")
    if frozen.exists() and not isinstance(record, dict):
        raise ValueError("Frozen figure input lacks its original preparation fingerprint; retain for audit")
    return record


def revalidate(input_dirs, output_dir, reuse_unchanged_validation=False):
    from abstract_scope import freeze_abstract_capsule, validate_abstract_output
    sources = [Path(p).resolve(strict=True) for p in input_dirs]
    ids = [p.name for p in sources]
    if not sources or len(set(ids)) != len(ids) or any(not re.fullmatch(r"A\d{4}", p) for p in ids):
        raise ValueError("Distinct A#### paper directories are required")
    for source in sources:
        abstract = validate_abstract_output(source)
        if abstract["errors"]:
            raise ValueError("Source abstract contract invalid before copying: " + "; ".join(abstract["errors"]))
    before = {str(p): {f.relative_to(p).as_posix(): digest(f) for f in files_under(p)} for p in sources}
    frozen_records = {str(p): frozen_preparation_record(p) for p in sources}
    out = new_directory(output_dir, inputs=(*sources, PACKAGE_DIR))
    batch = out / "source_copies"
    batch.mkdir()
    audits = out / "validation"
    audits.mkdir()
    reports = []
    from validation_receipt import ValidationCache
    validation_cache = ValidationCache() if reuse_unchanged_validation else None
    for source in sources:
        target = batch / source.name
        shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        freeze_abstract_capsule(source, target)
        # Input has been frozen above. The copy may gain only a missing root
        # collection manifest; no existing source/bundle is rewritten.
        manifest = json.loads((target / "source/render_manifest.json").read_text(encoding="utf-8-sig"))
        record = {"paper_id": source.name, "pdf_sha256": manifest["pdf_sha256"],
                  "figure_bundle": frozen_records[str(source)]}
        verify_frozen_bundle(record, target, allow_generated=True)
        report = (validate_paper(target) if validation_cache is None else
                  validation_cache.validate(target, PACKAGE_DIR / "codebook", validate_paper, force=True))
        report["figure_delivery_status"] = delivery_review_status(target)
        report["verification_mode"] = "existing_extraction_revalidation_no_model_no_new_blind_read"
        write_json_exclusive(audits / (source.name + ".json"), report)
        reports.append(report)
    summary = {"release_version": RELEASE_VERSION, "verification_mode": "existing_extraction_revalidation",
               "new_extraction_performed": False, "new_independent_source_read_performed": False,
               "paper_ids": ids, "source_accuracy_verified": False, "analysis_ready": False,
               "structure_valid": all(p["structure_valid"] for p in reports),
               "extraction_complete": all(p["extraction_complete"] for p in reports),
               "review_delivery_complete": False, "input_snapshots": before,
               "per_paper": [{k: p[k] for k in ("paper_id", "structure_valid", "extraction_complete", "figure_delivery_status")}
                             | {"error_count": len(p["errors"]), "blocker_count": len(p["blockers"])} for p in reports]}
    if summary["structure_valid"]:
        if validation_cache is None:
            merged = merge(batch, out / "merged_review", PACKAGE_DIR / "codebook", allow_incomplete=True)
        else:
            merged = merge(batch, out / "merged_review", PACKAGE_DIR / "codebook",
                           allow_incomplete=True, validation_cache=validation_cache)
        if merged["exported"]:
            spec = importlib.util.spec_from_file_location("pairing_builder", PACKAGE_DIR / "codebook/build_observations_from_arm_observations.py")
            builder = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(builder)
            pairs = builder.run(out / "merged_review", out / "pairs_review", review_delivery=True)
            summary["pairing"] = pairs
            summary["review_delivery_complete"] = True
    after = {str(p): {f.relative_to(p).as_posix(): digest(f) for f in files_under(p)} for p in sources}
    summary["original_inputs_unchanged"] = before == after
    if before != after:
        summary["review_delivery_complete"] = False
        summary["structure_valid"] = False
    if validation_cache is not None:
        write_json_exclusive(out / "validation_reuse_log.json", validation_cache.events)
    write_json_exclusive(out / "revalidation_summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", action="append", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--reuse-unchanged-validation", action="store_true",
                        help="Opt-in in-process reuse; unclear dependencies always run fresh.")
    args = parser.parse_args(argv)
    try:
        summary = revalidate(args.input_dir, args.output_dir, args.reuse_unchanged_validation)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        parser.exit(2, f"Revalidation stopped; partial evidence retained: {exc}\n")
    print(json.dumps({k: summary[k] for k in ("structure_valid", "review_delivery_complete", "extraction_complete", "original_inputs_unchanged", "source_accuracy_verified", "analysis_ready")}, ensure_ascii=False))
    return 2 if not summary["review_delivery_complete"] else 3 if not summary["extraction_complete"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
