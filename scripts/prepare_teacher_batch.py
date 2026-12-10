"""Prepare independent per-paper batches from visually reviewed abstracts.

No model calls and no historical edits. Every prepared batch uses the existing
runner's preparation contract, retains observational papers and receives frozen
source-bound abstract evidence. Empty reviewed scopes are recorded, never sent
to the legacy runner as an unrestricted scope.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import time

from abstract_scope import NoAbstractTargets, get_paper_scope, load_abstract_manifest, sha256
from evidence_contract import RELEASE_VERSION


def _write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _freeze(manifest, destination):
    """Copy only reviewed evidence assets, not arbitrary neighbouring files."""
    source = Path(manifest["_manifest_path"])
    destination.mkdir()
    assets = set()
    for paper in manifest["papers"]:
        assets.update([paper["raw_text_file"], paper["reviewed_text_file"]])
        for evidence in paper["evidence"]:
            assets.update([evidence["page_image"], evidence["abstract_crop"]])
    for relative in sorted(assets):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source.parent / relative, target)
    frozen = destination / "abstract_scope_manifest.json"
    shutil.copyfile(source, frozen)
    if sha256(frozen) != manifest["_manifest_sha256"]:
        raise ValueError("Abstract manifest changed while being frozen")
    return frozen


def prepare_teacher_batch(manifest_path, output_dir, *, dpi=180, expected_paper_ids=None, prepare_fn=None):
    """Build new directories only. Returns the created teacher batch record."""
    started = time.perf_counter()
    manifest = load_abstract_manifest(manifest_path, expected_paper_ids=expected_paper_ids)
    output = Path(output_dir).resolve()
    if output.exists():
        raise FileExistsError(f"Output exists; independent new directory required: {output}")
    source_parent = Path(manifest["_manifest_path"]).parent
    if output.is_relative_to(source_parent) or source_parent.is_relative_to(output):
        raise ValueError("Prepared output must be separate from reviewed abstract evidence")
    output.mkdir(parents=True)
    frozen_path = _freeze(manifest, output / "abstract_evidence")
    frozen = load_abstract_manifest(frozen_path, expected_paper_ids=expected_paper_ids)
    if prepare_fn is None:
        from run_extraction import prepare_batch
        prepare_fn = prepare_batch
    record = {"format": "ca_teacher_abstract_batch_1", "release_version": "v" + RELEASE_VERSION, "created_at_utc": datetime.now(timezone.utc).isoformat(), "abstract_scope_manifest": str(frozen_path), "abstract_scope_manifest_sha256": sha256(frozen_path), "include_observational": True, "runoff_testing": False, "status": "prepared_not_extracted", "papers": [], "source_accuracy_verified": False, "analysis_ready": False}
    for paper in frozen["papers"]:
        pid = paper["paper_id"]
        try:
            scope = get_paper_scope(frozen, pid)
        except NoAbstractTargets:
            record["papers"].append({"paper_id": pid, "status": "screened_no_abstract_targets", "outcome_families": []})
            continue
        pdf = Path(paper["source_pdf"])
        subbatch = output / ("batch_" + pid)
        t0 = time.perf_counter()
        prepare_fn(pdf.parent, subbatch, selected=(pid,), dpi=dpi, include_observational=True, outcome_scope=scope["outcome_families"])
        folder = subbatch / pid
        # All modifications below concern newly prepared artifacts, never the
        # package prompt or source/historical data. Refresh frozen task hashes.
        scope["frozen_abstract_manifest"] = str(frozen_path)
        scope["instruction"] = "仅按本篇已复核摘要范围收集全文实测证据。confirmed_families只确认摘要概念存在，不确认全部数值或可合并性。pending_families需回查全文：能据原文确定的按原报提取，通过source_definition_reviews.json记录目标原词、定义、页图、定位、引文与指纹，解除该目标的定义待核；不能确定的保留source_pending。不得自动TOC=SOC、WFPS=常规SWC、input costs=总成本。字典暂无适用编码时保留原报候选和原始数值，不强行标准化。后续纳入、分组和合并规则单列analysis_policy_notes，不列为当前请示或阻止原报提取的条件。背景、关键词、题名和非目标词不激活outcome。农户观察保留且研究类型分层；模拟值与实测值分开。不删除既有历史记录。"
        _write(folder / "abstract_scope_decision.json", scope)
        task_path = folder / "task_paths.json"
        task = json.loads(task_path.read_text(encoding="utf-8-sig"))
        task["abstract_scope_decision_read_only"] = str(folder / "abstract_scope_decision.json")
        task["abstract_scope_decision_sha256"] = sha256(folder / "abstract_scope_decision.json")
        task["abstract_scope_instruction"] = scope["instruction"]
        _write(task_path, task)
        prompt_path = folder / "task_prompt.md"
        with prompt_path.open("a", encoding="utf-8") as handle:
            handle.write("\n\n## 本篇摘要范围补充约束\n\n" + json.dumps(scope, ensure_ascii=False, indent=2) + "\n")
        batch_path = subbatch / "batch_preparation.json"
        batch = json.loads(batch_path.read_text(encoding="utf-8-sig"))
        for r in batch["papers"]:
            if r["paper_id"] == pid:
                if r.get("pdf_sha256") != scope["source_pdf_sha256"]:
                    raise ValueError(f"Runner selected a different source PDF for {pid}")
                r["task_paths_sha256"] = sha256(task_path)
                r["task_prompt_sha256"] = sha256(prompt_path)
                r["abstract_scope_decision_sha256"] = sha256(folder / "abstract_scope_decision.json")
                r["abstract_scope_contract_version"] = "1"
                r["abstract_scope_manifest_sha256"] = sha256(frozen_path)
                r["abstract_scope_expected_paper_ids"] = list(frozen["expected_paper_ids"])
        batch["abstract_scope_manifest_sha256"] = sha256(frozen_path)
        _write(batch_path, batch)
        record["papers"].append({"paper_id": pid, "status": "prepared_not_extracted", "folder": str(folder), "batch_preparation": str(batch_path), "outcome_families": scope["outcome_families"], "pending_families": scope["pending_families"], "include_observational": True, "prepare_seconds": round(time.perf_counter()-t0,3), "source_pdf_sha256": scope["source_pdf_sha256"]})
    record["prepare_total_seconds"] = round(time.perf_counter()-started,3)
    _write(output / "teacher_batch_preparation.json", record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--dpi", type=int, default=180)
    args = parser.parse_args()
    record = prepare_teacher_batch(args.manifest, args.output, dpi=args.dpi)
    print(json.dumps({"status":record["status"], "papers":len(record["papers"]), "prepare_total_seconds":record["prepare_total_seconds"], "analysis_ready":False}, ensure_ascii=False))


if __name__ == "__main__":
    main()
