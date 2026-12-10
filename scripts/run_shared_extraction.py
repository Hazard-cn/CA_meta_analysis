"""One source extraction and one full semantic review; local expansion/validation.

Every CLI invocation is separately metered. Failed attempts remain on disk.
Existing stages are never overwritten. Scientific gates are not weakened.
"""
from pathlib import Path
import argparse, json, shutil, time, collections
from datetime import datetime, timezone
from run_semantic_extraction import prepare as base_prepare
from run_extraction import PACKAGE, verify_prepared
from prepare_pdf import sha256
from metered_codex import run
from shared_materialize import review_targets, apply_review
from shared_evidence import fingerprint, compact_metadata, group_issues
from evidence_contract import RELEASE_VERSION
from validate_extraction import validate_paper


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def save(path, data, exclusive=True):
    with Path(path).open("x" if exclusive else "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def prepare(pdfdir, output, papers):
    batch = base_prepare(pdfdir, output, papers)
    record = load(batch / "batch_preparation.json")
    for entry in record["papers"]:
        folder = batch / entry["folder"]
        shutil.copy2(PACKAGE / "docs/shared_semantic_protocol.md",
                     folder / "semantic_input/shared_protocol.md")
        prompt = (PACKAGE / "prompts/shared_extraction_zh.md").read_text(encoding="utf-8")
        prompt += (f'\npaper_id={entry["paper_id"]}\n本篇目录={folder}\n'
                   f'packet_sha256={sha256(folder / "semantic_input/source_lines.json")}\n'
                   f'编译命令（目录已存在则递增）：C:/Python314/python.exe '
                   f'{PACKAGE.as_posix()}/scripts/shared_materialize.py --paper . '
                   '--plan extraction_plan.json --output build_01\n')
        (folder / "task_prompt.md").write_text(prompt, encoding="utf-8")
        entry["task_prompt_sha256"] = sha256(folder / "task_prompt.md")
        entry["semantic_input_hashes"] = {
            p.name: sha256(p) for p in (folder / "semantic_input").iterdir() if p.is_file()}
    record.update(execution_route="shared_v286",
                  prompt_sha256=sha256(PACKAGE / "prompts/shared_extraction_zh.md"))
    save(batch / "batch_preparation.json", record, False)
    return batch


def verify(entry, folder, generated=True):
    verify_prepared(entry, folder, allow_generated=generated)
    for name, expected in entry["semantic_input_hashes"].items():
        if sha256(folder / "semantic_input" / name) != expected:
            raise ValueError("Frozen semantic input changed: " + name)


def successful_build(folder, effective_plan, reviewed):
    candidates = []
    for marker in folder.glob("build_*/shared_materialization.json"):
        out = marker.parent
        if fingerprint(load(out / "effective_semantic_plan.json")) != fingerprint(effective_plan):
            continue
        coverage = load(marker)["shared_extension"]["source_review_coverage"]
        if reviewed and not coverage.get("source_review_declared_complete"):
            continue
        candidates.append(out)
    if not candidates:
        raise ValueError("No successful matching local build; inspect exact plan errors/coverage and continue this attempt")
    return max(candidates, key=lambda p: (p / "shared_materialization.json").stat().st_mtime_ns)


def install_stage(folder, build, destination, entry, semantic_review=None, audit_dir=None):
    """Immutable stage snapshot; both stages belong to the same initial extraction.

    audit_dir defaults to <destination parent>/audit (single-paper layout);
    batch callers pass a per-paper directory to avoid collisions.
    """
    started = time.perf_counter()
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError(destination)
    if destination.name != entry["paper_id"]:
        raise ValueError("Stage directory must be the actual paper_id")
    destination.mkdir(parents=True)
    for p in folder.iterdir():
        if p.is_file() and p.suffix in (".json", ".csv", ".md"):
            shutil.copy2(p, destination / p.name)
    for name in ("source", "semantic_input", "figure_bundle", "abstract_capsule"):
        if (folder / name).exists():
            shutil.copytree(folder / name, destination / name)
    for p in build.iterdir():
        if p.is_file():
            shutil.copy2(p, destination / p.name)
    plan = load(build / "effective_semantic_plan.json")
    if semantic_review:
        shutil.copy2(semantic_review, destination / "semantic_review.json")
    review = load(destination / "paper_review.json")
    coverage = load(build / "shared_materialization.json")["shared_extension"]["source_review_coverage"]
    complete = bool(coverage.get("source_review_declared_complete")) and bool(semantic_review)
    review.update(release_version=RELEASE_VERSION, pdf_page_count=len(plan["viewed_pages"]),
                  reviewed_pdf_pages=plan["viewed_pages"],
                  reviewer="codex_model_semantic_review" if complete else "codex_source_extraction",
                  review_status="reviewed" if complete else "pending",
                  independent_review_status="pending", independent_reviewer="",
                  full_text_crosscheck_complete=complete, metadata_review_complete=complete,
                  inventory_complete=False,
                  pending_items=[
                      "Model source review and local expansion are not independent human certification.",
                      "Full formal contracts remain enforced; genuine source limits and unresolved interface holds are retained.",
                      "Source conflicts are not counted as extraction defects."])
    save(destination / "paper_review.json", review, False)
    save(destination / "stage_lineage.json", {
        "source_preparation": str(folder), "materialization": str(build),
        "source_pdf_sha256": entry["pdf_sha256"],
        "effective_plan_sha256": fingerprint(plan),
        "semantic_review": str(semantic_review) if semantic_review else None,
        "source_accuracy_verified": False, "analysis_ready": False})
    audit = Path(audit_dir) if audit_dir else destination.parent / "audit"
    audit.mkdir(parents=bool(audit_dir))
    t = time.perf_counter()
    report = validate_paper(destination)
    validation_seconds = time.perf_counter() - t
    save(audit / "full_validation.json", report)
    grouped = group_issues(destination, report, audit / "issue_groups.json")
    shared = compact_metadata(destination, audit / "shared_metadata_evidence.json")
    brief = {
        "raw_counts": {k: len(report.get(k, [])) for k in ("errors", "blockers", "warnings")},
        "issue_group_count": len(grouped["groups"]),
        "metadata_rows": shared["row_count"], "shared_metadata_groups": shared["group_count"],
        "review_coverage": coverage,
        "local_validation_seconds": validation_seconds,
        "local_install_and_validation_seconds": time.perf_counter() - started,
        "extraction_complete": report.get("extraction_complete", False),
        "source_accuracy_verified": False, "analysis_ready": False,
        "boundary": "Groups preserve every original finding; no scientific status is cleared by grouping."}
    save(audit / "stage_summary.json", brief)
    return brief, grouped


def prepare_review(folder, stage, grouped, summary):
    target = folder / "review_input"
    target.mkdir()
    plan = load(folder / "extraction_plan.json")
    save(target / "review_targets.json", review_targets(plan))
    save(target / "issue_groups.json", grouped)
    index = [{k: g[k] for k in ("group_id", "severity", "rule", "count", "scope_sha256")} |
             {"record_examples": g["affected_record_ids"][:2]} for g in grouped["groups"]]
    save(target / "issue_index.json", index)
    families = collections.Counter((g["severity"], g["rule"].split(":", 1)[0][:160]) for g in grouped["groups"])
    compact_summary = {k: v for k, v in summary.items() if k != "review_coverage"}
    compact_summary["review_coverage"] = {
        k: v for k, v in summary["review_coverage"].items() if k != "missing"}
    compact_summary["required_review_targets"] = len(review_targets(plan))
    save(target / "review_brief.json", {
        "stage_summary": compact_summary, "input_plan_sha256": fingerprint(plan),
        "structural_error_groups": [g for g in index if g["severity"] == "errors"],
        "display_family_counts": [{"severity": k[0], "prefix": k[1], "source_scoped_groups": n}
                                 for k, n in sorted(families.items())],
        "display_family_boundary": "Prefix counts are navigation only; they never assert a common source judgment or replace source-scoped groups.",
        "instruction": "Read the source and shared plan once. Start with structural_error_groups and source coverage. Filter issue_index only for a specific unresolved topic; do not print every blocker. Open source-scoped groups when judging scope. Do not retry unchanged source gaps or change their gates.",
        "formal_gate_note": "Missing frozen abstract authority, unresolved ontology or comparison approval can remain blocked after source review. Source-resolvable omissions still require repair.",
        "initial_stage": str(stage)})
    prompt = (PACKAGE / "prompts/shared_source_review_zh.md").read_text(encoding="utf-8")
    prompt += (f"\ninput_plan_sha256={fingerprint(plan)}\n"
               f"编译命令（新build目录）：C:/Python314/python.exe {PACKAGE.as_posix()}/scripts/shared_materialize.py "
               "--paper . --plan extraction_plan.json --review semantic_review.json --output build_review_01\n"
               "extraction_plan.json为本次初提冻结输入，不得直接修改；修正全部放semantic_review.json。\n")
    (folder / "source_review_prompt.md").write_text(prompt, encoding="utf-8")
    return folder / "source_review_prompt.md"


def next_attempt(folder, prefix):
    root = folder / "telemetry"
    for invocation in root.glob("*/invocation.json"):
        if not (invocation.parent / "usage_summary.json").exists():
            raise ValueError("Existing invocation has no completion record; do not duplicate an active run")
    return 1 + len(list(root.glob(prefix + "_*/invocation.json")))


def matching_output(folder, reviewed=False):
    try:
        plan = load(folder / "extraction_plan.json")
        if reviewed:
            plan, _ = apply_review(plan, load(folder / "semantic_review.json"), folder)
        return successful_build(folder, plan, reviewed), None
    except (ValueError, KeyError, FileNotFoundError, IndexError, TypeError) as error:
        return None, str(error)


def pending_state(batch, entry, phase, attempt, reason):
    result = {"paper_id": entry["paper_id"], "status": "incomplete_requires_continuation",
              "phase": phase, "attempt": attempt, "reason": reason,
              "source_accuracy_verified": False, "analysis_ready": False,
              "ended_at_utc": datetime.now(timezone.utc).isoformat(),
              "all_prior_costs_retained": True}
    save(batch / f'{entry["paper_id"]}_{phase}_pending_{attempt:02d}.json', result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 3


def continuation_prompt(folder, prefix, number, base, failure):
    previous = sorted((folder / "telemetry").glob(prefix + "_*/last_message.txt"))
    prior = previous[-1].read_text(encoding="utf-8")[-4000:] if previous else ""
    text = base + (
        "\n\n本次为同一篇的续跑，全部前序成本已计入。原始输入没有改变。"
        "不得只完成阅读、列出待办或报告未完成后结束。请尽快落盘计划/补丁，再逐步补齐现有原文能解决的内容。"
        "上一次未形成可交付结果，具体状态：" + str(failure) +
        "\n上一调用的过程摘要仅供定位，不能代替原文证据：\n" + prior)
    if prefix == "extraction":
        text += ("\n前序已经逐页查阅原文；本次重点完成源格、共享字段、正文、统计、元信息和管理规则的绑定。"
                 "按需要重看相关页图，不要求重复做一次阅读总结。尽快创建extraction_plan.json，"
                 "不能只留下内存计划。最后必须本地编译并处理可修复错误；后续另有一次完整原文语义复核。")
    else:
        text += ("\n已有审核记录与补丁保留，只处理尚未解决的来源项、缺少的审核记录或具体本地错误。"
                 "不要重做已记录且未变化的完整复核，不改初提计划，不重写CSV。")
    path = folder / f"continuation_{prefix}_{number:02d}.md"
    path.write_text(text, encoding="utf-8")
    return path


def execute(batch):
    batch = Path(batch).resolve()
    record = load(batch / "batch_preparation.json")
    if record["execution_route"] != "shared_v286":
        raise ValueError("Wrong execution route")
    for entry in record["papers"]:
        folder = batch / entry["folder"]
        verify(entry, folder)
        build, failure = matching_output(folder, False)
        if build is None:
            attempt = next_attempt(folder, "extraction")
            prompt = folder / "task_prompt.md"
            if attempt > 1:
                prompt = continuation_prompt(folder, "extraction", attempt,
                                             prompt.read_text(encoding="utf-8"), failure)
            initial = run(folder, prompt, folder / f"telemetry/extraction_{attempt:02d}",
                          tier="default", stage="source_extraction_and_local_expansion",
                          attempt_reason="fresh_source_only" if attempt == 1 else "finish_unresolved_extraction")
            verify(entry, folder)
            if not initial["usage_complete"]:
                return pending_state(batch, entry, "extraction", attempt, "CLI usage/process incomplete; not assigned zero cost")
            build, failure = matching_output(folder, False)
            if build is None:
                return pending_state(batch, entry, "extraction", attempt, failure)
        plan = load(folder / "extraction_plan.json")
        initial_stage = batch / "stages/initial" / entry["paper_id"]
        if not initial_stage.exists():
            summary, grouped = install_stage(folder, build, initial_stage, entry)
        else:
            if load(initial_stage / "stage_lineage.json")["effective_plan_sha256"] != fingerprint(plan):
                raise ValueError("Initial source plan changed after its frozen stage")
            summary = load(initial_stage.parent / "audit/stage_summary.json")
            grouped = load(initial_stage.parent / "audit/issue_groups.json")
        prompt = folder / "source_review_prompt.md"
        if not prompt.exists():
            prompt = prepare_review(folder, initial_stage, grouped, summary)
        final_build, failure = matching_output(folder, True)
        if final_build is None:
            attempt = next_attempt(folder, "semantic_review")
            if attempt > 1:
                prompt = continuation_prompt(folder, "semantic_review", attempt,
                                             prompt.read_text(encoding="utf-8"), failure)
            frozen_plan = sha256(folder / "extraction_plan.json")
            review_usage = run(folder, prompt, folder / f"telemetry/semantic_review_{attempt:02d}",
                               tier="default", stage="full_source_semantic_review" if attempt == 1 else "unresolved_semantic_patch",
                               attempt_reason="one_complete_source_review" if attempt == 1 else "finish_only_unresolved_source_review")
            verify(entry, folder)
            if sha256(folder / "extraction_plan.json") != frozen_plan:
                raise ValueError("Review changed frozen initial plan")
            if not review_usage["usage_complete"]:
                return pending_state(batch, entry, "semantic_review", attempt, "CLI usage/process incomplete")
            final_build, failure = matching_output(folder, True)
            if final_build is None:
                return pending_state(batch, entry, "semantic_review", attempt, failure)
        review_path = folder / "semantic_review.json"
        effective, changes = apply_review(plan, load(review_path), folder)
        final_stage = batch / "stages/reviewed" / entry["paper_id"]
        final_summary, final_groups = install_stage(folder, final_build, final_stage, entry, review_path)
        save(batch / (entry["paper_id"] + "_pipeline_result.json"), {
            "initial_stage": str(initial_stage), "reviewed_stage": str(final_stage),
            "initial_summary": summary, "reviewed_summary": final_summary,
            "semantic_patch_count": len(changes),
            "completed_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_accuracy_verified": False, "analysis_ready": False,
            "quality_evaluation_required": True})
        print(json.dumps({"paper_id": entry["paper_id"], "stage": "reviewed",
                          "path": str(final_stage), "formal_gates": final_summary["raw_counts"]}), flush=True)
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pdf-dir", type=Path)
    p.add_argument("--output-dir", type=Path)
    p.add_argument("--paper-ids", nargs="+", default=[])
    p.add_argument("--prepared-dir", type=Path)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args()
    batch = args.prepared_dir or prepare(args.pdf_dir, args.output_dir, args.paper_ids)
    if args.execute:
        raise SystemExit(execute(batch))
    else:
        print(batch)


if __name__ == "__main__":
    main()
