"""v3.1 lean pipeline: one scoped extraction call, local triage, optional targeted patch.

Differences from run_shared_extraction (v2.8.6):
* Scope: only draft target outcomes (config/analysis_scope.json) and auxiliary
  fields are extracted; other outcomes are registered by location only
  (plan key ``outcome_registry``).
* Page images are requested only for table/figure/method pages; other pages are
  read from the text layer (viewed_pages still lists every page read).
* No unconditional full semantic review. Local triage (v3_triage) decides; a
  single targeted patch call runs only for fixable triggers, with a compact
  trigger file and only the relevant pages.
* Every model call has a wall-clock timeout and configurable reasoning effort.
* Unresolved items become grade C and land in pending_human_review.csv.

Numeric values are still read by the local compiler from source cells; the five
v1.7 tables and the full legacy validator are unchanged.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import v3_scope
from evidence_contract import RELEASE_VERSION
from metered_codex import run
from prepare_pdf import sha256
from run_extraction import PACKAGE, prepare_batch
from run_shared_extraction import (install_stage, load, next_attempt, pending_state, save,
                                   successful_build, verify)
from semantic_packet import build as build_packet
from shared_evidence import fingerprint
from shared_materialize import apply_review
from v3_triage import triage, write_outputs

ROUTE = "v3_lean"
PYTHON = "C:/Python314/python.exe"
TABLE_CAPTION = re.compile(r"^\s*(table|fig\.?|figure)\s*[0-9IVX]+", re.IGNORECASE)
METHOD_WORDS = re.compile(r"materials?\s+and\s+methods|experimental\s+(design|site|layout)|study\s+(site|area)|"
                          r"field\s+experiment|treatments?\s+(were|consisted)|statistical\s+analys|soil\s+sampling",
                          re.IGNORECASE)
REFERENCES = re.compile(r"^\s*(references|literature\s+cited|bibliography)\s*$", re.IGNORECASE)


# --------------------------------------------------------------------------
# Preparation
# --------------------------------------------------------------------------
def select_image_pages(source_lines: dict) -> dict:
    """Pages whose images are needed: tables, figures, methods; others use text."""
    pages = {}
    in_references = False
    ordered = sorted(source_lines["rows"].values(), key=lambda r: (r["page"], r.get("y", 0)))
    for row in ordered:
        info = pages.setdefault(row["page"], {"caption": False, "numeric_rows": 0, "method": False})
        if REFERENCES.match(row["text"]):
            in_references = True
        if TABLE_CAPTION.search(row["text"]):
            info["caption"] = True
        if len(row.get("cells", [])) >= 3 and not in_references:
            info["numeric_rows"] += 1
        if METHOD_WORDS.search(row["text"]) and not in_references:
            info["method"] = True
    selected, reasons = [], {}
    for page in sorted(pages):
        info = pages[page]
        why = [k for k, v in (("table_or_figure", info["caption"]), ("numeric_block", info["numeric_rows"] >= 5),
                              ("methods", info["method"])) if v]
        if why:
            selected.append(page)
            reasons[page] = why
    total = source_lines.get("pages") or (max(pages) if pages else 0)
    if not selected:
        selected = list(range(1, total + 1))
        reasons = {p: ["fallback_all_pages"] for p in selected}
    return {"image_pages": selected, "text_only_pages": [p for p in range(1, total + 1) if p not in selected],
            "reasons": reasons, "page_count": total}


def scope_protocol(config: dict) -> str:
    """Compact, positive scope rules rendered from config (single source of truth)."""
    lines = [f"# v3 分析范围与变量规则（{config['version']}）", "",
             "只完整提取下列目标结局与辅助字段；主次结局准确性要求相同。其余结局写入 outcome_registry 登记位置，不提数值。", ""]
    for family, spec in config["families"].items():
        lines.append(f"- {family}（{spec['tier']}；outcome_id {', '.join(spec['outcome_ids'])}；metric {', '.join(spec['allowed_metrics'])}）：{spec['rule']}")
    lines += ["", "辅助字段（为计算或分析需要而提取，绑定处理、土层和时间）："]
    lines += [f"- {name}：{spec['purpose']}" for name, spec in config["auxiliary_fields"].items()]
    lines += ["", "只登记位置（outcome_registry）：" + "；".join(config["registry_only"]["families"]),
              config["registry_only"]["rule"],
              'outcome_registry 每项：{"name":"原报指标名","page":页,"locator":"Table N/Fig N/Section","presentation":"table/figure/text",'
              '"years":"原报年份范围","layers":"原报土层","status":"out_of_scope"}。范围内但本篇确无可用数值时 status="in_scope_source_missing"。',
              "",
              "管理规则只需核心维度：" + ", ".join(config["management_core_dimensions"]) +
              "。其余维度若原文未报告，可用一条 selector/period 为空、status=not_reported 的规则统一处理。",
              "原文冲突：按 表 > 图 > 结果正文 > 方法 > 摘要 的优先级选用，并在 source_limitations 记录双方出处；不阻断。",
              "outcome_id 无明确定义时留空，本地规则表会按版本化同义词处理；不要为通过检查强行映射。",
              "SD/SE：确未报告时 uncertainty_policy=not_reported_source_declared；表格报告了 SD/SE 时使用 source_linked_sd_se，按 uncertainty_protocol.md 声明类型、单位、证据和来源格，数值由本地读取。需要读图时如实声明 figure_pages，仍走专项数字化路线。",
              "n：只填独立实验单位（区组/重复小区）数，聚合或边际均值留空，由本地按版本化规则处理。"]
    return "\n".join(lines) + "\n"


def ontology_digest(config: dict) -> str:
    ontology = v3_scope.load_ontology()
    wanted = {i for spec in config["families"].values() for i in spec["outcome_ids"]}
    wanted |= {i for spec in config["auxiliary_fields"].values() for i in spec.get("outcome_ids", [])}
    out = ["", "## 目标结局字典（含同义词与编码说明）"]
    for oid in sorted(wanted):
        row = ontology.get(oid)
        if row:
            out.append(json.dumps({k: row.get(k, "") for k in ("outcome_id", "outcome_domain", "outcome_name_standard",
                                                                "synonyms_examples", "outcome_metric", "suggested_standard_unit",
                                                                "coding_notes")}, ensure_ascii=False))
    return "\n".join(out) + "\n"


def field_digest() -> str:
    doc = "\n## 合法字段与枚举（由当前codebook生成）\n"
    with (PACKAGE / "codebook/variable_codebook.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for table in ("papers", "experiments", "treatment_arms", "comparisons", "arm_observations"):
        doc += "\n" + table + "\n"
        for r in rows:
            if r["table"] != table or (r["variable"].endswith("_id") and r["variable"] != "outcome_id"):
                continue
            doc += r["variable"] + ": " + r["cn_label"] + "; " + (r["allowed_values_or_range"] if r["data_type"] == "categorical" else r["unit"]) + "\n"
    return doc


def prepare(pdfdir, output, papers, config=None, paddle_tables=None, paddle_reviewed=None, external_tables=None):
    if external_tables and (paddle_tables or paddle_reviewed):
        raise ValueError("Choose external compiler sources or advisory PaddleOCR inputs, not both")
    if paddle_reviewed and not paddle_tables:
        raise ValueError("Reviewed tables require the original PaddleOCR snapshot")
    config = config or v3_scope.load_config()
    batch, record = prepare_batch(pdfdir, output, selected=papers, dpi=180)
    base = (PACKAGE / "docs/semantic_protocol.md").read_text(encoding="utf-8")
    shared = (PACKAGE / "docs/shared_semantic_protocol.md").read_text(encoding="utf-8")
    scope_doc = scope_protocol(config)
    template = (PACKAGE / "prompts/v3_extraction_zh.md").read_text(encoding="utf-8")
    for entry in record["papers"]:
        folder = batch / entry["folder"]
        data = build_packet(entry["pdf"], folder / "semantic_input", include_uncertainty=True)
        pages = select_image_pages(data)
        (folder / "semantic_input/protocol.md").write_text(base + field_digest() + ontology_digest(config), encoding="utf-8")
        (folder / "semantic_input/shared_protocol.md").write_text(shared, encoding="utf-8")
        (folder / "semantic_input/uncertainty_protocol.md").write_text(
            (PACKAGE / "docs/source_uncertainty_protocol.md").read_text(encoding="utf-8"), encoding="utf-8")
        (folder / "semantic_input/scope_protocol.md").write_text(scope_doc, encoding="utf-8")
        (folder / "semantic_input/page_plan.json").write_text(json.dumps(pages, ensure_ascii=False, indent=2), encoding="utf-8")
        prompt = template.format(
            image_pages=", ".join(str(p) for p in pages["image_pages"]),
            text_pages=", ".join(str(p) for p in pages["text_only_pages"]) or "无",
            page_count=pages["page_count"])
        prompt += (f"\npaper_id={entry['paper_id']}\n本篇目录={folder}\n"
                   f"packet_sha256={sha256(folder / 'semantic_input/source_lines.json')}\n"
                   f"编译命令（目录已存在则递增）：{PYTHON} {PACKAGE.as_posix()}/scripts/shared_materialize.py "
                   "--paper . --plan extraction_plan.json --output build_01\n")
        if paddle_tables:
            from v3_paddle_tables import attach
            note, table_input = attach(folder, entry["pdf"], entry["paper_id"], paddle_tables, paddle_reviewed)
            prompt += note
            entry["paddle_table_input"] = {"format": table_input["format"], **table_input["summary"],
                                          "advisory_only": True, "model_calls": 0}
        if external_tables:
            from external_table_sources import attach as attach_external, PROMPT_NOTE, PACKAGE_NAME
            external_root = Path(external_tables)
            source_package = external_root if external_root.is_file() else external_root / entry["paper_id"] / PACKAGE_NAME
            imported = attach_external(folder, source_package, entry["paper_id"], data)
            entry["external_table_input"] = imported
            if imported["package_sha256"]:
                prompt += PROMPT_NOTE.format(package_sha256=imported["package_sha256"])
                prompt = prompt.replace("用于核对表头、脚注、符号、处理标签。", "用于未接入区域、图形和方法；已接受外部表格区域按下方正式来源接口直接复用。")
        (folder / "task_prompt.md").write_text(prompt, encoding="utf-8")
        entry["task_prompt_sha256"] = sha256(folder / "task_prompt.md")
        entry["semantic_input_hashes"] = {p.relative_to(folder / "semantic_input").as_posix(): sha256(p)
                                           for p in (folder / "semantic_input").rglob("*") if p.is_file()}
        entry["image_pages"] = pages["image_pages"]
    record.update(execution_route=ROUTE, prompt_sha256=sha256(PACKAGE / "prompts/v3_extraction_zh.md"),
                  scope_version=config["version"], release_version=RELEASE_VERSION + "+v3.1-dev")
    save(batch / "batch_preparation.json", record, False)
    return batch


def prepare_current_ocr(ocr_results, paper_manifest, output, papers=(), accept_user_ready=False):
    """Convert selected existing OCR, then use the unchanged external-table route."""
    from v3_import_current_ocr import import_results
    if output is None:
        raise ValueError("Current OCR preparation requires a new output directory")
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError(output)
    imported = output / "ocr_import"
    summary = import_results(ocr_results, paper_manifest, imported, accept_user_ready, papers)
    batch = prepare(imported / "pdfs", output / "batch", summary["selected_extraction_ids"],
                    external_tables=imported / "external_packages")
    record = load(batch / "batch_preparation.json")
    record["current_ocr_input"] = {"format": summary["format"], "totals": summary["totals"],
        "import_summary": str(imported / "import_summary.json"),
        "import_summary_sha256": sha256(imported / "import_summary.json"),
        "mapping_sha256": summary["mapping_sha256"]}
    save(batch / "batch_preparation.json", record, False)
    return batch


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------
def extraction_build(folder):
    try:
        return successful_build(folder, load(folder / "extraction_plan.json"), False), None
    except (ValueError, KeyError, FileNotFoundError, IndexError, TypeError) as error:
        return None, str(error)


def patch_build(folder, patch_name="v3_patch.json"):
    try:
        plan, _ = apply_review(load(folder / "extraction_plan.json"), load(folder / patch_name), folder)
        return successful_build(folder, plan, False), None
    except (ValueError, KeyError, FileNotFoundError, IndexError, TypeError) as error:
        return None, str(error)


def stage(batch, folder, build, entry, name, patch=None):
    root = batch / "stages" / name / entry["paper_id"]
    destination = root / entry["paper_id"]
    if destination.exists():
        return destination, load(root / "v3_triage" / "v3_triage_summary.json")
    install_stage(folder, build, destination, entry, patch, audit_dir=root / "audit")
    report = load(root / "audit" / "full_validation.json")
    result = triage(destination, report)
    write_outputs(result, root / "v3_triage")
    return destination, result["summary"]


def patch_prompt(folder, summary, plan, config):
    triggers = summary["triggers"]
    pages = sorted({str(e.get("page", "")) for t in triggers for e in t.get("examples", []) if isinstance(e, dict) and e.get("page")})
    target = folder / "v3_patch_input"
    target.mkdir(exist_ok=True)
    save(target / "triggers.json", {"input_plan_sha256": fingerprint(plan), "triggers": triggers,
                                     "pages": pages}, False)
    text = (PACKAGE / "prompts/v3_patch_zh.md").read_text(encoding="utf-8").format(
        pages=", ".join(pages) or "见 triggers.json", input_plan_sha256=fingerprint(plan))
    text += (f"\n编译命令（新build目录）：{PYTHON} {PACKAGE.as_posix()}/scripts/shared_materialize.py "
             "--paper . --plan extraction_plan.json --review v3_patch.json --output build_patch_01\n")
    external = folder / "semantic_input/external_tables/import_report.json"
    if external.is_file() and load(external).get("package_sha256"):
        from external_table_sources import PROMPT_NOTE
        text += PROMPT_NOTE.format(package_sha256=load(external)["package_sha256"]).replace(
            "在 extraction_plan.json 中增加", "保留原计划中的")
        text += "\n本轮只写 v3_patch.json 的触发项语义补丁；不要修改原计划或外部来源包，不重新提取已接受的表格。\n"
    path = folder / "v3_patch_prompt.md"
    path.write_text(text, encoding="utf-8")
    return path


def costs(folder):
    total = {"calls": 0, "total_throughput_tokens": 0, "noncached_input_plus_output_tokens": 0, "duration_seconds": 0.0}
    for usage in sorted((folder / "telemetry").glob("*/usage_summary.json")):
        u = load(usage)
        total["calls"] += 1
        for key in ("total_throughput_tokens", "noncached_input_plus_output_tokens", "duration_seconds"):
            total[key] += u.get(key) or 0
    return total


def execute(batch, config=None):
    config = config or v3_scope.load_config()
    budgets = config.get("budgets", {})
    batch = Path(batch).resolve()
    record = load(batch / "batch_preparation.json")
    if record.get("execution_route") != ROUTE:
        raise ValueError("Wrong execution route; prepare with v3_pipeline.py")
    status = 0
    for entry in record["papers"]:
        folder = batch / entry["folder"]
        verify(entry, folder)
        build, failure = extraction_build(folder)
        if build is None:
            attempt = next_attempt(folder, "extraction")
            prompt = folder / "task_prompt.md"
            if attempt > 1:
                prompt = continuation(folder, attempt, failure)
            usage = run(folder, prompt, folder / f"telemetry/extraction_{attempt:02d}",
                        reasoning=budgets.get("extraction_reasoning", "high"), tier="default",
                        stage="v3_scoped_extraction", attempt_reason="fresh_source_only" if attempt == 1 else "resume_unfinished_plan",
                        timeout_seconds=60 * budgets.get("extraction_timeout_minutes", 40))
            verify(entry, folder)
            build, failure = extraction_build(folder)
            if build is None:
                status = pending_state(batch, entry, "extraction", attempt,
                                       failure if usage.get("usage_complete") else "CLI incomplete or timed out: " + str(failure))
                continue
        initial, summary = stage(batch, folder, build, entry, "initial")
        final, final_summary, patched = initial, summary, False
        fixable = summary["triggers"]
        if fixable and config.get("triggers", {}).get("max_patch_rounds", 1) >= 1:
            patch_out, patch_failure = patch_build(folder) if (folder / "v3_patch.json").exists() else (None, "no patch yet")
            if patch_out is None and not list((folder / "telemetry").glob("patch_*/invocation.json")):
                prompt = patch_prompt(folder, summary, load(folder / "extraction_plan.json"), config)
                run(folder, prompt, folder / "telemetry/patch_01", reasoning=budgets.get("patch_reasoning", "medium"),
                    tier="default", stage="v3_targeted_patch", attempt_reason="fixable_triggers_only",
                    timeout_seconds=60 * budgets.get("patch_timeout_minutes", 20))
                verify(entry, folder)
                patch_out, patch_failure = patch_build(folder) if (folder / "v3_patch.json").exists() else (None, "patch call wrote no v3_patch.json")
            if patch_out is not None:
                final, final_summary = stage(batch, folder, patch_out, entry, "final", folder / "v3_patch.json")
                patched = True
            else:
                final_summary = dict(summary, patch_failure=patch_failure)
        result = {"paper_id": entry["paper_id"], "route": ROUTE, "scope_version": config["version"],
                  "initial_stage": str(initial), "final_stage": str(final), "patched": patched,
                  "paper_status": final_summary.get("paper_status"),
                  "grades": final_summary.get("observations", {}).get("grades_in_scope_and_auxiliary"),
                  "pairs": final_summary.get("pairs", {}).get("total"),
                  "pending_human_review_groups": final_summary.get("pending_human_review_groups"),
                  "costs": costs(folder), "completed_at_utc": datetime.now(timezone.utc).isoformat(),
                  "human_verification": "none (automated mode)", "analysis_ready": False}
        save(batch / f"{entry['paper_id']}_v3_result.json", result, False)
        print(json.dumps({k: result[k] for k in ("paper_id", "paper_status", "patched", "grades", "pairs", "costs")},
                         ensure_ascii=False), flush=True)
    return status


def continuation(folder, attempt, failure):
    base = (folder / "task_prompt.md").read_text(encoding="utf-8")
    previous = sorted((folder / "telemetry").glob("extraction_*/last_message.txt"))
    prior = previous[-1].read_text(encoding="utf-8")[-2000:] if previous else ""
    text = base + ("\n\n续跑：前序成本已计入，原始输入未变。若 extraction_plan.json 已存在，在其基础上补齐，不要重读全部页面；"
                   "先运行编译命令查看具体错误再修复。上次状态：" + str(failure)[:1500] + "\n上次结束说明：\n" + prior)
    path = folder / f"continuation_extraction_{attempt:02d}.md"
    path.write_text(text, encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pdf-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--paper-ids", nargs="+", default=[])
    parser.add_argument("--prepared-dir", type=Path)
    parser.add_argument("--paddle-tables", type=Path, help="existing table-only PaddleOCR snapshot; never runs OCR")
    parser.add_argument("--paddle-reviewed", type=Path, help="optional reviewed_outputs overlay with provenance manifest")
    parser.add_argument("--external-tables", type=Path, help="user-accepted external compiler packages, root/<paper_id>/external_tables.json")
    parser.add_argument("--ocr-results", type=Path, help="current OCR catalog directory; convert only manifest-selected papers")
    parser.add_argument("--paper-manifest", type=Path, help="explicit original-ID / A#### / PDF-SHA256 mapping for --ocr-results")
    parser.add_argument("--accept-user-ready", action="store_true", help="record existing user authorization to reuse table transcription/layout")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.prepared_dir and (args.paddle_tables or args.paddle_reviewed or args.external_tables):
        parser.error("Frozen prepared inputs cannot be changed; prepare a new output directory")
    if args.ocr_results:
        if args.prepared_dir or args.pdf_dir or args.paddle_tables or args.paddle_reviewed or args.external_tables:
            parser.error("Current OCR catalog route cannot be mixed with other input routes")
        if not args.paper_manifest or not args.output_dir or not args.accept_user_ready:
            parser.error("--ocr-results requires --paper-manifest, --output-dir and --accept-user-ready")
        batch = prepare_current_ocr(args.ocr_results, args.paper_manifest, args.output_dir,
                                    args.paper_ids, args.accept_user_ready)
        totals = load(batch / "batch_preparation.json")["current_ocr_input"]["totals"]
        print(json.dumps({"current_ocr_input": totals}, ensure_ascii=False))
    else:
        if args.paper_manifest or args.accept_user_ready:
            parser.error("--paper-manifest and --accept-user-ready require --ocr-results")
        batch = args.prepared_dir or prepare(args.pdf_dir, args.output_dir, args.paper_ids,
                                            paddle_tables=args.paddle_tables, paddle_reviewed=args.paddle_reviewed,
                                            external_tables=args.external_tables)
    if args.execute:
        raise SystemExit(execute(batch))
    print(batch)


if __name__ == "__main__":
    main()
