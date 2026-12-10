"""Prepare a new batch, optionally execute Codex, then independently validate it."""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

from path_safety import check_output_location, new_directory
from prepare_pdf import prepare_pdf, sha256
from evidence_contract import (RELEASE_VERSION, SCHEMA_VERSION, REVIEW_CONTRACT_VERSION,
                               VISUAL_CONTRACT_VERSION, INTEGRITY_CONTRACT_VERSION,
                               CHANGE_LOG_MANIFEST_TEMPLATE, SIDECAR_HEADERS)

PACKAGE = Path(__file__).resolve().parents[1]
TABLES = ("papers", "experiments", "treatment_arms", "comparisons", "arm_observations")
VERSION = RELEASE_VERSION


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


def reject_link_path(path):
    """Reject links/junctions before resolving a path used by a frozen bundle."""
    path = Path(path).expanduser().absolute()
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError(f"图形证据不能使用符号链接：{part}")
        if part.exists() and getattr(part.stat(follow_symlinks=False), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
            raise ValueError(f"图形证据不能使用junction/reparse路径：{part}")
    return path


def bundle_relative_path(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("图形证据文件须使用非空POSIX相对路径")
    path = PurePosixPath(value)
    if path.is_absolute() or PureWindowsPath(value).is_absolute() or any(p in ("", ".", "..") for p in value.split("/")):
        raise ValueError(f"图形证据路径越界或不规范：{value}")
    if value in ("bundle_manifest.json", "freeze_manifest.json"):
        raise ValueError("证据files不能占用bundle清单文件名")
    return Path(*path.parts)


def read_figure_bundle(directory, *, allow_frozen=False):
    root = reject_link_path(directory).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("figure-bundle必须是目录")
    if (root / "freeze_manifest.json").exists() and not allow_frozen:
        raise ValueError("冻结副本必须经原准备清单核验，不能当作新生成图形包导入")
    manifest_path = reject_link_path(root / "bundle_manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict):
        raise ValueError("图形证据bundle清单必须是JSON对象")
    if manifest.get("bundle_format") == "collection_v1":
        from figure_delivery import read_collection
        return read_collection(root, manifest, read_figure_bundle)
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("图形证据bundle版本必须为2.2")
    if manifest.get("bundle_format", "bar_sd_v1") not in {"bar_sd_v1", "xy_v1"}:
        raise ValueError("不支持的图形读点bundle格式")
    if not re.fullmatch(r"A\d{4}", manifest.get("paper_id", "")):
        raise ValueError("图形证据bundle缺少合法paper_id")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", manifest.get("source_pdf_sha256", "")):
        raise ValueError("图形证据bundle缺少PDF SHA256")
    if not isinstance(manifest.get("generation_id"), str) or not manifest["generation_id"].strip():
        raise ValueError("图形证据bundle缺少generation_id")
    provenance = manifest.get("provenance_status")
    if provenance not in {"created_for_current_reextraction", "reused_verified_source_digitization"}:
        raise ValueError("figure-bundle须声明新数字化或已核对源图读点的复用，不能导入历史提取答案")
    if provenance == "reused_verified_source_digitization":
        if (not isinstance(manifest.get("source_generation_id"), str)
                or not manifest["source_generation_id"].strip()
                or not re.fullmatch(r"[a-fA-F0-9]{64}", manifest.get("source_bundle_manifest_sha256", ""))
                or manifest.get("requires_source_rereview") is not True):
            raise ValueError("复用图形读点须登记原generation、原bundle清单SHA256，并要求本轮重新对照源图")
    if not isinstance(manifest.get("figures"), list) or not manifest["figures"]:
        raise ValueError("图形证据bundle缺少figures来源登记")
    if not isinstance(manifest.get("files"), list) or not manifest["files"]:
        raise ValueError("图形证据bundle缺少files清单")
    seen = set()
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str):
            raise ValueError("图形证据files每项须包含path和sha256")
        relative = bundle_relative_path(entry.get("path"))
        canonical = relative.as_posix().casefold()
        if canonical in seen:
            raise ValueError(f"图形证据路径重复：{relative}")
        seen.add(canonical)
        source = reject_link_path(root / relative)
        if not source.is_file() or root not in source.resolve().parents:
            raise ValueError(f"图形证据文件缺失或越界：{relative}")
        if sha256(source) != entry.get("sha256", "").lower():
            raise ValueError(f"图形证据文件与SHA256不符：{relative}")
    actual = set()
    for path in root.rglob("*"):
        reject_link_path(path)
        if path.is_file():
            actual.add(path.relative_to(root).as_posix().casefold())
    expected = seen | {"bundle_manifest.json"}
    if allow_frozen:
        expected.add("freeze_manifest.json")
    if actual != expected:
        raise ValueError("图形证据实际文件集合与清单不一致；额外证据不能静默丢弃")
    if manifest.get("bundle_format") == "xy_v1":
        from digitize_xy_points import validate_bundle
        issues = validate_bundle(root)
        if issues:
            raise ValueError("通用坐标bundle未通过复算：" + "; ".join(issues))
    return root, manifest, sha256(manifest_path)


def freeze_figure_bundle(bundle, paper_folder):
    root, manifest, manifest_hash = bundle
    if read_figure_bundle(root)[2] != manifest_hash:
        raise ValueError("冻结前图形证据清单变化")
    target = paper_folder / "figure_bundle"
    target.mkdir()
    shutil.copyfile(root / "bundle_manifest.json", target / "bundle_manifest.json")
    for entry in manifest["files"]:
        relative = bundle_relative_path(entry["path"])
        source = reject_link_path(root / relative)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as reader, destination.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        if sha256(destination) != entry["sha256"].lower() or sha256(source) != entry["sha256"].lower():
            raise ValueError(f"复制期间图形证据变化：{relative}")
    if sha256(target / "bundle_manifest.json") != manifest_hash:
        raise ValueError("复制期间图形证据清单变化")
    if read_figure_bundle(root)[2] != manifest_hash or read_figure_bundle(target)[2] != manifest_hash:
        raise ValueError("复制期间图形证据或文件集合变化")
    freeze = {"schema_version": SCHEMA_VERSION, "release_version": VERSION, "paper_id": manifest["paper_id"],
              "generation_id": manifest["generation_id"], "source_bundle_read_only": str(root),
              "source_pdf_sha256": manifest["source_pdf_sha256"].lower(),
              "bundle_manifest_sha256": manifest_hash, "files": manifest["files"],
              "provenance_status": manifest["provenance_status"],
              "source_generation_id": manifest.get("source_generation_id"),
              "source_bundle_manifest_sha256": manifest.get("source_bundle_manifest_sha256"),
              "note": "图形来源证据的冻结输入；复用的原始读点不属于本轮独立盲读。来源声明不等于数值正确，仍须对图、处理、精度和统计定义核对。"}
    write_json_new(target / "freeze_manifest.json", freeze)
    return {"path": "figure_bundle", "generation_id": manifest["generation_id"],
            "bundle_format": manifest.get("bundle_format", "bar_sd_v1"),
            "provenance_status": manifest["provenance_status"],
            "freeze_manifest_sha256": sha256(target / "freeze_manifest.json")}


def verify_frozen_bundle(record, folder, allow_generated=False):
    bundle = record.get("figure_bundle")
    if not bundle:
        if (folder / "figure_bundle").exists():
            if not allow_generated:
                raise ValueError("执行前存在未在准备快照登记的figure_bundle")
            from figure_delivery import ensure_collection
            _, created, _ = ensure_collection(folder / "figure_bundle", record["paper_id"], record["pdf_sha256"], read_figure_bundle)
            if created["paper_id"] != record["paper_id"] or created["source_pdf_sha256"].lower() != record["pdf_sha256"]:
                raise ValueError("本次新生成的图形证据与指定PDF不一致")
        return
    if bundle.get("path") != "figure_bundle":
        raise ValueError("非法figure_bundle目录")
    root = reject_link_path(folder / "figure_bundle").resolve(strict=True)
    freeze_path = reject_link_path(root / "freeze_manifest.json")
    if sha256(freeze_path) != bundle["freeze_manifest_sha256"]:
        raise ValueError("冻结图形证据清单已改变")
    frozen = json.loads(freeze_path.read_text(encoding="utf-8-sig"))
    _, current, manifest_hash = read_figure_bundle(root, allow_frozen=True)
    if manifest_hash != frozen["bundle_manifest_sha256"]:
        raise ValueError("图形证据bundle清单已改变")
    if current["paper_id"] != record["paper_id"] or current["source_pdf_sha256"].lower() != record["pdf_sha256"]:
        raise ValueError("冻结图形证据与本篇PDF不一致")
    expected = {entry["path"] for entry in frozen["files"]} | {"bundle_manifest.json", "freeze_manifest.json"}
    actual = set()
    for path in root.rglob("*"):
        reject_link_path(path)
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
    if actual != expected:
        raise ValueError("冻结图形证据目录新增或遗失文件")


def prepare_batch(pdf_dir, output_dir, selected=(), dpi=180, include_observational=False, figure_bundles=(), outcome_scope=()):
    found, ignored = discover_pdfs(pdf_dir, selected)
    from scope_contract import canonicalize_families
    outcome_scope = canonicalize_families(outcome_scope)
    from evidence_contract import PAPER_REVIEW_TEMPLATE
    for name in TABLES:
        if not (PACKAGE / "codebook" / f"{name}.csv").is_file():
            raise ValueError(f"缺少核心模板：{name}")
    prompt_path = PACKAGE / "prompts" / "extraction_prompt_zh.md"
    base_prompt = prompt_path.read_text(encoding="utf-8-sig")
    bundles = {}
    for directory in figure_bundles:
        bundle = read_figure_bundle(directory)
        paper = bundle[1]["paper_id"]
        if paper in bundles or paper not in found:
            raise ValueError(f"图形证据文章重复或不在本批次：{paper}")
        if sha256(found[paper]) != bundle[1]["source_pdf_sha256"].lower():
            raise ValueError(f"图形证据与选定PDF不同：{paper}")
        bundles[paper] = bundle
    batch = new_directory(output_dir, inputs=[pdf_dir, PACKAGE, *(b[0] for b in bundles.values())])
    prepared = []
    for paper, pdf in sorted(found.items()):
        folder = batch / paper
        folder.mkdir()
        manifest = prepare_pdf(pdf, folder / "source", dpi)
        frozen_bundle = freeze_figure_bundle(bundles[paper], folder) if paper in bundles else None
        for table in TABLES:
            # Copy only the authoritative header, never example data rows.
            with (PACKAGE / "codebook" / f"{table}.csv").open(encoding="utf-8-sig", newline="") as handle:
                header = next(csv.reader(handle))
            with (folder / f"{table}.csv").open("x", encoding="utf-8", newline="") as handle:
                csv.writer(handle, lineterminator="\n").writerow(header)
        for template in sorted((PACKAGE / "templates").glob("*.csv")):
            if template.name == "visual_page_review.csv":
                continue
            shutil.copyfile(template, folder / template.name)
        # One pending declaration per actual physical page. Empty panel_ids
        # are not a claim that the page has no figures or has been viewed.
        with (folder / "visual_page_review.csv").open("x", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=SIDECAR_HEADERS["visual_page_review"], lineterminator="\n")
            writer.writeheader()
            for page in manifest["pages"]:
                writer.writerow({"paper_id": paper, "source_pdf_page": page["page"],
                                 "evidence_image": "source/" + page["image"], "panel_ids": "[]",
                                 "review_status": "pending", "reviewer": "", "notes": "尚未查看页图；逐页检查后登记所有面板或无图理由。"})
        review = json.loads(json.dumps(PAPER_REVIEW_TEMPLATE))
        review.update(paper_id=paper, pdf_page_count=manifest["page_count"],
                      include_observational=include_observational, scope_contract_version="1")
        write_json_new(folder / "paper_review.json", review)
        scope_manifest = {"format": "ca_outcome_scope_1", "mode": "listed" if outcome_scope else "full",
                          "outcome_families": outcome_scope, "result_basis": "current_observed",
                          "include_observational": include_observational,
                          "source_accuracy_verified": False, "analysis_ready": False}
        write_json_new(folder / "scope_manifest.json", scope_manifest)
        write_json_new(folder / "source_scope_decisions.json", {"format": "ca_source_scope_decisions_1", "decisions": []})
        change_manifest = dict(CHANGE_LOG_MANIFEST_TEMPLATE)
        write_json_new(folder / "change_log_manifest.json", change_manifest)
        task_paths = {
            "paper_id": paper, "release_version": VERSION, "schema_version": SCHEMA_VERSION,
            "review_contract_version": REVIEW_CONTRACT_VERSION,
            "visual_contract_version": VISUAL_CONTRACT_VERSION,
            "integrity_contract_version": INTEGRITY_CONTRACT_VERSION,
            "scope_contract_version": "1", "scope_manifest_read_only": str(folder / "scope_manifest.json"),
            "outcome_scope": scope_manifest,
            "source_scope_decisions_instruction": "属于目标结局家族但因基线、二手历史、模拟、模型参数、区域背景、观察性研究排除、环境背景、支持性投入或比较统计量而排除的来源，必须填写source_scope_decisions.json。每项包含source_id、outcome_families（canonical家族数组）、exclusion_basis（baseline/historical_secondary/simulated/model_parameter/regional_background/observational_excluded/environmental_context/supporting_input/comparison_statistic）、source_pdf_page（与inventory一致）、source_locator（精确位置）、source_quote（原文判断依据）、evidence_image（与inventory一致）、review_status=reviewed、实际reviewer与notes。不要为了消除阻断添加没有原文依据的排除。是否非目标以冻结摘要和原文定义为准；摘要目标含input costs或cost components时，应保留相应分项成本，不以Cost_components名称自动排除。确属范围外的独立结局才在inventory中注明依据。",
            "pdf_read_only": str(pdf), "output_dir": str(folder),
            "schema_dir_read_only": str(PACKAGE / "codebook"),
            "render_manifest": str(folder / "source" / "render_manifest.json"),
            "templates_read_only": str(PACKAGE / "templates"),
            "scripts_read_only": str(PACKAGE / "scripts"),
            "digitization_tool_read_only": str(PACKAGE / "scripts" / "digitize_from_points.py"),
            "digitization_xy_tool_read_only": str(PACKAGE / "scripts" / "digitize_xy_points.py"),
            "visual_queue_tool_read_only": str(PACKAGE / "scripts" / "plan_figure_extraction.py"),
            "visual_contract_instruction": "先逐页查看原图登记visual_page_review与visual_panels，再按真实位置建立visual_value_positions。缺项、空占位、图内印刷数值、正文同口径值、冲突分别处理；范围或定义不同不能替代。均值与误差独立路由。横向剖面/非SD误差用digitize_xy_points.py；该工具输出只是候选，仍须来源、身份、单位及scope核对。不得按现有AO反向生成覆盖清单或把曲线数当观测数。",
            "figure_bundle_read_only": str(folder / "figure_bundle") if frozen_bundle else None,
            "new_figure_bundle_output_dir": None if frozen_bundle else str(folder / "figure_bundle"),
            "figure_bundle_instruction": ("读取冻结bundle_manifest及工具输出，对照源图、校准、每个面板图例和第二读点。按bundle_format选择旧bar/SD或xy_v1入口；按provenance_status区分新数字化与既有源图读点复用。逐一核对panel/series/context/definition/unit；保留已有印刷均值，误差单独关联，不能另造重复观测。保留精度警示与不可辨误差；不得修改figure_bundle/。来源声明或工具status不是原文核验。"
                                          if frozen_bundle else "无预制数字化输入；图内清晰印刷数字先抄录核对；真正需读坐标的点才建立校准/逐面板图例/双读文件，选择旧bar-SD或通用XY工具。不能用未报SD阻挡可读均值，也不能伪标SD运行旧工具。"),
            "scope": (("仅提取这些结局家族：" + ", ".join(outcome_scope) + "。逐页查看完整原文；范围外结果在清单登记来源与排除理由，不要求数值化，不得以范围外缺数阻断范围内结果。") if outcome_scope else "完整登记原codebook结局；") + ("纳入农户观察提取，但研究设计分层保留，不能自动作因果或独立随机试验比较"
                      if include_observational else
                      "survey仅登记范围与排除理由，本轮不纳入分析"),
            "independent_review_instruction": "同一执行者重复读图不能充当独立二读。需复读时保留needs_independent_review，使用prepare_independent_review.py生成不带一读数值的独立任务，由实际另一个读者/执行上下文完成。不得虚构reader/actor/execution身份，不得为通过检查改名或补值。多个合法子bundle可保存在figure_bundle下；runner将生成collection_v1交付清单，但不会合并为双读结果或宣布独立审核完成。",
            "mandatory": "打开渲染页图逐页检查，填写证据台账；不得以渲染完成充当视觉核验。不得修改source/、预置figure_bundle/、task_paths.json、task_prompt.md、规则包或源PDF。保留paper_review中的release_version、review_contract_version、visual_contract_version和integrity_contract_version。初次提取保留initial_extraction模式与空更正日志；既有版本修订必须另用prepare_revision.py建立可验证基线。无预置bundle时，可用工具在指定new_figure_bundle_output_dir新建本轮数字化证据。不计算效应量。不得写runner保留的validation_after_run.json/execution_result.json；自检报告使用根目录新文件validation_selfcheck01.json。"
        }
        write_json_new(folder / "task_paths.json", task_paths)
        prompt = base_prompt + "\n\n## 本次任务的实际路径\n\n" + json.dumps(task_paths, ensure_ascii=False, indent=2) + "\n"
        (folder / "task_prompt.md").write_text(prompt, encoding="utf-8")
        prepared.append({"paper_id": paper, "folder": paper, "pdf": str(pdf),
                         "pdf_sha256": manifest["pdf_sha256"],
                         "render_manifest_sha256": sha256(folder / "source" / "render_manifest.json"),
                         "task_prompt_sha256": sha256(folder / "task_prompt.md"),
                         "task_paths_sha256": sha256(folder / "task_paths.json"),
                         "scope_contract_version": "1", "scope_manifest_sha256": sha256(folder / "scope_manifest.json"),
                         "visual_page_seed_sha256": sha256(folder / "visual_page_review.csv"),
                         "review_contract_version": REVIEW_CONTRACT_VERSION,
                         "visual_contract_version": VISUAL_CONTRACT_VERSION,
                         "include_observational": include_observational,
                         "figure_bundle": frozen_bundle,
                         "status": "prepared_not_extracted"})
    record = {"schema_version": SCHEMA_VERSION, "release_version": VERSION,
              "review_contract_version": REVIEW_CONTRACT_VERSION, "visual_contract_version": VISUAL_CONTRACT_VERSION,
              "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "package": str(PACKAGE), "prompt_sha256": sha256(prompt_path),
              "status": "prepared_not_extracted", "papers": prepared, "ignored_files": ignored,
              "include_observational": include_observational,
              "scope_contract_version": "1", "outcome_scope": scope_manifest,
              "analysis_ready": False}
    write_json_new(batch / "batch_preparation.json", record)
    return batch, record


def verify_prepared(record, folder, allow_generated=False):
    pdf = Path(record["pdf"])
    if not pdf.is_file() or sha256(pdf) != record["pdf_sha256"]:
        raise ValueError(f"源PDF与准备快照不一致：{record['paper_id']}")
    manifest_path = folder / "source" / "render_manifest.json"
    if sha256(manifest_path) != record["render_manifest_sha256"]:
        raise ValueError("渲染manifest已改变，不能用变化后的声明验证来源")
    if sha256(folder / "task_prompt.md") != record["task_prompt_sha256"]:
        raise ValueError("实际任务提示词与准备快照不一致，请另建批次")
    if sha256(folder / "task_paths.json") != record["task_paths_sha256"]:
        raise ValueError("实际任务路径与版本契约快照不一致，请另建批次")
    if record.get("scope_contract_version") != "1":
        raise ValueError("准备记录缺少本版提取范围契约，不能删除或降级")
    if sha256(folder / "scope_manifest.json") != record.get("scope_manifest_sha256"):
        raise ValueError("提取范围清单与准备快照不一致")
    review = json.loads((folder / "paper_review.json").read_text(encoding="utf-8-sig"))
    if (review.get("release_version") != RELEASE_VERSION
            or review.get("review_contract_version") != REVIEW_CONTRACT_VERSION
            or record.get("review_contract_version") != REVIEW_CONTRACT_VERSION):
        raise ValueError("逐篇提取版本契约与准备快照不一致，不能降级绕过本版检查")
    if review.get("visual_contract_version") != VISUAL_CONTRACT_VERSION or record.get("visual_contract_version") != VISUAL_CONTRACT_VERSION:
        raise ValueError("图像逐项覆盖契约与准备快照不一致，不能删除或降级")
    if not allow_generated and sha256(folder / "visual_page_review.csv") != record.get("visual_page_seed_sha256"):
        raise ValueError("逐页待审清单已改变，不能覆盖已开始的视觉复核；请另建批次")
    if review.get("include_observational") is not record["include_observational"]:
        raise ValueError("逐篇提取范围与准备时授权范围不一致")
    if record.get("scope_contract_version") == "1" and review.get("scope_contract_version") != "1":
        raise ValueError("提取范围契约被移除或降级")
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
    # Only after all frozen inputs pass may runner publish a new delivery index.
    from abstract_scope import verify_prepared_abstract
    verify_prepared_abstract(record, folder)
    verify_frozen_bundle(record, folder, allow_generated)


def execute_batch(batch, codex="codex", model=None, timeout=1800):
    from validate_extraction import validate_paper
    batch = check_output_location(batch)
    manifest_path = batch / "batch_preparation.json"
    preparation = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if preparation.get("schema_version") != SCHEMA_VERSION or not preparation.get("papers"):
        raise ValueError("不是有效的v2.2准备目录")
    if preparation.get("release_version") != RELEASE_VERSION:
        raise ValueError(f"准备批次的release_version不匹配当前发行号{RELEASE_VERSION}；请用本版另建准备目录")
    if preparation.get("scope_contract_version") != "1":
        raise ValueError("准备批次缺少本版提取范围契约，不能删除或降级")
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
        if json.loads((folder / "scope_manifest.json").read_text(encoding="utf-8-sig")) != preparation.get("outcome_scope"):
            raise ValueError("逐篇结局范围与批次范围不一致")
        for reserved in ("last_message.txt", "codex_stdout.log", "validation_after_run.json", "execution_result.json"):
            if (folder / reserved).exists() or (folder / reserved).is_symlink():
                raise FileExistsError(f"拒绝覆盖已有运行产物：{folder / reserved}")
        for data_file in folder.glob("*.csv"):
            if data_file.resolve().parent != folder.resolve():
                raise ValueError(f"数据文件指向文章目录之外：{data_file}")
            if data_file.name == "visual_page_review.csv":
                # Its exact untouched pending rows were verified against the
                # preparation fingerprint above. Other existing data is barred.
                continue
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
        command = [executable, "-a", "never", "-c", 'service_tier="default"', "exec", "-C", str(paper_dir), "-s", "workspace-write",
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
            verify_prepared(entry, paper_dir, allow_generated=True)
            validation = validate_paper(paper_dir)
            write_json_new(paper_dir / "validation_after_run.json", validation)
            from figure_delivery import delivery_review_status
            figure_status = delivery_review_status(paper_dir)
            if process_code != 0:
                status = "execution_failed"
            elif validation.get("errors"):
                status = "validation_failed"
            elif figure_status == "needs_independent_review":
                status = "needs_independent_review"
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
    parser.add_argument("--outcome-scope", nargs="+", default=[], help="限定结局家族；未提供时保留完整codebook范围")
    parser.add_argument("--figure-bundle", type=Path, action="append", default=[], help="图形来源证据目录，可明确声明复用已核对的原始读点；准备时核对PDF并冻结复制")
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
            if not args.execute or args.output_dir or args.paper_ids or args.include_observational or args.figure_bundle or args.outcome_scope:
                parser.error("prepared-dir只与--execute使用，不另指定output-dir、paper-ids、figure-bundle或范围设置")
            batch = args.prepared_dir
        else:
            if not args.output_dir:
                parser.error("pdf-dir需要output-dir（必须为新目录）")
            batch, record = prepare_batch(args.pdf_dir, args.output_dir, args.paper_ids, args.dpi, args.include_observational, args.figure_bundle, args.outcome_scope)
            print(f"已准备{len(record['papers'])}篇：{batch}；未视为提取完成。")
        if args.execute:
            return execute_batch(batch, args.codex, args.model, args.timeout)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        parser.exit(1, f"停止：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
