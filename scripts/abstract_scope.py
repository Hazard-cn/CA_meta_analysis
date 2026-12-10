"""Load a reviewed, source-bound per-paper abstract scope without full fallback.

This is an evidence contract, not an abstract recognizer or an ontology mapper.
Definition-uncertain candidates remain pending until a source-bound full-text
review resolves their reported identity. Historical observations are retained.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import shutil
import unicodedata

FORMAT = "ca_abstract_scope_1"
DRAFT_FAMILIES = ("Yield", "SOC", "SWC", "MBC", "CE/SCE/CO2", "Cost", "WUE", "NUE")
SAMPLE_PAPERS = ("A0011", "A0025", "A0330", "A0333", "A0339", "A0510", "A0535", "A0612", "A0622", "A0629", "A0679", "A0734", "A0751", "A0901", "A1147")
CAPSULE_DIR = "abstract_scope_capsule"
CAPSULE_FORMAT = "ca_abstract_scope_capsule_1"


class AbstractScopeError(ValueError):
    """The abstract scope cannot safely drive preparation."""


class NoAbstractTargets(AbstractScopeError):
    """A reviewed abstract has no eligible target; never pass [] as full scope."""


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _normal(text):
    text = unicodedata.normalize("NFKC", str(text)).casefold()
    return re.sub(r"\s+", " ", text).strip()


def _asset(root, relative, digest, label):
    p = Path(str(relative))
    if not str(relative).strip() or p.is_absolute() or ".." in p.parts:
        raise AbstractScopeError(f"{label}: evidence asset must be a contained relative path")
    path = (root / p).resolve()
    if not path.is_relative_to(root.resolve()):
        raise AbstractScopeError(f"{label}: evidence escapes manifest directory")
    if not path.is_file() or sha256(path) != digest:
        raise AbstractScopeError(f"{label}: evidence missing or fingerprint mismatch")
    return path


def _families(values, label):
    if not isinstance(values, list) or any(v not in DRAFT_FAMILIES for v in values) or len(values) != len(set(values)):
        raise AbstractScopeError(f"{label}: expected unique draft-eight family names; Runoff is not enabled")
    return values


def load_abstract_manifest(path, expected_paper_ids=None, pdf_paths=None):
    """Validate complete coverage, reviewed boundaries, source/assets and labels.

    ``pdf_paths`` optionally supplies a paper-id/path mapping for the actual
    runner inputs, ensuring a reviewed scope is never attached to another PDF.
    Default coverage is the teacher's 15-paper sample. Callers applying this
    contract to a different reviewed batch must state its expected IDs explicitly.
    """
    path = Path(path).resolve()
    try:
        manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise AbstractScopeError(f"Unreadable abstract scope manifest: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise AbstractScopeError("Unsupported abstract scope format")
    if manifest.get("review_status") != "reviewed":
        raise AbstractScopeError("Abstract scope has not been reviewed")
    if manifest.get("include_observational") is not True or manifest.get("runoff_testing") is not False:
        raise AbstractScopeError("Teacher scope requires observational retention and Runoff testing disabled")
    if set(_families(manifest.get("draft_families"), "draft_families")) != set(DRAFT_FAMILIES):
        raise AbstractScopeError("The eight-family draft whitelist must be declared completely")
    expected = set(SAMPLE_PAPERS if expected_paper_ids is None else expected_paper_ids)
    declared = manifest.get("expected_paper_ids")
    if not isinstance(declared, list) or len(declared) != len(set(declared)) or set(declared) != expected:
        raise AbstractScopeError("Manifest expected-paper declaration is incomplete or different")
    papers = manifest.get("papers")
    if not isinstance(papers, list) or any(not isinstance(p, dict) for p in papers):
        raise AbstractScopeError("papers must be an array of objects")
    ids = [p.get("paper_id") for p in papers]
    if len(ids) != len(set(ids)) or set(ids) != expected:
        raise AbstractScopeError("Missing, duplicate or unexpected paper in abstract scope")
    if pdf_paths is not None and set(pdf_paths) != expected:
        raise AbstractScopeError("Actual PDF map must cover exactly the reviewed paper set")
    for paper in papers:
        pid = paper["paper_id"]
        if paper.get("review_status") != "reviewed" or not paper.get("reviewer") or not paper.get("review_method") or not paper.get("abstract_boundary"):
            raise AbstractScopeError(f"{pid}: complete visual abstract review is required")
        if paper.get("include_observational") is not True:
            raise AbstractScopeError(f"{pid}: observational retention must remain enabled")
        if paper.get("analysis_ready") is not False or paper.get("source_accuracy_verified") is not False:
            raise AbstractScopeError(f"{pid}: abstract review cannot grant source accuracy or analysis readiness")
        pdf = Path(pdf_paths[pid] if pdf_paths is not None else paper.get("source_pdf", ""))
        if not pdf.is_file() or sha256(pdf) != paper.get("source_pdf_sha256"):
            raise AbstractScopeError(f"{pid}: source PDF missing or fingerprint mismatch")
        text = _asset(path.parent, paper.get("reviewed_text_file", ""), paper.get("reviewed_text_sha256"), pid + " reviewed text").read_text(encoding="utf-8")
        _asset(path.parent, paper.get("raw_text_file", ""), paper.get("raw_text_sha256"), pid + " raw text")
        pages = paper.get("physical_pages")
        evidence = paper.get("evidence")
        if not isinstance(pages, list) or not pages or any(type(p) is not int or p < 1 for p in pages) or len(pages) != len(set(pages)):
            raise AbstractScopeError(f"{pid}: physical abstract pages required")
        if not isinstance(evidence, list) or len(evidence) != len(pages) or {e.get("physical_page") for e in evidence} != set(pages):
            raise AbstractScopeError(f"{pid}: page evidence must exactly cover abstract pages")
        for e in evidence:
            box = e.get("bbox_pdf_points")
            if not isinstance(box, list) or len(box) != 4 or not all(isinstance(x, (int,float)) for x in box) or box[0] >= box[2] or box[1] >= box[3]:
                raise AbstractScopeError(f"{pid}: reviewed abstract bounding box required")
            for key in ("page_image", "abstract_crop"):
                _asset(path.parent, e.get(key, ""), e.get(key + "_sha256"), pid + " " + key)
        confirmed = _families(paper.get("confirmed_families"), pid + " confirmed")
        pending = _families(paper.get("pending_families"), pid + " pending")
        selected = _families(paper.get("outcome_families"), pid + " selected")
        if set(confirmed) & set(pending) or set(selected) != set(confirmed) | set(pending):
            raise AbstractScopeError(f"{pid}: selected scope must equal distinct confirmed and pending families")
        targets = paper.get("targets")
        if not isinstance(targets, list) or any(not isinstance(t, dict) for t in targets):
            raise AbstractScopeError(f"{pid}: target source-word records required")
        by_status = {"confirmed": set(), "pending_definition": set()}
        for term in targets:
            if term.get("definition_status") not in by_status or term.get("role") not in ("objective", "result", "conclusion"):
                raise AbstractScopeError(f"{pid}: background/keywords cannot activate abstract outcomes")
            source_term = term.get("source_term", "")
            if not source_term or _normal(source_term) not in _normal(text):
                raise AbstractScopeError(f"{pid}: target words not found in reviewed abstract body")
            if term.get("family") not in selected or not term.get("notes"):
                raise AbstractScopeError(f"{pid}: target family or meaning explanation absent")
            by_status[term["definition_status"]].add(term["family"])
        if by_status["confirmed"] != set(confirmed) or by_status["pending_definition"] != set(pending):
            raise AbstractScopeError(f"{pid}: family activation lacks matching source-term evidence")
    manifest["_manifest_path"] = str(path)
    manifest["_manifest_sha256"] = sha256(path)
    return manifest


def get_paper_scope(manifest, paper_id):
    """Return a narrow evidence-collection scope; pending means not accepted."""
    if not manifest.get("_manifest_sha256") or not manifest.get("_manifest_path"):
        raise AbstractScopeError("Use load_abstract_manifest before requesting paper scope")
    if sha256(manifest["_manifest_path"]) != manifest["_manifest_sha256"]:
        raise AbstractScopeError("Abstract manifest changed after validation")
    papers = [p for p in manifest["papers"] if p["paper_id"] == paper_id]
    if len(papers) != 1:
        raise AbstractScopeError(f"No reviewed abstract scope for {paper_id}")
    paper = papers[0]
    if not paper["outcome_families"]:
        raise NoAbstractTargets(f"{paper_id}: screened_no_abstract_targets; do not run full extraction")
    result = {key: deepcopy(paper[key]) for key in ("paper_id", "outcome_families", "confirmed_families", "pending_families", "targets", "non_target_or_context_terms", "include_observational", "review_status", "notes")}
    result.update(source_manifest_sha256=manifest["_manifest_sha256"], source_pdf_sha256=paper["source_pdf_sha256"], analysis_ready=False, source_accuracy_verified=False)
    return result


def verify_prepared_abstract(record, folder):
    """Recheck frozen abstract evidence before and after runner execution.

    Ordinary batches without the abstract contract remain valid. Any of the
    decision file, task marker or preparation marker activates this check so a
    partially removed contract cannot silently become an unrestricted batch.
    """
    folder = Path(folder).resolve()
    decision_path = folder / "abstract_scope_decision.json"
    task_path = folder / "task_paths.json"
    task = json.loads(task_path.read_text(encoding="utf-8-sig"))
    active = (decision_path.exists() or record.get("abstract_scope_contract_version")
              or record.get("abstract_scope_decision_sha256")
              or task.get("abstract_scope_decision_read_only"))
    if not active:
        return {"active": False}
    if record.get("abstract_scope_contract_version") != "1":
        raise AbstractScopeError("Prepared abstract contract marker missing or downgraded")
    digest = record.get("abstract_scope_decision_sha256")
    if not decision_path.is_file() or not digest or sha256(decision_path) != digest or task.get("abstract_scope_decision_sha256") != digest:
        raise AbstractScopeError("Prepared abstract decision missing or fingerprint mismatch")
    if Path(task.get("abstract_scope_decision_read_only", "")).resolve() != decision_path:
        raise AbstractScopeError("Task points to a different abstract decision")
    decision = json.loads(decision_path.read_text(encoding="utf-8-sig"))
    manifest_path = Path(decision.get("frozen_abstract_manifest", "")).resolve()
    if not manifest_path.is_relative_to(folder.parent.parent):
        raise AbstractScopeError("Frozen abstract evidence must stay inside the teacher batch")
    manifest_digest = record.get("abstract_scope_manifest_sha256")
    if not manifest_path.is_file() or not manifest_digest or sha256(manifest_path) != manifest_digest or decision.get("source_manifest_sha256") != manifest_digest:
        raise AbstractScopeError("Frozen abstract manifest missing or fingerprint mismatch")
    expected_ids = record.get("abstract_scope_expected_paper_ids")
    if not isinstance(expected_ids, list) or not expected_ids:
        raise AbstractScopeError("Prepared abstract coverage declaration missing")
    manifest = load_abstract_manifest(manifest_path, expected_paper_ids=expected_ids)
    expected = get_paper_scope(manifest, record.get("paper_id"))
    for key, value in expected.items():
        if decision.get(key) != value:
            raise AbstractScopeError(f"Prepared abstract decision differs from reviewed manifest: {key}")
    if record.get("pdf_sha256") != expected["source_pdf_sha256"]:
        raise AbstractScopeError("Runner PDF differs from reviewed abstract PDF")
    scope = json.loads((folder / "scope_manifest.json").read_text(encoding="utf-8-sig"))
    if scope.get("mode") != "listed" or scope.get("outcome_families") != expected["outcome_families"] or scope.get("include_observational") is not True:
        raise AbstractScopeError("Runner scope differs from the per-paper reviewed abstract scope")
    if task.get("outcome_scope") != scope or record.get("include_observational") is not True:
        raise AbstractScopeError("Task or preparation changed observational/abstract scope")
    return {"active": True, "paper_id": record["paper_id"], "manifest_sha256": manifest_digest,
            "pending_families": expected["pending_families"], "targets": expected["targets"],
            "source_pdf_sha256": expected["source_pdf_sha256"], "decision_sha256": digest}


def _capsule_members(root):
    """Inventory ordinary files only; never follow copied external links."""
    root = Path(root)
    members = {}
    for path in root.rglob("*"):
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 1024:
            raise AbstractScopeError("Abstract capsule cannot contain a symlink or junction")
        if path.is_file() and path != root / "capsule_manifest.json":
            members[path.relative_to(root).as_posix()] = sha256(path)
    return members


def _json(path):
    obj = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise AbstractScopeError(f"{Path(path).name}: expected JSON object")
    return obj


def _single_manifest(original, paper_id):
    """Only coverage and the selected PDF path may change in the local view."""
    matches = [p for p in original.get("papers", []) if p.get("paper_id") == paper_id]
    if len(matches) != 1 or paper_id not in original.get("expected_paper_ids", []):
        raise AbstractScopeError("Original abstract manifest must identify this paper exactly once")
    derived = deepcopy(original)
    derived["expected_paper_ids"] = [paper_id]
    derived["papers"] = [deepcopy(matches[0])]
    derived["papers"][0]["source_pdf"] = "source.pdf"
    return derived


def verify_abstract_capsule(folder):
    """Verify a self-contained copy without weakening its original decision.

    Original preparation, decision, task and full manifest remain byte-for-byte
    evidence. The derived one-paper manifest only redirects the PDF to a local
    read-only copy and narrows coverage to this paper. No original source path
    is required to remain accessible after a legitimate frozen copy.
    """
    folder = Path(folder).resolve()
    capsule = folder / CAPSULE_DIR
    if capsule.is_symlink() or getattr(capsule.lstat(), "st_file_attributes", 0) & 1024:
        raise AbstractScopeError("Abstract capsule root cannot be a symlink or junction")
    meta = _json(capsule / "capsule_manifest.json")
    if meta.get("format") != CAPSULE_FORMAT or meta.get("paper_id") != folder.name:
        raise AbstractScopeError("Invalid abstract capsule identity")
    if meta.get("files_sha256") != _capsule_members(capsule):
        raise AbstractScopeError("Abstract capsule file inventory or fingerprint mismatch")
    for field in ("analysis_ready", "source_accuracy_verified"):
        if meta.get(field) is not False:
            raise AbstractScopeError("Abstract capsule cannot grant readiness")
    record = _json(capsule / "original_preparation_record.json")
    task = _json(capsule / "original_task_paths.json")
    original = _json(capsule / "original_manifest.json")
    decision = _json(capsule / "original_decision.json")
    if record.get("paper_id") != folder.name or record.get("abstract_scope_contract_version") != "1":
        raise AbstractScopeError("Abstract capsule preparation marker missing or changed")
    original_hash = sha256(capsule / "original_manifest.json")
    if record.get("abstract_scope_manifest_sha256") != original_hash or decision.get("source_manifest_sha256") != original_hash:
        raise AbstractScopeError("Abstract capsule original manifest differs from its preparation anchor")
    decision_hash = sha256(capsule / "original_decision.json")
    if (record.get("abstract_scope_decision_sha256") != decision_hash
            or task.get("abstract_scope_decision_sha256") != decision_hash):
        raise AbstractScopeError("Abstract capsule original decision differs from its preparation anchor")
    if not (folder / "abstract_scope_decision.json").is_file() or sha256(folder / "abstract_scope_decision.json") != decision_hash:
        raise AbstractScopeError("Copied abstract decision missing or changed")
    # A correction workflow may archive task_paths; a task left at the root
    # must still be the unmodified original, not an alternative scope authority.
    task_path = folder / "task_paths.json"
    if task_path.exists() and sha256(task_path) != sha256(capsule / "original_task_paths.json"):
        raise AbstractScopeError("Copied abstract task changed")
    expected_ids = record.get("abstract_scope_expected_paper_ids")
    if not isinstance(expected_ids, list) or expected_ids != original.get("expected_paper_ids"):
        raise AbstractScopeError("Abstract capsule lost its original coverage declaration")
    derived_path = capsule / "paper_manifest.json"
    derived = _json(derived_path)
    if derived != _single_manifest(original, folder.name):
        raise AbstractScopeError("Derived abstract manifest changed more than the controlled one-paper/PDF projection")
    local = load_abstract_manifest(derived_path, expected_paper_ids=[folder.name],
                                   pdf_paths={folder.name: capsule / "source.pdf"})
    expected = get_paper_scope(local, folder.name)
    expected["source_manifest_sha256"] = original_hash
    for key, value in expected.items():
        if decision.get(key) != value:
            raise AbstractScopeError(f"Copied abstract decision differs from original reviewed manifest: {key}")
    if record.get("pdf_sha256") != expected["source_pdf_sha256"] or record.get("include_observational") is not True:
        raise AbstractScopeError("Abstract capsule PDF or observational scope differs from preparation")
    scope = _json(folder / "scope_manifest.json")
    if (scope.get("mode") != "listed" or scope.get("outcome_families") != expected["outcome_families"]
            or scope.get("include_observational") is not True or task.get("outcome_scope") != scope):
        raise AbstractScopeError("Copied extraction scope differs from original abstract scope")
    return {"active": True, "paper_id": folder.name, "manifest_sha256": original_hash,
            "pending_families": expected["pending_families"], "targets": expected["targets"],
            "source_pdf_sha256": expected["source_pdf_sha256"], "decision_sha256": decision_hash,
            "authority": "portable_original_abstract_capsule"}


def freeze_abstract_capsule(source, target):
    """Add a portable anchor only to an already-created independent copy.

    Validate the source first. If a source already has a capsule, copy its
    bytes; never replace original decisions or convert a pending family into
    a confirmed one. Existing target files must match exactly.
    """
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target or source.is_relative_to(target) or target.is_relative_to(source):
        raise AbstractScopeError("Abstract capsule destination must be an independent copy")
    checked = validate_abstract_output(source)
    if checked["errors"]:
        raise AbstractScopeError("Cannot freeze invalid source abstract contract: " + "; ".join(checked["errors"]))
    if not checked["active"]:
        return {"active": False}
    if target.name != source.name:
        raise AbstractScopeError("Copied abstract paper ID must stay unchanged")
    capsule = target / CAPSULE_DIR
    existing = source / CAPSULE_DIR
    if existing.exists():
        verify_abstract_capsule(source)
        if not capsule.exists():
            shutil.copytree(existing, capsule)
        elif (_capsule_members(capsule) != _capsule_members(existing)
              or sha256(capsule / "capsule_manifest.json") != sha256(existing / "capsule_manifest.json")):
            raise AbstractScopeError("Existing copied abstract capsule differs from source")
        return verify_abstract_capsule(target)
    if capsule.exists():
        raise AbstractScopeError("Cannot replace an existing abstract capsule")
    batch = _json(source.parent / "batch_preparation.json")
    records = [p for p in batch.get("papers", []) if p.get("paper_id") == source.name]
    if len(records) != 1:
        raise AbstractScopeError("Original abstract preparation record required for freezing")
    record = records[0]
    decision_path = source / "abstract_scope_decision.json"
    decision = _json(decision_path)
    manifest_path = Path(decision["frozen_abstract_manifest"])
    original = _json(manifest_path)
    derived = _single_manifest(original, source.name)
    paper = derived["papers"][0]
    original_paper = next(p for p in original["papers"] if p["paper_id"] == source.name)
    capsule.mkdir(parents=True)
    shutil.copyfile(manifest_path, capsule / "original_manifest.json")
    shutil.copyfile(decision_path, capsule / "original_decision.json")
    shutil.copyfile(source / "task_paths.json", capsule / "original_task_paths.json")
    (capsule / "original_preparation_record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copyfile(original_paper["source_pdf"], capsule / "source.pdf")
    assets = {paper["raw_text_file"], paper["reviewed_text_file"]}
    for item in paper["evidence"]:
        assets.update((item["page_image"], item["abstract_crop"]))
    for relative in sorted(assets):
        dest = capsule / relative
        if dest.exists():
            raise AbstractScopeError("Abstract evidence asset collides with a capsule authority file")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest_path.parent / relative, dest)
    (capsule / "paper_manifest.json").write_text(json.dumps(derived, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = {"format": CAPSULE_FORMAT, "paper_id": source.name,
            "source_original_directory": str(source), "files_sha256": _capsule_members(capsule),
            "analysis_ready": False, "source_accuracy_verified": False}
    (capsule / "capsule_manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return verify_abstract_capsule(target)


def validate_abstract_output(folder):
    """Preserve frozen scope and resolve definitions using full-text evidence.

    The batch, teacher-batch, task and decision are independent activation
    signals. Removing one cannot turn this output into an ordinary legacy
    extraction. A source-bound review may resolve an exact original target.
    Ontology labels and teacher-approval declarations cannot waive evidence.
    """
    folder = Path(folder).resolve()
    result = {"active": False, "errors": [], "blockers": [], "pending_families": []}
    marker_keys = ("abstract_scope_contract_version", "abstract_scope_decision_sha256",
                   "abstract_scope_decision_read_only", "abstract_scope_manifest_sha256")
    objects = {}
    malformed = []
    paths = {"task": folder / "task_paths.json",
             "actual_task": folder / "actual_task_paths.json",
             "batch": folder.parent / "batch_preparation.json",
             "teacher_batch": folder.parent.parent / "teacher_batch_preparation.json"}
    for name, path in paths.items():
        if not path.exists():
            continue
        try:
            obj = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(obj, dict):
                raise ValueError("expected a JSON object")
            objects[name] = obj
        except (OSError, ValueError) as exc:
            malformed.append(f"abstract output contract {name}: {exc}")
    batch = objects.get("batch", {})
    papers = batch.get("papers", [])
    records = [p for p in papers if isinstance(p, dict) and p.get("paper_id") == folder.name] if isinstance(papers, list) else []
    signals = list(objects.values()) + records
    active = ((folder / "abstract_scope_decision.json").exists()
              or (folder / CAPSULE_DIR).exists()
              or paths["teacher_batch"].exists()
              or any(any(key in obj for key in marker_keys) for obj in signals))
    result["active"] = active
    if not active:
        if (folder / "source_definition_reviews.json").exists():
            result["errors"].append("source definition review requires a frozen abstract authority")
        return result
    result["errors"].extend(malformed)
    if len(records) > 1 or ("batch" in objects and len(records) != 1):
        result["errors"].append("abstract output contract: exactly one frozen preparation record required")
        return result
    try:
        # A present external preparation record always takes precedence. A
        # portable capsule cannot hide a changed/stricter original batch.
        if len(records) == 1:
            verified = verify_prepared_abstract(records[0], folder)
            if (folder / CAPSULE_DIR).exists():
                portable = verify_abstract_capsule(folder)
                if portable["pending_families"] != verified["pending_families"] or portable["manifest_sha256"] != verified["manifest_sha256"]:
                    raise AbstractScopeError("Portable abstract capsule conflicts with original batch")
        elif (folder / CAPSULE_DIR).exists():
            verified = verify_abstract_capsule(folder)
        else:
            raise AbstractScopeError("exactly one frozen preparation record required")
        if verified.get("active") is not True:
            raise AbstractScopeError("Abstract contract markers removed from a teacher batch")
        from source_definition_contract import validate_source_definition_reviews
        reviews = validate_source_definition_reviews(folder, verified)
        result["original_pending_families"] = verified["pending_families"]
        result["pending_families"] = list(dict.fromkeys(t["family"] for t in reviews["pending_targets"]))
        result["source_definition_review"] = reviews
        result["errors"].extend(reviews["errors"])
        result["blockers"].extend(reviews["blockers"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        result["errors"].append(f"abstract output contract: {exc}")
    return result
