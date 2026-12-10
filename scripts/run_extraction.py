"""Prepare a new batch, optionally execute Codex, then independently validate it."""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from path_safety import check_output_location, new_directory
from prepare_pdf import prepare_pdf, sha256

PACKAGE = Path(__file__).resolve().parents[1]
TABLES = ("papers", "experiments", "treatment_arms", "comparisons", "arm_observations")


def write_json_new(path, data):
    with Path(path).open("x", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def discover_pdfs(folder, selected=()):
    folder = Path(folder).expanduser().resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("pdf-dir必须是目录")
    found, ignored = {}, []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        # Supports both A0011-title.pdf and the project's 1A0011-title.pdf.
        matches = re.findall(r"(?<![A-Za-z])A\d{4}(?!\d)", path.stem)
        if len(matches) != 1:
            ignored.append(path.name)
            continue
        paper = matches[0]
        if selected and paper not in selected:
            continue
        if paper in found:
            raise ValueError(f"同一paper_id有多个PDF，须先明确来源版本：{paper}")
        found[paper] = path
    missing = set(selected) - set(found)
    if missing:
        raise ValueError(f"指定文章未找到：{sorted(missing)}")
    if not found:
        raise ValueError("未找到唯一A####标识的PDF")
    return found, ignored


def prepare_batch(pdf_dir, output_dir, selected=(), dpi=180, include_observational=False):
    found, ignored = discover_pdfs(pdf_dir, selected)
    from evidence_contract import PAPER_REVIEW_TEMPLATE
    for name in TABLES:
        if not (PACKAGE / "codebook" / f"{name}.csv").is_file():
            raise ValueError(f"缺少核心模板：{name}")
    prompt_path = PACKAGE / "prompts" / "extraction_prompt_zh.md"
    base_prompt = prompt_path.read_text(encoding="utf-8-sig")
    batch = new_directory(output_dir, inputs=[pdf_dir, PACKAGE])
    prepared = []
    for paper, pdf in sorted(found.items()):
        folder = batch / paper
        folder.mkdir()
        manifest = prepare_pdf(pdf, folder / "source", dpi)
        for table in TABLES:
            # Copy only the authoritative header, never example data rows.
            with (PACKAGE / "codebook" / f"{table}.csv").open(encoding="utf-8-sig", newline="") as handle:
                header = next(csv.reader(handle))
            with (folder / f"{table}.csv").open("x", encoding="utf-8", newline="") as handle:
                csv.writer(handle, lineterminator="\n").writerow(header)
        for template in sorted((PACKAGE / "templates").glob("*.csv")):
            shutil.copyfile(template, folder / template.name)
        review = json.loads(json.dumps(PAPER_REVIEW_TEMPLATE))
        review.update(paper_id=paper, pdf_page_count=manifest["page_count"],
                      include_observational=include_observational)
        write_json_new(folder / "paper_review.json", review)
        prompt = base_prompt + "\n\n## 本次任务的实际路径\n\n" + json.dumps({
            "paper_id": paper, "pdf_read_only": str(pdf), "output_dir": str(folder),
            "schema_dir_read_only": str(PACKAGE / "codebook"),
            "render_manifest": str(folder / "source" / "render_manifest.json"),
            "templates_read_only": str(PACKAGE / "templates"),
            "scope": ("完整登记原codebook结局；纳入农户观察提取，但研究设计分层保留，不能自动作因果或独立随机试验比较"
                      if include_observational else
                      "完整登记原codebook结局；survey仅登记范围与排除理由，本轮不纳入分析"),
            "mandatory": "打开渲染页图逐页检查，填写证据台账；不得以渲染完成充当视觉核验。不得修改source/、规则包或源PDF。不计算效应量。"
        }, ensure_ascii=False, indent=2) + "\n"
        (folder / "task_prompt.md").write_text(prompt, encoding="utf-8")
        prepared.append({"paper_id": paper, "folder": paper, "pdf": str(pdf),
                         "pdf_sha256": manifest["pdf_sha256"],
                         "render_manifest_sha256": sha256(folder / "source" / "render_manifest.json"),
                         "task_prompt_sha256": sha256(folder / "task_prompt.md"),
                         "include_observational": include_observational,
                         "status": "prepared_not_extracted"})
    record = {"schema_version": "2.1", "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "package": str(PACKAGE), "prompt_sha256": sha256(prompt_path),
              "status": "prepared_not_extracted", "papers": prepared, "ignored_files": ignored,
              "include_observational": include_observational,
              "analysis_ready": False}
    write_json_new(batch / "batch_preparation.json", record)
    return batch, record


def verify_prepared(record, folder):
    pdf = Path(record["pdf"])
    if not pdf.is_file() or sha256(pdf) != record["pdf_sha256"]:
        raise ValueError(f"源PDF与准备快照不一致：{record['paper_id']}")
    manifest_path = folder / "source" / "render_manifest.json"
    if sha256(manifest_path) != record["render_manifest_sha256"]:
        raise ValueError("渲染manifest已改变，不能用变化后的声明验证来源")
    if sha256(folder / "task_prompt.md") != record["task_prompt_sha256"]:
        raise ValueError("实际任务提示词与准备快照不一致，请另建批次")
    review = json.loads((folder / "paper_review.json").read_text(encoding="utf-8-sig"))
    if review.get("include_observational") is not record["include_observational"]:
        raise ValueError("逐篇提取范围与准备时授权范围不一致")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if manifest["pdf_sha256"] != record["pdf_sha256"] or not manifest.get("rendering_complete"):
        raise ValueError("渲染manifest与来源不一致或未完成")
    if [page.get("page") for page in manifest["pages"]] != list(range(1, manifest["page_count"] + 1)):
        raise ValueError("渲染清单页数或页码不完整")
    for entry in manifest["pages"]:
        for key in ("image", "text"):
            artifact = (folder / "source" / entry[key]).resolve()
            if (folder / "source").resolve() not in artifact.parents:
                raise ValueError("渲染记录路径越出source目录")
            if not artifact.is_file() or sha256(artifact) != entry[f"{key}_sha256"]:
                raise ValueError(f"渲染文件缺失或变化：{artifact.name}")


def execute_batch(batch, codex="codex", model=None, timeout=1800):
    from validate_extraction import validate_paper
    batch = check_output_location(batch)
    manifest_path = batch / "batch_preparation.json"
    preparation = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if preparation.get("schema_version") != "2.1" or not preparation.get("papers"):
        raise ValueError("不是有效的v2.1准备目录")
    executable = shutil.which(codex)
    if not executable:
        raise ValueError("未找到已安装的Codex CLI；本脚本不会自动下载安装或改变登录状态")
    records = preparation["papers"]
    if len({entry.get("paper_id") for entry in records}) != len(records):
        raise ValueError("批次包含重复文章记录")
    if (batch / "batch_execution.json").exists():
        raise FileExistsError("该批次已有执行结果，请使用新运行目录")
    for entry in records:
        if not re.fullmatch(r"A\d{4}", entry.get("paper_id", "")) or entry.get("folder") != entry["paper_id"]:
            raise ValueError("非法文章目录标识")
        folder = batch / entry["folder"]
        if folder.resolve().parent != batch.resolve():
            raise ValueError("文章目录不能指向批次外的路径")
        if entry.get("include_observational") is not preparation.get("include_observational"):
            raise ValueError("逐篇范围与批次范围不一致")
        verify_prepared(entry, folder)
        for reserved in ("last_message.txt", "codex_stdout.log", "validation_after_run.json", "execution_result.json"):
            if (folder / reserved).exists() or (folder / reserved).is_symlink():
                raise FileExistsError(f"拒绝覆盖已有运行产物：{folder / reserved}")
        for data_file in folder.glob("*.csv"):
            if data_file.resolve().parent != folder.resolve():
                raise ValueError(f"数据文件指向文章目录之外：{data_file}")
            with data_file.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle)
                next(reader, None)
                if any(any(cell.strip() for cell in row) for row in reader):
                    raise ValueError(f"准备目录已有数据，禁止模型覆盖；请使用新批次：{data_file}")
    # An exclusive marker prevents reruns from overwriting evidence or partial results.
    write_json_new(batch / "execution_started.json", {"started_at_utc": datetime.now(timezone.utc).isoformat(),
                                                     "model": model or "configured_default"})
    outcomes = []
    for entry in records:
        paper_dir = batch / entry["folder"]
        started = time.monotonic()
        status, process_code, error = "execution_failed", None, ""
        command = [executable, "-a", "never", "exec", "-C", str(paper_dir), "-s", "workspace-write",
                   "--skip-git-repo-check", "--ephemeral", "--color", "never",
                   "-o", str(paper_dir / "last_message.txt")]
        if model:
            command.extend(["-m", model])
        command.append("-")
        try:
            with (paper_dir / "codex_stdout.log").open("xb") as log:
                result = subprocess.run(command, input=(paper_dir / "task_prompt.md").read_bytes(),
                                        stdout=log, stderr=subprocess.STDOUT, cwd=paper_dir,
                                        timeout=timeout, check=False)
            process_code = result.returncode
            verify_prepared(entry, paper_dir)
            validation = validate_paper(paper_dir)
            write_json_new(paper_dir / "validation_after_run.json", validation)
            if process_code != 0:
                status = "execution_failed"
            elif validation.get("errors"):
                status = "validation_failed"
            elif validation.get("blockers") or not validation.get("extraction_complete"):
                status = "needs_review"
            else:
                status = "extraction_complete_not_analysis_ready"
        except subprocess.TimeoutExpired:
            status, error = "execution_timeout", f"超过{timeout}秒；保留未完成输出"
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            error = str(exc)
        outcomes.append({"paper_id": entry["paper_id"], "status": status,
                         "process_exit_code": process_code, "error": error,
                         "duration_seconds": round(time.monotonic() - started, 2)})
        write_json_new(paper_dir / "execution_result.json", outcomes[-1])
        print(f"{entry['paper_id']}: {status}", flush=True)
    complete = all(row["status"] == "extraction_complete_not_analysis_ready" for row in outcomes)
    report = {"papers": outcomes, "extraction_complete": complete,
              "source_accuracy_verified": False, "analysis_ready": False}
    write_json_new(batch / "batch_execution.json", report)
    return 0 if complete else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--pdf-dir", type=Path)
    source.add_argument("--prepared-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--paper-ids", nargs="+", default=[])
    parser.add_argument("--dpi", type=int, default=180)
    parser.add_argument("--include-observational", action="store_true", help="显式启用农户观察结果提取，仍按设计分层")
    parser.add_argument("--execute", action="store_true", help="明确调用本地Codex执行提取，否则仅准备")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=None, help="不填时沿用已配置模型")
    parser.add_argument("--timeout", type=int, default=1800)
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error("timeout必须为正整数")
    if any(not re.fullmatch(r"A\d{4}", value) for value in args.paper_ids):
        parser.error("paper-ids必须为A####")
    try:
        if args.prepared_dir:
            if not args.execute or args.output_dir or args.paper_ids or args.include_observational:
                parser.error("prepared-dir只与--execute使用，不另指定output-dir、paper-ids或范围设置")
            batch = args.prepared_dir
        else:
            if not args.output_dir:
                parser.error("pdf-dir需要output-dir（必须为新目录）")
            batch, record = prepare_batch(args.pdf_dir, args.output_dir, args.paper_ids, args.dpi, args.include_observational)
            print(f"已准备{len(record['papers'])}篇：{batch}；未视为提取完成。")
        if args.execute:
            return execute_batch(batch, args.codex, args.model, args.timeout)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        parser.exit(1, f"停止：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
