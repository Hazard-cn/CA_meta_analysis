"""Deliver multiple immutable digitization bundles without inventing a dual read.

A collection is an inventory, not an xy_v1 result. Each member keeps its own
source, generation, reader labels and incomplete status. It cannot grant source
accuracy or make two reads from the same execution independent.
"""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import tempfile
import uuid

from prepare_pdf import sha256

FORMAT = "collection_v1"


def safe_path(root, name):
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or PurePosixPath(name).is_absolute() or PureWindowsPath(name).is_absolute()
            or any(part in {"", ".", ".."} for part in name.split("/"))):
        raise ValueError(f"Invalid collection path: {name}")
    root = Path(root).absolute()
    path = root / name
    for part in (path, *path.parents):
        if part.is_symlink() or (part.exists() and getattr(part.lstat(), "st_file_attributes", 0)
                                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)):
            raise ValueError(f"Collection links/junctions are forbidden: {part}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Collection path escapes its root")
    return path


def inventory(root):
    found = []
    for path in sorted(Path(root).rglob("*")):
        name = path.relative_to(root).as_posix()
        safe_path(root, name)
        if path.is_file() and name not in {"bundle_manifest.json", "freeze_manifest.json"}:
            found.append({"path": name, "sha256": sha256(path)})
    return found


def atomic_json_new(path, obj):
    """Publish complete bytes exclusively. Never replace an existing manifest."""
    path = Path(path)
    data = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".delivery-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # link is atomic and fails if target already exists, including on NTFS.
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def reading_status(root, manifest):
    readers = set()
    for name in ("raw_points_first.csv", "raw_points_independent.csv"):
        path = root / name
        if path.is_file():
            with path.open(encoding="utf-8-sig", newline="") as handle:
                readers.update(row.get("reader_id", "").strip() for row in csv.DictReader(handle))
    summary_path = root / "digitization_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8-sig")) if summary_path.is_file() else {}
    # Numeric agreement or different reader labels alone prove no independence.
    status = "needs_independent_review"
    provenance = None
    attestation = root / "independent_review_record.json"
    if attestation.is_file():
        from prepare_independent_review import validate_review_record
        provenance = validate_review_record(root)
        status = "independent_reading_recorded_source_review_required"
    return {"reader_ids": sorted(readers - {""}), "review_status": status,
            "independent_reading_present": summary.get("independent_reading_present") is True,
            "records": summary.get("records"), "means_usable": summary.get("means_usable"),
            "uncertainties_usable": summary.get("uncertainties_usable"),
            "review_record": provenance, "source_accuracy_verified": False, "analysis_ready": False}


def _children(root, paper_id, pdf_sha256, read_bundle):
    paths = sorted(p for p in Path(root).rglob("bundle_manifest.json") if p.parent != root)
    if not paths:
        raise ValueError("No child digitization bundle found; incomplete output retained without a collection manifest")
    roots = {p.parent for p in paths}
    if any(any(parent in roots for parent in p.parents if parent != p) for p in roots):
        raise ValueError("Nested digitization collections are not supported")
    children = []
    for path in paths:
        relative = path.parent.relative_to(root).as_posix()
        safe_path(root, relative)
        _, member, member_hash = read_bundle(path.parent)
        if member.get("bundle_format") == FORMAT:
            raise ValueError("Nested collections are forbidden")
        if member.get("paper_id") != paper_id or member.get("source_pdf_sha256", "").lower() != pdf_sha256.lower():
            raise ValueError(f"Child bundle paper/PDF mismatch: {relative}")
        children.append({"path": relative, "bundle_manifest_sha256": member_hash,
                         "bundle_format": member.get("bundle_format", "bar_sd_v1"),
                         "generation_id": member["generation_id"], "paper_id": paper_id,
                         "source_pdf_sha256": pdf_sha256.lower(),
                         "provenance_status": member["provenance_status"],
                         **reading_status(path.parent, member)})
    return children


def read_collection(root, manifest, read_bundle):
    root = Path(root)
    if manifest.get("schema_version") != "2.2" or manifest.get("bundle_format") != FORMAT:
        raise ValueError("Invalid figure collection contract")
    if (not re.fullmatch(r"A\d{4}", manifest.get("paper_id", ""))
            or not re.fullmatch(r"[0-9a-f]{64}", manifest.get("source_pdf_sha256", ""))
            or not manifest.get("generation_id")):
        raise ValueError("Invalid collection source identity")
    if (manifest.get("analysis_ready") is not False or manifest.get("source_accuracy_verified") is not False
            or manifest.get("provenance_status") != "created_for_current_reextraction"):
        raise ValueError("A collection cannot grant source or analytical approval")
    if manifest.get("files") != inventory(root):
        raise ValueError("Figure collection inventory or hashes changed")
    children = _children(root, manifest["paper_id"], manifest["source_pdf_sha256"], read_bundle)
    if children != manifest.get("members"):
        raise ValueError("Collection member identity, readers or status changed")
    expected = ("needs_independent_review" if any(c["review_status"] == "needs_independent_review" for c in children)
                else "independent_reading_recorded_source_review_required")
    if manifest.get("review_status") != expected:
        raise ValueError("Collection review status is inconsistent")
    return root, manifest, sha256(root / "bundle_manifest.json")


def ensure_collection(root, paper_id, pdf_sha256, read_bundle):
    """Only runner-owned new output may call this; frozen inputs are read-only."""
    root = Path(root)
    if (root / "bundle_manifest.json").exists():
        result = read_bundle(root)
        if result[1].get("paper_id") != paper_id or result[1].get("source_pdf_sha256", "").lower() != pdf_sha256.lower():
            raise ValueError("Existing collection paper/PDF mismatch")
        return result
    before = inventory(root)
    children = _children(root, paper_id, pdf_sha256, read_bundle)
    after = inventory(root)
    if before != after:
        raise ValueError("Figure files changed while building collection")
    obj = {"schema_version": "2.2", "bundle_format": FORMAT, "paper_id": paper_id,
           "source_pdf_sha256": pdf_sha256.lower(), "generation_id": str(uuid.uuid4()),
           "provenance_status": "created_for_current_reextraction", "members": children,
           "files": after, "review_status": ("needs_independent_review" if any(c["review_status"] == "needs_independent_review" for c in children)
                                               else "independent_reading_recorded_source_review_required"),
           "source_accuracy_verified": False, "analysis_ready": False,
           "note": "Delivery inventory only. Child reads remain separate; labels and agreement do not prove independent source review."}
    atomic_json_new(root / "bundle_manifest.json", obj)
    published_hash = sha256(root / "bundle_manifest.json")
    try:
        return read_collection(root, obj, read_bundle)
    except Exception:
        # Only withdraw this call's unchanged publication. Never remove a
        # preexisting or concurrently replaced evidence manifest.
        if sha256(root / "bundle_manifest.json") == published_hash:
            (root / "bundle_manifest.json").unlink()
        raise


def delivery_review_status(folder):
    root = Path(folder) / "figure_bundle"
    path = root / "bundle_manifest.json"
    if not path.is_file():
        return None
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if obj.get("bundle_format") == FORMAT:
        return obj.get("review_status")
    return reading_status(root, obj)["review_status"]
