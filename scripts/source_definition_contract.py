"""Source-bound definition reviews, independent of later analytical decisions.

This checks evidence identity and review declarations, not the truth of a PDF
interpretation. It never grants numerical completeness or analysis readiness.
The original abstract decision stays immutable; reviews resolve exact targets.
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import re
import unicodedata

FORMAT = "ca_source_definition_reviews_1"
FILE_NAME = "source_definition_reviews.json"


def target_key(target):
    return tuple(target.get(k) for k in ("family", "source_term", "role"))


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _normal(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def _asset(folder, relative):
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("source evidence requires a relative file path")
    item = Path(relative)
    if item.is_absolute() or ".." in item.parts:
        raise ValueError("source evidence must stay inside the paper directory")
    path = folder / item
    for node in (path, *path.parents):
        if node == folder.parent:
            break
        if node.is_symlink() or (node.exists() and getattr(node.lstat(), "st_file_attributes", 0) & 1024):
            raise ValueError("source evidence cannot use symlinks or junctions")
    if not path.resolve().is_relative_to(folder) or not path.is_file():
        raise ValueError("source evidence missing or outside paper directory")
    return path


def _strings(values, label):
    if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError(f"{label} must be a list of nonempty strings")
    if len(values) != len(set(values)):
        raise ValueError(f"{label} contains duplicates")
    return values


def validate_source_definition_reviews(folder, verified):
    """Validate optional reviews against an already-verified abstract authority.

    ``verified`` contains paper_id, targets, decision_sha256, source_pdf_sha256.
    Missing or malformed evidence never removes a source-pending target.
    """
    folder = Path(folder).resolve()
    targets = verified["targets"]
    original_pending = [dict(t) for t in targets if t["definition_status"] == "pending_definition"]
    result = {"errors": [], "blockers": [], "original_pending_targets": original_pending,
              "resolved_targets": [], "pending_targets": list(original_pending),
              "remaining_source_fields": [], "retained_unmapped_observation_ids": [],
              "analysis_holds": [], "analysis_policy_notes": [],
              "current_teacher_questions": [], "source_accuracy_verified": False,
              "analysis_ready": False}
    path = folder / FILE_NAME
    if path.exists():
        try:
            _asset(folder, FILE_NAME)
            obj = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(obj, dict) or obj.get("format") != FORMAT:
                raise ValueError("unsupported source definition review format")
            for field in ("paper_id", "decision_sha256", "source_pdf_sha256"):
                if obj.get(field) != verified.get(field):
                    raise ValueError(f"source review {field} differs from frozen authority")
            if obj.get("analysis_ready") is not False or obj.get("source_accuracy_verified") is not False:
                raise ValueError("source definition review cannot grant readiness or numerical accuracy")
            notes = _strings(obj.get("analysis_policy_notes", []), "analysis_policy_notes")
            reviews = obj.get("reviews")
            if not isinstance(reviews, list) or any(not isinstance(r, dict) for r in reviews):
                raise ValueError("reviews must be an array of objects")
            authority = {target_key(t): t for t in targets}
            if len(authority) != len(targets):
                raise ValueError("frozen targets have duplicate identities")
            render = None
            resolved, seen, retained, fields = [], set(), [], []
            for review in reviews:
                target = review.get("target")
                if not isinstance(target, dict):
                    raise ValueError("review target must identify family, source_term and role")
                key = target_key(target)
                if key not in authority or key in seen:
                    raise ValueError("review target is unknown or duplicated")
                seen.add(key)
                status = review.get("status")
                if status not in ("source_resolved_as_reported", "source_pending"):
                    raise ValueError("review status must describe source evidence, not teacher approval")
                ids = _strings(review.get("retained_unmapped_observation_ids", []), "retained_unmapped_observation_ids")
                if status == "source_pending":
                    if not isinstance(review.get("reason"), str) or not review["reason"].strip() or ids:
                        raise ValueError("source_pending requires a reason and cannot exempt ontology mapping")
                    # An unresolved review can also reopen a previously confirmed concept.
                    if key not in {target_key(t) for t in original_pending}:
                        original_pending.append(dict(authority[key]))
                    continue
                if not isinstance(review.get("reviewer"), str) or not review["reviewer"].strip():
                    raise ValueError("source resolution requires an actual reviewer")
                definition = review.get("reported_definition")
                if not isinstance(definition, dict) or any(
                    not isinstance(definition.get(k), str) or not definition[k].strip()
                    for k in ("reported_name", "measurement_object", "quantity_basis")):
                    raise ValueError("source resolution requires reported name, measurement object and quantity basis")
                mapping = review.get("ontology_mapping_status")
                if mapping not in ("represented_as_reported", "unmapped_as_reported"):
                    raise ValueError("ontology mapping status must preserve the reported definition")
                if ids and mapping != "unmapped_as_reported":
                    raise ValueError("unmapped observation IDs require unmapped_as_reported")
                bindings = review.get("observation_bindings", [])
                if not isinstance(bindings, list) or any(not isinstance(b, dict) for b in bindings):
                    raise ValueError("observation_bindings must be an array")
                bound_ids = [b.get("arm_observation_id") for b in bindings]
                if len(bound_ids) != len(set(bound_ids)) or set(bound_ids) != set(ids):
                    raise ValueError("observation_bindings must cover exactly the unmapped IDs")
                if ids:
                    with _asset(folder, "arm_observations.csv").open(encoding="utf-8-sig", newline="") as handle:
                        rows = list(csv.DictReader(handle))
                    for binding in bindings:
                        matched = [r for r in rows if r.get("arm_observation_id") == binding["arm_observation_id"]]
                        if len(matched) != 1 or matched[0].get("paper_id") != verified["paper_id"]:
                            raise ValueError("unmapped observation ID missing, duplicated or belongs to another paper")
                        row = matched[0]
                        if row.get("outcome_id", "").strip():
                            raise ValueError("unmapped observation must not claim a standardized outcome ID")
                        if _normal(row.get("outcome_name_reported", "")) != _normal(definition["reported_name"]):
                            raise ValueError("unmapped observation name differs from the source-reviewed reported name")
                        for field in ("outcome_name_reported", "value_raw", "unit_reported", "source_pdf_page", "table_figure_id", "source_row_or_text"):
                            if field not in binding or binding[field] != row.get(field, ""):
                                raise ValueError(f"unmapped observation source binding differs: {field}")
                        if not row.get("outcome_name_reported") or not row.get("source_pdf_page"):
                            raise ValueError("unmapped observations must retain their original name and page")
                evidence = review.get("evidence")
                if not isinstance(evidence, list) or not evidence or any(not isinstance(e, dict) for e in evidence):
                    raise ValueError("source resolution requires page evidence, locator and source quote")
                if render is None:
                    render = json.loads(_asset(folder, "source/render_manifest.json").read_text(encoding="utf-8-sig"))
                    if render.get("pdf_sha256") != verified["source_pdf_sha256"]:
                        raise ValueError("source render PDF differs from frozen authority")
                for ev in evidence:
                    page = ev.get("physical_page")
                    if type(page) is not int or page < 1:
                        raise ValueError("source evidence requires a positive physical PDF page")
                    for field in ("locator", "source_quote"):
                        if not isinstance(ev.get(field), str) or not ev[field].strip():
                            raise ValueError(f"source resolution requires {field}")
                    image = _asset(folder, ev.get("page_image"))
                    pages = [p for p in render.get("pages", []) if str(p.get("page")) == str(page)]
                    if len(pages) != 1:
                        raise ValueError("source evidence page absent or duplicated in render manifest")
                    anchor = _asset(folder, "source/" + str(pages[0].get("image", "")))
                    if image != anchor or ev.get("page_image_sha256") != _sha(image):
                        raise ValueError("source evidence page image differs from render or fingerprint")
                    if pages[0].get("image_sha256") and pages[0]["image_sha256"] != _sha(image):
                        raise ValueError("rendered image fingerprint changed")
                reviewed_pages = {e["physical_page"] for e in evidence}
                for binding in bindings:
                    source_pages = {int(v) for v in re.findall(r"\d+", binding["source_pdf_page"])}
                    if not source_pages or not source_pages.issubset(reviewed_pages):
                        raise ValueError("unmapped observation page lacks linked source-review evidence")
                remaining = review.get("remaining_source_fields", [])
                if not isinstance(remaining, list):
                    raise ValueError("remaining_source_fields must be an array")
                for field in remaining:
                    if not isinstance(field, dict) or field.get("status") not in ("source_pending", "not_reported"):
                        raise ValueError("remaining source fields must distinguish pending and not_reported")
                    if any(not isinstance(field.get(k), str) or not field[k].strip() for k in ("field", "reason")):
                        raise ValueError("remaining source field requires name and reason")
                    fields.append({"target": dict(target), **field})
                if set(ids) & set(retained):
                    raise ValueError("an unmapped observation cannot have multiple source definitions")
                retained.extend(ids)
                resolved.append(dict(authority[key]))
            # All-or-nothing: malformed/contradictory review files grant no exemptions.
            result["resolved_targets"] = resolved
            result["pending_targets"] = [t for t in original_pending if target_key(t) not in {target_key(r) for r in resolved}]
            result["remaining_source_fields"] = fields
            result["retained_unmapped_observation_ids"] = retained
            result["analysis_policy_notes"] = notes
            result["analysis_holds"] = [f"{i}: retained as reported; ontology mapping and analytical inclusion deferred" for i in retained]
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            result["errors"].append(f"source definition review: {exc}")
    for target in result["pending_targets"]:
        result["blockers"].append(
            f"abstract output contract: {target['family']} / {target['source_term']} remains pending_definition; "
            "retain source evidence and resolve through a source-bound definition review; teacher approval is not required")
    for field in result["remaining_source_fields"]:
        if field["status"] == "source_pending":
            result["blockers"].append(f"source definition review: {field['target']['source_term']} / {field['field']} remains source_pending: {field['reason']}")
    return result
