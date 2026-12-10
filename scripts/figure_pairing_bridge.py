"""Revalidate current figure evidence before producing review-only pairs.

No review token or historical validation report grants eligibility. Merged
inputs use an internal, hashed copy of each paper; origin paths are descriptive
only. Hashes establish file identity, not correctness of the source reading.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import shutil

FORMAT = "ca_pairing_evidence_1"


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def contained(root, raw):
    root = Path(root).resolve(strict=True)
    name = str(raw)
    path = Path(name)
    if not name or path.is_absolute() or ":" in name or ".." in path.parts or name.startswith(("/", "\\")):
        raise ValueError(f"Figure evidence path must be internal and relative: {name}")
    resolved = (root / path).resolve(strict=True)
    if not resolved.is_relative_to(root):
        raise ValueError(f"Figure evidence path escapes source: {name}")
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink() or getattr(current.lstat(), "st_file_attributes", 0) & 1024:
            raise ValueError(f"Figure evidence symlink/junction is forbidden: {name}")
    return resolved


def files_under(root):
    root = Path(root)
    if root.is_symlink() or getattr(root.lstat(), "st_file_attributes", 0) & 1024:
        raise ValueError("Evidence source root must not be a symlink/junction")
    found = []
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.relative_to(root).parts:
            continue
        contained(root, path.relative_to(root))
        if path.is_file():
            found.append(path)
    return found


def freeze_papers(folders, output):
    """Copy source evidence into a fresh merged output and freeze every file."""
    from abstract_scope import freeze_abstract_capsule, validate_abstract_output
    output = Path(output)
    records = []
    for source in folders:
        source = Path(source)
        paths = files_under(source)  # reject links before copying anything
        abstract = validate_abstract_output(source)
        if abstract["errors"]:
            raise ValueError("Source abstract contract invalid before freezing: " + "; ".join(abstract["errors"]))
        target = output / "_evidence" / source.name
        target.mkdir(parents=True, exist_ok=False)
        for path in paths:
            relative = path.relative_to(source)
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            expected = digest(path)
            shutil.copyfile(path, dest)
            if digest(path) != expected or digest(dest) != expected:
                raise ValueError(f"Evidence changed while freezing: {source.name}/{relative}")
        freeze_abstract_capsule(source, target)
        # Include the newly derived portable anchor in the same immutable
        # evidence inventory used by subsequent pairing validation.
        members = [{"path": p.relative_to(target).as_posix(), "sha256": digest(p)}
                   for p in files_under(target)]
        records.append({"paper_id": source.name, "root": target.relative_to(output).as_posix(),
                        "original_directory": str(source.resolve()), "files": members})
    manifest = {"format": FORMAT, "analysis_ready": False, "papers": records}
    with (output / "pairing_evidence_manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    # Each correction baseline remains scoped to its original single-paper
    # package. A batch is not silently relabelled as an initial extraction.
    correction_refs = [{"paper_id": r["paper_id"], "paper_root": r["root"],
                        "manifest": r["root"] + "/change_log_manifest.json"}
                       for r in records if any(f["path"] == "change_log_manifest.json" for f in r["files"])]
    if correction_refs:
        with (output / "merged_change_log_manifest.json").open("x", encoding="utf-8") as stream:
            json.dump({"format": "merged_source_references_1", "analysis_ready": False,
                       "papers": correction_refs}, stream, ensure_ascii=False, indent=2)
    return manifest


def current_roots(source, paper_ids):
    source = Path(source)
    files_under(source)  # do not follow external links, including at API entry
    source = source.resolve(strict=True)
    path = source / "pairing_evidence_manifest.json"
    if not path.exists():
        if (source / "evidence_origins.json").exists() or set(paper_ids) != {source.name}:
            raise ValueError("Merged figure pairing requires an internal frozen evidence manifest; external evidence_origins is not trusted")
        return {source.name: source}, {source.name: "current_single_paper"}
    obj = json.loads(path.read_text(encoding="utf-8"))
    if obj.get("format") != FORMAT or obj.get("analysis_ready") is not False:
        raise ValueError("Invalid figure pairing evidence manifest")
    roots, versions = {}, {}
    for item in obj.get("papers", []):
        pid = item.get("paper_id")
        if pid in roots or pid not in paper_ids or not re.fullmatch(r"[A-Z][0-9]{4,6}", pid or ""):
            raise ValueError("Unknown/duplicate paper in frozen evidence manifest")
        if item.get("root") != "_evidence/" + pid:
            raise ValueError("Frozen evidence root must be internal _evidence/paper_id")
        root = contained(source, item["root"])
        members = item.get("files", [])
        names = [f.get("path") for f in members]
        if len(names) != len(set(names)) or not names:
            raise ValueError("Frozen evidence file inventory is missing or duplicated")
        actual = {p.relative_to(root).as_posix() for p in files_under(root)}
        if actual != set(names):
            raise ValueError(f"Frozen evidence inventory changed: {pid}")
        for entry in members:
            if digest(contained(root, entry["path"])) != entry.get("sha256"):
                raise ValueError(f"Frozen evidence file changed: {pid}/{entry['path']}")
        roots[pid] = root
        versions[pid] = digest(path)
    if set(roots) != set(paper_ids):
        raise ValueError("Frozen evidence must cover every input paper exactly once")
    return roots, versions


def _rows(path):
    from validate_extraction import read_csv
    _, rows, issues = read_csv(path)
    if issues:
        raise ValueError("; ".join(issues))
    return rows


def _same_rows(actual, expected, name):
    def canonical(rows):
        return Counter(json.dumps({k: str(v if v is not None else "") for k, v in r.items()},
                                  sort_keys=True, ensure_ascii=False) for r in rows)
    if canonical(actual) != canonical(expected):
        raise ValueError(f"Pairing input differs from current source evidence: {name}")


def current_source_snapshot(source, tables, evidence, metadata, scopes, result_types):
    """Check current frozen files and supplied rows, with no eligibility waiver."""
    from evidence_contract import SIDECAR_HEADERS
    roots, versions = current_roots(source, {r["paper_id"] for r in tables["papers"]})
    supplied = dict(tables, observation_evidence=evidence, metadata_evidence=metadata,
                    arm_scopes=scopes, observation_result_types=result_types)
    for name, rows in supplied.items():
        saved = []
        for root in roots.values():
            file = root / (name + ".csv")
            if file.exists():
                saved.extend(_rows(file))
        _same_rows(rows, saved, name)
    if (Path(source) / "pairing_evidence_manifest.json").exists():
        for name in SIDECAR_HEADERS:
            path = Path(source) / (name + ".csv")
            saved = []
            for root in roots.values():
                origin = root / (name + ".csv")
                if origin.exists():
                    saved.extend(_rows(origin))
            if path.exists():
                _same_rows(_rows(path), saved, name)
            elif saved:
                raise ValueError(f"Merged source sidecar missing: {name}")
    return roots, versions


def verify_rendered_source(root, pid):
    """Source review mode must not downgrade changed pixels into pending data."""
    render = json.loads((root / "source/render_manifest.json").read_text(encoding="utf-8-sig"))
    for page in render.get("pages", []):
        image = contained(root, "source/" + page.get("image", ""))
        if not page.get("image_sha256") or digest(image) != page["image_sha256"]:
            raise ValueError(f"{pid}: rendered source image hash missing or changed")
        if page.get("text_sha256"):
            if digest(contained(root, "source/" + page.get("text", ""))) != page["text_sha256"]:
                raise ValueError(f"{pid}: rendered source text changed")


def validate_review_delivery(source, tables, evidence, metadata, scopes, result_types):
    """Retain incomplete sources for review; never use their numeric candidates.

    Each paper either follows the existing strict bridge unchanged or is held
    in full. A previously saved validation report is never an input decision.
    """
    from evidence_contract import TABLES
    from validate_extraction import validate_paper
    roots, versions = current_source_snapshot(source, tables, evidence, metadata, scopes, result_types)
    output = {"figure_provenance": {}, "source_pending": {}, "analysis_pending": {}, "source_validation": [],
              "pending_review": [], "review_delivery_complete": True,
              "source_accuracy_verified": False, "analysis_ready": False}
    for pid, root in roots.items():
        report = validate_paper(root)
        if report["errors"]:
            raise ValueError(f"{pid}: review delivery rejected structural source errors: " + "; ".join(report["errors"]))
        verify_rendered_source(root, pid)
        source_tables = {name: _rows(root / (name + ".csv")) for name in TABLES}
        source_sidecars = [(_rows(root / (name + ".csv")) if (root / (name + ".csv")).exists() else [])
            for name in ("observation_evidence", "metadata_evidence", "arm_scopes", "observation_result_types")]
        # The strict bridge alone decides the existing narrowly permitted
        # mean-only exception. A review mode label cannot widen that exception.
        strict_failure = ""
        try:
            proofs = validate_figure_pairing(root, source_tables, *source_sidecars)
        except ValueError as exc:
            if not report["blockers"] and not report.get("analysis_holds"):
                raise
            proofs = {}
            strict_failure = str(exc)
        held = bool(strict_failure)
        report = dict(report, current_source_root=str(root), source_snapshot=versions[pid],
                      numeric_pairing_held=held, strict_bridge_failure=strict_failure,
                      review_delivery_complete=True, source_accuracy_verified=False, analysis_ready=False)
        output["source_validation"].append(report)
        if held:
            if report["blockers"]:
                output["source_pending"][pid] = list(report["blockers"])
            if report.get("analysis_holds"):
                output["analysis_pending"][pid] = list(report["analysis_holds"])
            ledger_path = root / "source_result_ledger.csv"
            output["pending_review"].append({"paper_id": pid, "source_root": str(root),
                "source_snapshot": versions[pid], "blockers": list(report["blockers"]),
                "analysis_holds": list(report.get("analysis_holds", [])),
                "strict_bridge_failure": strict_failure,
                "policy": "Whole paper withheld from numeric pairing; original records and candidates retained without standardization or imputation.",
                "arm_observations": source_tables["arm_observations"],
                "source_result_ledger": _rows(ledger_path) if ledger_path.exists() else [],
                "analysis_ready": False, "source_accuracy_verified": False})
        else:
            output["figure_provenance"].update(proofs)
    # Catch a change during revalidation, including deletion/addition of a
    # frozen sidecar. This is an integrity check, not a source-accuracy claim.
    current_source_snapshot(source, tables, evidence, metadata, scopes, result_types)
    return output


def validate_figure_pairing(source, tables, evidence, metadata, scopes, result_types):
    """Return per-AO verified provenance, or fail closed for any source defect.

    Source review is still a human judgement. Only the exact unavailable-error
    blocker for a recomputed, usable mean with an unreadable/unknown error may
    remain; all other errors and blockers prevent numeric pair selection.
    """
    from validate_extraction import validate_paper
    from digitize_xy_points import load_values
    from numeric_contract import validate_conversion_contract
    roots, versions = current_source_snapshot(source, tables, evidence, metadata, scopes, result_types)
    result = {}
    for pid, root in roots.items():
        review = json.loads((root / "paper_review.json").read_text(encoding="utf-8-sig"))
        paper_report = validate_paper(root)
        if paper_report.get("analysis_holds"):
            raise ValueError(f"{pid}: numeric pairing held for later analysis decisions: " + "; ".join(paper_report["analysis_holds"]))
        ev_rows = _rows(root / "observation_evidence.csv")
        position_path = root / "visual_value_positions.csv"
        positions = _rows(position_path) if position_path.exists() else []
        has_figure = bool(positions) or any(r.get("source_kind") in {"figure_printed", "figure_digitized"} or r.get("digitization_id") for r in ev_rows)
        if not has_figure:
            if paper_report["errors"] or paper_report["blockers"]:
                raise ValueError(f"{pid}: current source validation failed: " + "; ".join(paper_report["errors"] + paper_report["blockers"]))
            continue
        if review.get("visual_contract_version") != "1" or review.get("review_contract_version") != "2.3":
            raise ValueError(f"{pid}: figure pairing requires complete current visual and result contracts")
        verify_rendered_source(root, pid)
        observations = {r["arm_observation_id"]: r for r in _rows(root / "arm_observations.csv")}
        evs = {r["arm_observation_id"]: r for r in ev_rows}
        by_oid, by_point = defaultdict(list), Counter()
        for pos in positions:
            if pos.get("arm_observation_id"):
                by_oid[pos["arm_observation_id"]].append(pos)
            if pos.get("bundle_dir"):
                by_point[(pos["bundle_dir"], pos.get("point_id"))] += 1
        allowed_blockers = set()
        for oid, candidates in by_oid.items():
            if len(candidates) != 1:
                raise ValueError(f"{oid}: figure pairing requires one AO/visual-position mapping")
            pos = candidates[0]
            core, ev = observations[oid], evs[oid]
            proof = {"paper_root": str(root), "source_snapshot": versions[pid],
                     "position_id": pos["position_id"], "mean_capture": pos.get("mean_capture"),
                     "uncertainty_capture": pos.get("uncertainty_capture"), "precision_flags": [],
                     "analysis_ready": False, "source_accuracy_verified": False,
                     "notes": ["current full visual/result contracts revalidated; source interpretation remains a human judgement"]}
            if pos.get("bundle_dir"):
                bundle = contained(root, pos["bundle_dir"])
                if by_point[(pos["bundle_dir"], pos.get("point_id"))] != 1:
                    raise ValueError(f"{oid}: point reused by multiple visual positions")
                values = load_values(bundle, require_valid=True)  # recompute frozen coordinates now
                points = [p for p in values if p["point_id"] == pos.get("point_id")]
                if len(points) != 1:
                    raise ValueError(f"{oid}: exactly one verified coordinate point required")
                point = points[0]
                for first_unit, next_unit, factor in (
                    (point["axis_unit_raw"], point["output_unit"], point["unit_factor"]),
                    (point["output_unit"], core.get("unit_reported"), pos.get("graph_to_reported_factor")),
                ):
                    conversion = validate_conversion_contract(first_unit, next_unit, factor)
                    if conversion["errors"] or conversion["blockers"]:
                        raise ValueError(f"{oid}: figure unit conversion: " + "; ".join(conversion["errors"] + conversion["blockers"]))
                if pos.get("mean_capture") == "digitized" and (point["mean_usable"] != "yes" or point["unit_status"] != "confirmed"):
                    raise ValueError(f"{oid}: graph mean is not independently usable")
                proof.update(bundle_dir=str(bundle), bundle_manifest_sha256=digest(bundle / "bundle_manifest.json"),
                             point_id=point["point_id"], precision_flags=json.loads(point["precision_flags"]),
                             bounds_interpretation=point["bounds_interpretation"],
                             evidence_reference=json.loads(point["evidence_reference"]))
                if (pos.get("uncertainty_capture") == "unavailable" and point["mean_usable"] == "yes"
                        and point["unit_status"] == "confirmed" and point["uncertainty_usable"] == "no"
                        and point["uncertainty_status"] in {"unreadable", "below_resolution", "type_unresolved"}
                        and not point["uncertainty_value"] and not core.get("uncertainty_value")
                        and ev.get("uncertainty_scale") == "none"):
                    allowed_blockers.add(f"visual position {pos['position_id']}: graphical uncertainty remains unavailable")
                    # The general completeness validator deliberately blocks
                    # absent known SD/SE. Preserve that incomplete-delivery
                    # status while permitting only the independently usable
                    # mean in this review-only candidate path.
                    allowed_blockers.add(f"{oid}: uncertainty type given without value")
                    proof["notes"].append("mean-only review candidate; source uncertainty unavailable; no SD imputation")
                proof["notes"].extend("graph precision flag: " + f for f in proof["precision_flags"])
                proof["notes"].append("pixel_reading_sensitivity_not_statistical_ci")
            elif ev.get("source_kind") == "figure_digitized" or pos.get("mean_capture") == "digitized" or pos.get("uncertainty_capture") == "digitized":
                raise ValueError(f"{oid}: legacy coordinate links do not freeze the complete measurement identity; create a reviewed xy_v1 identity-bearing bundle before automatic figure pairing")
            result[oid] = proof
        errors = paper_report["errors"]
        blockers = [b for b in paper_report["blockers"] if b not in allowed_blockers]
        if errors or blockers:
            raise ValueError(f"{pid}: figure source validation failed: " + "; ".join(errors + blockers))
        for oid, ev in evs.items():
            if ev.get("source_kind") in {"figure_printed", "figure_digitized"} and oid not in result:
                raise ValueError(f"{oid}: figure observation has no unique visual position")
    return result
