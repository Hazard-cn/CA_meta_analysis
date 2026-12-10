"""User-accepted external tables as immutable compiler sources, with native fallback.

Only provenance, structure and supported notation are checked here. Acceptance
of transcription/layout is supplied by the user, never inferred from an OCR
score or misrepresented as a new independent scientific/source review.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from pathlib import Path

from v3_paddle_tables import digest, inside, parse_tables, read_json, safe_id

FORMAT = "ca_external_table_source_package_1"
PACKAGE_NAME = "external_tables.json"


def typography(text):
    """Decode presentation only. Numeric superscripts/ranges/units stay intact."""
    value = str(text).strip()
    if len(value) >= 2 and value.startswith("$") and value.endswith("$"):
        value = value[1:-1].strip()
    value = value.replace(r"\pm", "±").replace(r"\,", " ").replace(r"\;", " ")
    # Restrict supported wrappers to content already explicitly present.
    previous = None
    while previous != value:
        previous = value
        value = re.sub(r"\\(?:mathrm|text|mathit|mathbf)\{([^{}]*)\}", r"\1", value)
        value = re.sub(r"\{\{([^{}]*)\}\}", r"{\1}", value)
    value = re.sub(r"\^\{([a-zA-Z*†•·]+)\}", r"\1", value)
    return re.sub(r"\s+", " ", value).strip()


def labeled_statistic_components(raw):
    """Read an explicit statistic plus labelled CV; never infer SD/SE or split bare numbers."""
    number = r"[+\-−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?"
    match = re.fullmatch(rf"(?P<primary>NS|{number}[A-Za-z*•·†]*)\s*[,;]\s*CV\s*\(\s*%\s*\)\s*=\s*(?P<cv>{number})\s*", raw, re.IGNORECASE)
    if not match:
        return None
    primary, cv = match.group("primary"), match.group("cv")
    if not math.isfinite(float(cv.replace('−', '-'))) or float(cv.replace('−', '-')) < 0:
        return None
    if primary.lower() != "ns":
        numeric = re.match(number, primary).group()
        if not math.isfinite(float(numeric.replace('−', '-'))):
            return None
    return [{"role": "primary_reported_statistic", "raw": primary},
            {"role": "coefficient_of_variation", "raw": cv, "unit": "%", "explicit_source_label": "CV (%)"}]


def validate_grid(table):
    rows, columns = table.get("rows"), table.get("columns")
    if type(rows) is not int or type(columns) is not int or not (0 < rows <= 2000 and 0 < columns <= 1000):
        raise ValueError("invalid_grid_dimensions")
    if rows * columns > 200000:
        raise ValueError("oversized_grid")
    occupied = set()
    for cell in table.get("cells", []):
        r, c, rs, cs = [cell.get(k) for k in ("row", "column", "rowspan", "colspan")]
        if any(type(v) is not int for v in (r, c, rs, cs)) or not (0 <= r < rows and 0 <= c < columns and rs > 0 and cs > 0):
            raise ValueError("invalid_cell_coordinates")
        if r + rs > rows or c + cs > columns or not isinstance(cell.get("text"), str):
            raise ValueError("invalid_cell_extent_or_text")
        covered = {(y, x) for y in range(r, r+rs) for x in range(c, c+cs)}
        if occupied & covered:
            raise ValueError("overlapping_cells")
        occupied.update(covered)
    if len(occupied) != rows * columns:
        raise ValueError("unrepresented_grid_slots")


def export_package(frozen, output, accept_user_ready=False, excluded=()):
    """Package previously frozen PaddleOCR outputs; no PDF/OCR reinspection."""
    if accept_user_ready is not True:
        raise ValueError("Explicit user-ready acceptance is required")
    frozen, output = Path(frozen).resolve(), Path(output).resolve()
    if output.is_relative_to(frozen):
        raise ValueError("Output must be outside frozen inputs")
    if output.exists():
        raise FileExistsError(output)
    source = read_json(frozen / "manifest.json")
    if source.get("format") != "ca_paddle_table_input_1":
        raise ValueError("Unsupported frozen table input format")
    pid = safe_id(source["paper_id"])
    excluded = set(excluded)
    if excluded - {r["region_id"] for r in source["regions"]}:
        raise ValueError("Unknown excluded region")
    package = {"format": FORMAT, "paper_id": pid, "pdf_sha256": source["pdf_sha256"], "pdf_pages": source["pdf_pages"],
        "acceptance": {"asserted_by": "user", "scope": "table_transcription_and_layout",
                       "status": "ready_for_reuse", "repeat_visual_review_required": False},
        "origin": {"frozen_manifest_sha256": digest(frozen / "manifest.json"), "frozen_directory": str(frozen)},
        "regions": [], "source_accuracy_independently_reverified": False, "analysis_ready": False}
    files, input_hashes = {}, {str(frozen / "manifest.json"): digest(frozen / "manifest.json")}
    seen = set()
    for original in source["regions"]:
        rid = safe_id(original["region_id"])
        if rid in seen:
            raise ValueError("Duplicate region ID")
        seen.add(rid)
        region = {"region_id": rid, "kind": "table", "page": original["page"],
                  "source_bbox_points": original["source_bbox_points"], "status": "native_fallback", "reason": ""}
        try:
            if rid in excluded:
                raise ValueError("user_excluded")
            if original.get("status") != "candidate":
                raise ValueError("upstream_region_unavailable")
            html_path = inside(frozen, rid + ".selected.html")
            expected = (original.get("reviewed_provenance", {}).get("corrected_sha256") or
                        original.get("audits", {}).get("original_typography", {}).get("output_html_sha256"))
            if not expected:
                suffix = f"/{pid}/{rid}/raw_table.html"
                matches = [h for p, h in source["input_hashes"].items() if p.replace("\\", "/").endswith(suffix)]
                if len(matches) == 1:
                    expected = matches[0]
            actual = digest(html_path)
            input_hashes[str(html_path)] = actual
            if actual != expected:
                raise ValueError("selected_artifact_hash_mismatch")
            html = html_path.read_text(encoding="utf-8-sig")
            tables = parse_tables(html)
            if tables != original["tables"]:
                raise ValueError("frozen_grid_differs_from_selected_html")
            for table in tables:
                validate_grid(table)
            body = {"region_id": rid, "tables": tables, "upstream_provenance": original}
            data_name, html_name = rid + ".json", rid + ".html"
            data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            html_bytes = html_path.read_bytes()
            files[data_name], files[html_name] = data, html_bytes
            region.update(status="accepted", data_file=data_name, data_sha256=hashlib.sha256(data).hexdigest(),
                          html_file=html_name, html_sha256=hashlib.sha256(html_bytes).hexdigest())
        except (OSError, ValueError, KeyError, TypeError) as error:
            region["reason"] = str(error)
        package["regions"].append(region)
    if any(digest(p) != h for p, h in input_hashes.items()):
        raise ValueError("Input changed during packaging")
    output.mkdir(parents=True)
    for name, data in files.items():
        (output / name).write_bytes(data)
    (output / PACKAGE_NAME).write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "packaging_input_hashes.json").write_text(json.dumps(input_hashes, indent=2, ensure_ascii=False), encoding="utf-8")
    return package


def read_package(path, paper_id, pdf_sha256, pages):
    """A malformed region falls back; wrong paper/version cannot be attached."""
    path = Path(path).resolve()
    package = read_json(path)
    if package.get("format") != FORMAT or package.get("paper_id") != paper_id or package.get("pdf_sha256") != pdf_sha256 or package.get("pdf_pages") != pages:
        raise ValueError("External package paper/PDF/version mismatch")
    acceptance = package.get("acceptance", {})
    if not (acceptance.get("asserted_by") == "user" and acceptance.get("scope") == "table_transcription_and_layout" and
            acceptance.get("status") == "ready_for_reuse" and acceptance.get("repeat_visual_review_required") is False):
        raise ValueError("External package lacks explicit user-ready acceptance")
    sha = digest(path)
    rows, accepted, fallback, seen = {}, [], [], set()
    for region in package["regions"]:
        rid = safe_id(region["region_id"])
        if rid in seen:
            raise ValueError("Duplicate external region")
        seen.add(rid)
        try:
            if region.get("kind") != "table":
                raise ValueError("non_table_not_supported")
            if region.get("status") != "accepted":
                raise ValueError(region.get("reason") or "region_not_accepted")
            page, box = region["page"], region["source_bbox_points"]
            if type(page) is not int or not 1 <= page <= pages:
                raise ValueError("invalid_page")
            if not isinstance(box, list) or len(box) != 4 or not all(type(v) in (int, float) and math.isfinite(v) for v in box) or not (0 <= box[0] < box[2] and 0 <= box[1] < box[3]):
                raise ValueError("invalid_region_bbox")
            if region.get("data_file") != rid + ".json" or region.get("html_file") != rid + ".html":
                raise ValueError("region_artifact_names_must_match_id")
            data_path, html_path = inside(path.parent, region["data_file"]), inside(path.parent, region["html_file"])
            if digest(data_path) != region["data_sha256"] or digest(html_path) != region["html_sha256"]:
                raise ValueError("region_artifact_hash_mismatch")
            body = read_json(data_path)
            if body.get("region_id") != rid or not body.get("tables"):
                raise ValueError("region_body_mismatch")
            local = {}
            for ti, table in enumerate(body["tables"]):
                validate_grid(table)
                grid = [[{"raw": "", "verbatim_raw": "", "slot_status": "span_covered"} for _ in range(table["columns"])] for _ in range(table["rows"])]
                for cell in table["cells"]:
                    grid[cell["row"]][cell["column"]] = {"raw": typography(cell["text"]), "verbatim_raw": cell["text"],
                        "slot_status": "anchor", "rowspan": cell["rowspan"], "colspan": cell["colspan"]}
                for ri, cells in enumerate(grid):
                    line_id = f"xt_{rid}_t{ti:03d}_r{ri:04d}"
                    for ci, cell in enumerate(cells):
                        cell.update(origin="external_table", region_id=rid, table_index=ti, row_index=ri, column_index=ci,
                            external_package_sha256=sha, external_data_sha256=region["data_sha256"],
                            bbox=box, bbox_scope="table_region_not_cell", word_id=f"{line_id}c{ci}")
                    local[line_id] = {"page": page, "text": " | ".join(c["verbatim_raw"] for c in cells),
                        "cells": cells, "origin": "external_table", "region_id": rid}
            if set(local) & set(rows):
                raise ValueError("external_source_id_collision")
            rows.update(local)
            accepted.append({"region_id": rid, "page": page, "data_file": region["data_file"], "html_file": region["html_file"],
                "source_bbox_points": box, "tables": body["tables"]})
        except (OSError, ValueError, KeyError, TypeError) as error:
            fallback.append({"region_id": rid, "page": region.get("page"), "reason": str(error), "route": "native_pdf"})
    return {"rows": rows, "accepted": accepted, "fallback": fallback, "package_sha256": sha,
            "acceptance": acceptance, "path": str(path)}


def load_packet(paper, plan):
    """Merge providers in memory. The original source_lines.json never changes."""
    paper = Path(paper)
    packet = read_json(paper / "semantic_input/source_lines.json")
    expected = plan.get("external_table_package_sha256")
    if expected is None:
        return packet
    path = paper / "semantic_input/external_tables" / PACKAGE_NAME
    if not isinstance(expected, str) or digest(path) != expected:
        raise ValueError("External table package fingerprint mismatch")
    pid = read_json(paper / "task_paths.json")["paper_id"]
    external = read_package(path, pid, packet["pdf_sha256"], packet["pages"])
    if set(external["rows"]) & set(packet["rows"]):
        raise ValueError("Native/external source ID collision")
    packet["rows"].update(external["rows"])
    packet["external_sources"] = {k: v for k, v in external.items() if k != "rows"}
    providers = {}
    for group in plan.get("table_groups", []) + plan.get("statistics_groups", []):
        for selector in group.get("rows", []):
            line = packet["rows"].get(selector["line"])
            if line is None and selector["line"].startswith("xt_"):
                raise ValueError("External source unavailable; use native source rows for this fallback region: " + selector["line"])
            if line is not None:
                key = (line["page"], group["table"])
                provider = line.get("origin", "native_pdf")
                if providers.setdefault(key, provider) != provider:
                    raise ValueError("Use one source provider per table/page, including comparison statistics")
    return packet


def validate_evidence(paper, evidence, packet=None):
    binding = evidence.get("external_source")
    if binding is None:
        return False
    if not isinstance(binding, dict) or set(binding) != {"package_sha256", "line", "index"}:
        raise ValueError("External evidence requires exact package/line/index binding")
    packet = packet or load_packet(paper, {"external_table_package_sha256": binding["package_sha256"]})
    if packet.get("external_sources", {}).get("package_sha256") != binding["package_sha256"]:
        raise ValueError("Evidence external package mismatch")
    line = packet["rows"].get(binding["line"], {})
    index = binding["index"]
    if line.get("origin") != "external_table" or line.get("page") != evidence.get("page") or type(index) is not int or not 0 <= index < len(line["cells"]):
        raise ValueError("External evidence cell/page mismatch")
    cell = line["cells"][index]
    normal = lambda s: re.sub(r"\s+", "", str(s))
    if not evidence.get("locator") or not evidence.get("quote") or cell["slot_status"] != "anchor" or normal(evidence["quote"]) not in {normal(cell["raw"]), normal(cell["verbatim_raw"])}:
        raise ValueError("External evidence must quote its exact accepted cell")
    return True


def write_reading_files(external, output):
    output = Path(output)
    index = ["USER-ACCEPTED EXTERNAL TABLE SOURCES. Reuse transcription/layout; no repeated visual checking.",
             "Source rows start xt_; cell index is the zero-based printed grid column. Covered spans cannot supply values.",
             "Interpret treatments, years, depths, units, independent n and SD/SE from table context and article methods.",
             "Native source packet remains available for full-text context and fallback. Figures are outside this interface."]
    for item in external["accepted"]:
        rid = item["region_id"]
        lines = [f"EXTERNAL TABLE {rid}; physical PDF page {item['page']}; accepted for transcription/layout."]
        for ti, table in enumerate(item["tables"]):
            lines.append(f"table_index={ti}; dimensions={table['rows']}x{table['columns']}")
            for name in ("caption", "outside_table_text"):
                if table.get(name):
                    lines.append(name + "=" + table[name])
            spans = [f"r{c['row']}c{c['column']}={c['rowspan']}x{c['colspan']}" for c in table["cells"] if c["rowspan"] > 1 or c["colspan"] > 1]
            lines.append("spans=" + ",".join(spans))
            for ri in range(table["rows"]):
                line_id = f"xt_{rid}_t{ti:03d}_r{ri:04d}"
                cells = external["rows"][line_id]["cells"]
                lines.append("[" + line_id + "] " + " | ".join(f"c{i}={json.dumps(c['raw'], ensure_ascii=False)}" for i, c in enumerate(cells) if c["slot_status"] == "anchor"))
        (output / (rid + ".txt")).write_text("\n".join(lines) + "\n", encoding="utf-8")
        index.append(f"{rid} page={item['page']} -> semantic_input/external_tables/{rid}.txt")
    for item in external["fallback"]:
        index.append(f"{item['region_id']} page={item['page']} -> NATIVE FALLBACK: {item['reason']}")
    (output / "index.txt").write_text("\n".join(index) + "\n", encoding="utf-8")


def attach(paper, source_package, paper_id, packet):
    """Freeze a portable package; missing paper input keeps the native workflow."""
    paper, source_package = Path(paper), Path(source_package).resolve()
    output = paper / "semantic_input/external_tables"
    if output.exists():
        raise FileExistsError(output)
    if not source_package.is_file():
        output.mkdir()
        report = {"accepted_regions": 0, "fallback_regions": 1, "package_sha256": None,
                  "fallback": [{"reason": "external_package_missing", "route": "native_pdf"}]}
    else:
        external = read_package(source_package, paper_id, packet["pdf_sha256"], packet["pages"])
        output.mkdir()
        shutil.copy2(source_package, output / PACKAGE_NAME)
        for item in external["accepted"]:
            for name in (item["data_file"], item["html_file"]):
                target = inside(output, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(inside(source_package.parent, name), target)
        # Preserve rejected metadata in manifest, but never copy a failed payload.
        frozen = read_package(output / PACKAGE_NAME, paper_id, packet["pdf_sha256"], packet["pages"])
        if frozen["rows"] != external["rows"] or frozen["package_sha256"] != external["package_sha256"]:
            raise ValueError("External input changed while freezing")
        write_reading_files(frozen, output)
        report = {"accepted_regions": len(frozen["accepted"]), "fallback_regions": len(frozen["fallback"]),
                  "source_rows": len(frozen["rows"]), "package_sha256": frozen["package_sha256"],
                  "fallback": frozen["fallback"], "acceptance": frozen["acceptance"]}
    (output / "import_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


PROMPT_NOTE = """\n## 外部表格正式来源接口
外部表格的文字、数值及布局已由用户确认可复用。读取 semantic_input/external_tables/index.txt，按需读取对应表格 .txt。
在 extraction_plan.json 中增加 external_table_package_sha256="{package_sha256}"；packet_sha256 仍使用原生来源包指纹。
table_groups、statistics_groups 的 row.line 可直接使用 xt_ 来源行，column.index 使用其 c 列号，数值由本地编译器读取。
表头/误差类型证据可用 external_source={{"package_sha256":"{package_sha256}","line":"xt_...","index":列号}} 并提供该格的完整 quote、page、locator。
已接受区域不再重复识别或复核数字、表头和布局；你负责结合全文解释处理、年份、土层、单位、n、SD/SE 及统计口径。
优先读取外部表格索引和目标表格文本；已接受表格的均值和统计项统一绑定 xt_ 来源。不要从 PDF、原生数字行或页图重新转录、重建或逐格比对这些表格，也不运行 OCR。
原阅读计划中的页图只用于这些区域以外的内容、图形、方法或原流程兜底；不得把外部复用写成再次查看了该表原图。
未通过或缺失区域使用原生来源行。一个表在同一页的数值只选一种来源表示，避免双重提取。
不猜测未报告的含义，不改变科学判断、分级或已有数据。图形仍走原流程，本接口不提供图形数值。
"""
