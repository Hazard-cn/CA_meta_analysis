"""Import frozen PaddleOCR table results; never run OCR or change source cells.

The table packet is an advisory reading aid. Its cell coordinates are OCR grid
coordinates, not compiler source IDs. Native PDF text/images remain available.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

VERSION = "ca_paddle_table_input_1"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Unsafe paper/region identifier")
    return value


def inside(root, *parts):
    root = Path(root).resolve()
    path = root.joinpath(*parts).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Input path leaves snapshot")
    return path


class TableParser(HTMLParser):
    """Retain every cell, blank, span and super/subscript; reject broken grids."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.current, self.row, self.cell = [], None, None, None
        self.outer_text = ""

    def add_text(self, data):
        if self.cell is not None:
            self.cell["text"] += data
        elif self.current is not None:
            self.current["caption"] += data
        else:
            self.outer_text += data

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"sup", "sub", "br"}:
            self.add_text({"sup": "^{", "sub": "_{", "br": "\n"}[tag])
        elif tag == "table":
            if self.current is not None:
                raise ValueError("nested_table")
            self.current = {"rows_raw": [], "caption": ""}
        elif tag == "tr" and self.current is not None:
            if self.row is not None:
                raise ValueError("unclosed_row")
            self.row = []
        elif tag in {"td", "th"} and self.current is not None:
            if self.row is None or self.cell is not None:
                raise ValueError("cell_outside_row_or_nested_cell")
            try:
                rs, cs = int(attrs.get("rowspan", 1)), int(attrs.get("colspan", 1))
            except ValueError as exc:
                raise ValueError("invalid_span") from exc
            if not 1 <= rs <= 1000 or not 1 <= cs <= 1000:
                raise ValueError("invalid_span")
            self.cell = {"text": "", "rowspan": rs, "colspan": cs, "tag": tag}
        elif self.cell is not None:
            if tag not in {"b", "i", "em", "strong", "span", "p", "font"}:
                raise ValueError("unsupported_cell_markup:" + tag)

    def handle_endtag(self, tag):
        if tag in {"sup", "sub"}:
            self.add_text("}")
        elif tag in {"td", "th"}:
            if self.cell is None or self.row is None:
                raise ValueError("unmatched_cell_end")
            self.cell["text"] = self.cell["text"].strip()
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr" and self.current is not None:
            if self.cell is not None or self.row is None:
                raise ValueError("unclosed_cell")
            self.current["rows_raw"].append(self.row)
            self.row = None
        elif tag == "table":
            if self.current is None or self.row is not None:
                raise ValueError("unclosed_row_or_unmatched_table")
            self.tables.append(self.current)
            self.current = None

    def handle_data(self, data):
        self.add_text(data)


def parse_tables(html):
    parser = TableParser()
    parser.feed(html)
    parser.close()
    if parser.current is not None or parser.row is not None or parser.cell is not None:
        raise ValueError("truncated_html")
    if not parser.tables:
        raise ValueError("no_html_table")
    out = []
    for table in parser.tables:
        occupied, cells = {}, []
        for r, row in enumerate(table["rows_raw"]):
            c = 0
            for source in row:
                while (r, c) in occupied:
                    c += 1
                cell = {"row": r, "column": c, **source}
                for y in range(r, r + cell["rowspan"]):
                    for x in range(c, c + cell["colspan"]):
                        if (y, x) in occupied:
                            raise ValueError("overlapping_spans")
                        occupied[y, x] = (r, c)
                cells.append(cell)
                c += cell["colspan"]
        if not occupied or max(y for y, _ in occupied) >= len(table["rows_raw"]):
            raise ValueError("empty_table_or_rowspan_outside_table")
        out.append({"rows": len(table["rows_raw"]), "columns": max(x for _, x in occupied) + 1,
                    "caption": table["caption"].strip(), "cells": cells})
    out[0]["outside_table_text"] = parser.outer_text.strip()
    return out


def compact(region, page, tables):
    out = [f"OCR candidate {region}; PDF page {page}. Grid coordinates only; not compiler IDs.\n"]
    for ti, table in enumerate(tables):
        out.append(f"table={ti}; rows={table['rows']}; columns={table['columns']}; zero-based rows/columns.\n")
        if table["caption"]:
            out.append("caption=" + json.dumps(table["caption"], ensure_ascii=False) + "\n")
        if table.get("outside_table_text"):
            out.append("outside_table_text=" + json.dumps(table["outside_table_text"], ensure_ascii=False) + "\n")
        spans = [f"r{c['row']}c{c['column']}={c['rowspan']}x{c['colspan']}" for c in table["cells"]
                 if c["rowspan"] != 1 or c["colspan"] != 1]
        headers = [f"r{c['row']}c{c['column']}" for c in table["cells"] if c["tag"] == "th"]
        out.append("spans=" + ",".join(spans) + "; th=" + ",".join(headers) + "\n")
        out.append("TSV: first column is row index; empty means empty or span-covered (see spans).\n")
        grid = [[""] * table["columns"] for _ in range(table["rows"])]
        for cell in table["cells"]:
            grid[cell["row"]][cell["column"]] = cell["text"]
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
        for r, row in enumerate(grid):
            writer.writerow([r, *row])
        out.append(buffer.getvalue())
    return "".join(out)


def build(pdf, paper_id, snapshot, reviewed=None):
    """Read only frozen artifacts, with fingerprint checks before any output."""
    import fitz
    pdf, snapshot = Path(pdf).resolve(), Path(snapshot).resolve()
    reviewed = Path(reviewed).resolve() if reviewed else None
    safe_id(paper_id)
    hashes = {str(pdf): digest(pdf)}

    def load(path, expected=None, as_json=True):
        value = digest(path)
        if expected is not None and expected != value:
            raise ValueError("Artifact fingerprint mismatch: " + str(path))
        hashes[str(Path(path).resolve())] = value
        return read_json(path) if as_json else Path(path).read_text(encoding="utf-8-sig")

    targets = load(inside(snapshot, paper_id, "targets.json"))
    if targets.get("paper") != paper_id or targets.get("source_sha256") != hashes[str(pdf)]:
        raise ValueError("PaddleOCR PDF/paper fingerprint mismatch")
    recognition = load(inside(snapshot, "recognition_summary.json"))
    items = {}
    for item in recognition["tables"]:
        key = (item["paper"], item["id"])
        if key in items:
            raise ValueError("Duplicate recognition region")
        items[key] = item
    overrides = {}
    if reviewed:
        for item in load(inside(reviewed, "manifest.json")):
            key = (item["paper"], item["region"])
            if key in overrides:
                raise ValueError("Duplicate reviewed region")
            overrides[key] = item
    with fitz.open(pdf) as doc:
        page_count = len(doc)
        page_sizes = [(p.rect.width, p.rect.height) for p in doc]
    regions, pending, seen, skipped = [], [], set(), []
    for target in targets["targets"]:
        rid = safe_id(target["id"])
        if rid in seen:
            raise ValueError("Duplicate target region")
        seen.add(rid)
        if target.get("kind") != "table":
            skipped.append(rid)
            continue
        page, box = target["pdf_page"], target.get("source_bbox_points")
        if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= page_count:
            raise ValueError("Invalid physical PDF page")
        if not isinstance(box, list) or len(box) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in box):
            raise ValueError("Invalid source bounding box")
        if not (0 <= box[0] < box[2] <= page_sizes[page-1][0] + 2 and
                0 <= box[1] < box[3] <= page_sizes[page-1][1] + 2):
            raise ValueError("Source bounding box outside PDF page")
        record = items.get((paper_id, rid), {})
        issues = []
        if record and (record.get("pdf_page") != page or record.get("kind") != "table" or
                       record.get("source_bbox_points") != box):
            raise ValueError("Target/recognition location mismatch")
        region = {"region_id": rid, "page": page, "source_bbox_points": box,
                  "orientation": target.get("orientation", {}), "selection": "raw_snapshot",
                  "raw_html": "", "selected_html": "", "tables": [], "compact_text": "", "audits": {},
                  "source_accuracy_verified": False, "compiler_eligible": False}
        raw_path = inside(snapshot, paper_id, rid, "raw_table.html")
        if record.get("status") != "success" or not raw_path.is_file():
            issues.append("recognition_failed_or_missing")
        else:
            region["raw_html"] = load(raw_path, record.get("raw_html_sha256", ""), False)
            region["selected_html"] = region["raw_html"]
            original_audit = inside(snapshot, paper_id, rid, "superscript_audit.json")
            if original_audit.is_file():
                audit = load(original_audit)
                if audit.get("source_sha256") != hashes[str(pdf)] or audit.get("raw_html_sha256") != digest(raw_path):
                    raise ValueError("Original guard provenance mismatch")
                region["audits"]["original_typography"] = audit
                region["selected_html"] = load(inside(snapshot, paper_id, rid, "corrected_table.html"), audit["output_html_sha256"], False)
                region["selection"] = "snapshot_guarded"
            overlay = overrides.get((paper_id, rid))
            if overlay:
                if overlay.get("source_pdf_sha256") != hashes[str(pdf)] or overlay.get("pdf_page") != page:
                    raise ValueError("Reviewed artifact belongs to another PDF/page")
                base = inside(reviewed, paper_id, rid)
                selected_raw = load(inside(base, "selected_raw_table.html"), overlay["selected_raw_sha256"], False)
                chain_hash = overlay["selected_raw_sha256"]
                for name in ("typography", "content", "structure"):
                    audit = load(inside(base, name + "_audit.json"))
                    if audit.get("raw_html_sha256") != chain_hash:
                        raise ValueError("Reviewed correction chain mismatch")
                    if name == "typography" and (audit.get("source_sha256") != hashes[str(pdf)] or audit.get("pdf_page") != page):
                        raise ValueError("Reviewed typography source mismatch")
                    chain_hash = audit["output_html_sha256"]
                    region["audits"][name] = audit
                if chain_hash != overlay["corrected_sha256"]:
                    raise ValueError("Reviewed final fingerprint mismatch")
                region["selected_html"] = load(inside(base, "corrected_table.html"), chain_hash, False)
                region.update(selection="reviewed_snapshot", selected_raw_html=selected_raw, reviewed_provenance=overlay)
            elif reviewed:
                issues.append("reviewed_override_missing_using_snapshot")
            active_audit = region["audits"].get("typography", region["audits"].get("original_typography", {}))
            region["original_typography_pending_cells"] = region["audits"].get("original_typography", {}).get("review_required_cells", 0)
            region["selected_typography_pending_cells"] = active_audit.get("review_required_cells", 0)
            if region["selected_typography_pending_cells"]:
                issues.append("typography_pending")
            if target.get("orientation", {}).get("review_required"):
                issues.append("orientation_pending")
            try:
                region["tables"] = parse_tables(region["selected_html"])
                region["compact_text"] = compact(rid, page, region["tables"])
            except ValueError as error:
                issues.append("html_structure:" + str(error))
        region["status"] = "candidate" if region["tables"] else "native_fallback"
        # All recognized grids still require source/semantic binding. This queue
        # is independent of scientific pending_human_review and cannot clear it.
        issues.append("source_binding_unverified" if region["tables"] else "native_fallback_required")
        region["pending_reasons"] = issues
        pending.extend({"paper_id": paper_id, "region_id": rid, "page": page, "reason": reason,
                        "disposition": "advisory_only_no_grade_change"} for reason in issues)
        regions.append(region)
    if any(k[0] == paper_id and k[1] not in seen for k in overrides):
        raise ValueError("Reviewed region absent from original target inventory")
    result = {"format": VERSION, "paper_id": paper_id, "pdf": str(pdf), "pdf_sha256": hashes[str(pdf)], "pdf_pages": page_count,
              "snapshot": str(snapshot), "reviewed_snapshot": str(reviewed) if reviewed else None,
              "input_hashes": hashes, "regions": regions, "pending": pending, "skipped_non_table_regions": skipped,
              "model_calls": 0, "source_accuracy_verified": False, "analysis_ready": False,
              "original_data_science_grades_changed": False, "all_native_pages_retained": True}
    result["summary"] = {"table_regions": len(regions), "candidate_regions": sum(bool(r["tables"]) for r in regions),
        "fallback_regions": sum(not r["tables"] for r in regions), "pending_regions": len(regions),
        "pending_reason_groups": len(pending), "pending_by_reason": dict(Counter(p["reason"] for p in pending)),
        "original_typography_pending_cells": sum(r.get("original_typography_pending_cells", 0) for r in regions),
        "selected_typography_pending_cells": sum(r.get("selected_typography_pending_cells", 0) for r in regions)}
    if any(digest(p) != h for p, h in hashes.items()):
        raise ValueError("Input changed during import")
    return result


def index_text(result):
    lines = ["PaddleOCR TABLE CANDIDATES: advisory, unverified; keep native PDF text/images and source IDs.",
             "Read only relevant compact tables below; use native page text for captions, units and footnotes.",
             "OCR values/grid coordinates cannot populate compiler values or certify treatment/year/n/SD/SE."]
    for region in result["regions"]:
        path = f"semantic_input/paddle_tables/{region['region_id']}.txt" if region["tables"] else "native PDF fallback"
        checks = [r for r in region["pending_reasons"] if r != "source_binding_unverified"]
        warning = " checks=" + ";".join(checks) if checks else ""
        lines.append(f"{region['region_id']} page={region['page']} status={region['status']}{warning} -> {path}")
    if not result["regions"]:
        lines.append("No table detected. This is not evidence of table absence; retain the full native reading plan.")
    return "\n".join(lines) + "\n"


def write_outputs(result, output):
    output = Path(output).resolve()
    protected = [Path(result["snapshot"]).resolve(), Path(result["reviewed_snapshot"]).resolve()] if result["reviewed_snapshot"] else [Path(result["snapshot"]).resolve()]
    protected.append(Path(result["pdf"]).parent.resolve())
    if any(output.is_relative_to(p) for p in protected):
        raise ValueError("Output cannot be inside an input snapshot")
    output.mkdir(parents=True, exist_ok=False)
    for region in result["regions"]:
        rid = region["region_id"]
        for key, suffix in (("raw_html", ".raw.html"), ("selected_html", ".selected.html"),
                            ("selected_raw_html", ".selected_raw.html"), ("compact_text", ".txt")):
            if region.get(key):
                (output / (rid + suffix)).write_text(region[key], encoding="utf-8", newline="")
    frozen = {**result, "regions": [{k: v for k, v in r.items() if k not in
               {"raw_html", "selected_html", "selected_raw_html", "compact_text"}} for r in result["regions"]]}
    (output / "manifest.json").write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "index.txt").write_text(index_text(result), encoding="utf-8", newline="")
    with (output / "v3_table_input_pending.csv").open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["paper_id", "region_id", "page", "reason", "disposition"])
        writer.writeheader()
        writer.writerows(result["pending"])


PROMPT_NOTE = """\n## 可选 PaddleOCR 表格阅读材料
另读 semantic_input/paddle_tables/index.txt，按需读取相关表格的 .txt 文件。
这些是未经完整原文核验的 OCR 候选，保留了单元格和合并关系；不是新的数值来源。
仍须按原阅读计划核对全文、表头、脚注和页图；表中坐标不能用作 source_id。
所有数值与 SD/SE 仍绑定 semantic_input/source_lines.json；无法绑定或有冲突时保留原有待定处理。
不读取该目录的完整 manifest、HTML 或其他表格，除非相关紧凑材料存在具体歧义。
"""


def attach(folder, pdf, paper_id, snapshot, reviewed=None):
    result = build(pdf, paper_id, snapshot, reviewed)
    write_outputs(result, Path(folder) / "semantic_input/paddle_tables")
    return PROMPT_NOTE, result


def main():
    import socket
    def no_network(*args, **kwargs):
        raise RuntimeError("Frozen table import prohibits network/model calls")
    socket.socket.connect = no_network
    socket.create_connection = no_network
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--paper-id", required=True)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--reviewed-dir", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    result = build(args.pdf, args.paper_id, args.snapshot_dir, args.reviewed_dir)
    write_outputs(result, args.output_dir)
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
