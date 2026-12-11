"""Read one scholarly XML into source tables, value records and an offline review page."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from collections import Counter

from lxml import etree

from .xml_file import extract_file
from .xml_paragraphs import export_paragraphs
from .xml_method_evidence import link_tables
from .xml_review import write_review
from .xml_values import json_records, write_values, write_values_csv


def write_review_list(tables, values, output):
    """Index flagged records, preserving the original reasons for each entry."""
    count = 0
    with output.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["table_id", "table_label", "source_cell_id", "raw_text",
                         "status", "flags", "review_link"])
        for index,record in enumerate(json_records(tables)):
            table = record["table"]
            if table["status"] == "grid_conflict":
                writer.writerow([table["table_id"], table["label"], "", "", table["status"],
                                 json.dumps(table["issues"], ensure_ascii=False), f"review.html#sheet-{index}"])
                count += 1
        for row in json_records(values):
            evidence = row["semantic_evidence"]
            if not row["flags"] and evidence not in ("review_required", "physical_only"):
                continue
            writer.writerow([row["table_id"], row["label"], row["source_cell_id"], row["raw_text"],
                             evidence, json.dumps(row["flags"], ensure_ascii=False),
                             "review.html#" + row["source_cell_id"]])
            count += 1
    return count


def _attach_locations(records, pdf, report):
    from .xml_pdf_locator import locate_tables
    locations = locate_tables(records, pdf)
    for record, item in zip(records,locations["tables"],strict=True):
        if any(record[key]!=item[key] for key in ("ordinal","table_id","label")):
            raise ValueError("PDF 核对记录与 XML 表不一致")
        record.update(pdf_location=item, pdf_sha256=locations["pdf_sha256"],
                      correspondence_state="pdf_"+item["status"])
        if item["status"]=="located":
            if len(item["pages"])!=1 or locations["identity"]["status"]!="verified":
                raise ValueError("缺少整表单页或论文身份依据")
            record.update(page=str(item["pages"][0]),region=item["regions"],
                          identification=item["reason"])
    report.write_text(json.dumps(locations,ensure_ascii=False,indent=2),encoding="utf8")
    return {key:locations[key] for key in ("pdf_name","pdf_sha256","identity")} | {
        "table_status":dict(Counter(x["status"] for x in locations["tables"]))}


def build_bundle(source, destination, *, pdf=None):
    source, destination = Path(source), Path(destination)
    if os.path.lexists(destination):
        raise FileExistsError(f"结果目录已经存在，请指定新位置：{destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".xml-tables-") as temp:
        build = Path(temp) / "result"
        build.mkdir()
        tables = build / "tables.jsonl"
        values = build / "values.jsonl"
        original = Path(temp)/"unlocated.jsonl"
        xml_sha, statuses = extract_file(source, original)
        paragraphs = export_paragraphs(source,build/"paragraphs.jsonl",expected_sha256=xml_sha)
        records = list(json_records(original))
        link_tables(records,json_records(build/"paragraphs.jsonl"),xml_sha)
        pdf_info = None if pdf is None else _attach_locations(records,pdf,build/"pdf_locations.json")
        raw_cells = sum(len(r["table"]["cells"]) for r in records)
        with tables.open("x",encoding="utf-8",newline="\n") as out:
            for r in records:
                out.write(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n")
        del records
        stats = write_values(tables, values)
        csv_rows = write_values_csv(values, build / "values.csv")
        if csv_rows != stats["values"]:
            raise ValueError("逐值 JSONL 和 CSV 的条数不一致")
        write_review(tables, build / "review.html", values)
        flagged = write_review_list(tables, values, build / "review_queue.csv")
        files = {}
        for path in sorted(build.iterdir()):
            with path.open("rb") as stream:
                files[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
        manifest = {
            "bundle_version": 2, "paragraph_count":paragraphs, "pdf":pdf_info,
            "source_name": source.name, "source_sha256": xml_sha,
            "table_count": sum(statuses.values()), "table_status": dict(statuses),
            "raw_cells": raw_cells, "value_export": stats, "review_entries": flagged,
            "output_sha256": files,
        }
        (build / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if os.path.lexists(destination):
            raise FileExistsError(f"运行期间结果目录已被使用：{destination}")
        # Windows may briefly hold a scanner handle after an HTML/CSV is closed.
        for delay in (0.05, 0.15, 0.4, 0.8, None):
            try:
                build.rename(destination)
                break
            except PermissionError:
                if delay is None or os.name!="nt" or os.path.lexists(destination):
                    raise
                time.sleep(delay)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xml", type=Path, help="论文原文 XML")
    parser.add_argument("--pdf", type=Path, help="可选，同篇原始 PDF。仅在整表位置可核实时附加页码")
    parser.add_argument("-o", "--out", type=Path, help="新目录，默认为 XML 同目录下的 <文件名>-tables")
    args = parser.parse_args(argv)
    destination = args.out or args.xml.with_name(args.xml.stem + "-tables")
    try:
        manifest = build_bundle(args.xml, destination, pdf=args.pdf)
    except (OSError, ValueError, ImportError, etree.XMLSyntaxError) as exc:
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps({"output": str(destination), "table_status": manifest["table_status"],
                      "raw_cells": manifest["raw_cells"],"paragraphs":manifest["paragraph_count"],
                      "pdf":manifest["pdf"]}, ensure_ascii=False))
    return 0 if manifest["table_status"].get("structured") else 3


if __name__ == "__main__":
    sys.exit(main())
