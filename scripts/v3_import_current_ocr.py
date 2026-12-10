"""Convert selected, existing v1.9 OCR catalog results to v3.1 table sources.

No OCR, model invocation or scientific reinterpretation. A manifest explicitly
binds catalog IDs and PDF hashes to extraction IDs; no automatic whole-library run.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import socket

from external_table_sources import FORMAT, PACKAGE_NAME, read_package, validate_grid
from v3_paddle_tables import inside, parse_tables, safe_id

VERSION = "ca_current_ocr_import_1"
RELEASE = Path(__file__).resolve().parents[1]


class Inputs:
    def __init__(self):
        self.hashes = {}

    def bytes(self, path):
        path = Path(path)
        data = path.read_bytes()
        value = hashlib.sha256(data).hexdigest()
        previous = self.hashes.setdefault(str(path), value)
        if previous != value:
            raise ValueError("Input changed during import: " + str(path))
        return data

    def json(self, path):
        return json.loads(self.bytes(path).decode("utf-8-sig"))

    def verify(self):
        for path, expected in self.hashes.items():
            if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
                raise ValueError("Input changed during import: " + path)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


def select_mapping(payload, selected=()):
    records = payload.get("records") if isinstance(payload, dict) else payload
    if not isinstance(records, list) or not records:
        raise ValueError("Explicit nonempty paper manifest required")
    mapping, original_ids = {}, set()
    for row in records:
        pid = row.get("extraction_id", "")
        original = safe_id(row["paper_id"])
        if not re.fullmatch(r"A\d{4}", pid):
            raise ValueError("Extraction ID must be A####")
        if pid in mapping or original in original_ids:
            raise ValueError("Duplicate paper mapping")
        if not re.fullmatch(r"[0-9a-f]{64}", row.get("sha256", "")):
            raise ValueError("Invalid PDF fingerprint")
        mapping[pid] = row
        original_ids.add(original)
    if set(selected) - set(mapping):
        raise ValueError("Selected extraction ID absent from manifest")
    return {pid: row for pid, row in mapping.items() if not selected or pid in selected}


def location(target, early, sizes):
    rid = safe_id(target["region"] if early else target["id"])
    page = target["pdf_page"]
    box = target["bbox"] if early else target["source_bbox_points"]
    if type(page) is not int or not 1 <= page <= len(sizes):
        raise ValueError("Invalid physical PDF page")
    if not isinstance(box, list) or len(box) != 4 or not all(type(v) in (int, float) and math.isfinite(v) for v in box):
        raise ValueError("Invalid source bounding box")
    width, height = sizes[page - 1]
    if not (0 <= box[0] < box[2] <= width + 2 and 0 <= box[1] < box[3] <= height + 2):
        raise ValueError("Source bounding box outside PDF page")
    return rid, page, box


def convert_paper(root, row, pid, expected_sha, output, inputs):
    import fitz

    original = row["paper_id"]
    base = inside(root, row["directory"])
    result = inside(root, row["result"])
    if base != inside(root, "papers", original) or not result.is_relative_to(base):
        raise ValueError("Catalog paper directory mismatch")
    identity = inputs.json(base / "identity.json")
    for key in ("paper_id", "sha256", "pages", "node", "code", "directory", "result"):
        if identity.get(key) != row.get(key):
            raise ValueError("Catalog/identity mismatch: " + key)
    pdf_path = inside(base, "source.pdf")
    pdf_bytes = inputs.bytes(pdf_path)
    pdfsha = hashlib.sha256(pdf_bytes).hexdigest()
    if pdfsha != expected_sha or row["sha256"] != pdfsha:
        raise ValueError("Catalog/manifest/PDF fingerprint mismatch")
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        sizes = [(page.rect.width, page.rect.height) for page in doc]
    if len(sizes) != row["pages"]:
        raise ValueError("Catalog/PDF page count mismatch")
    early = row["node"] in {"early295_prior95", "early295_mac100", "early295_local100"}
    if early:
        target_path = inside(base, "provenance", "regions_original.json")
        targets = inputs.json(target_path)
    elif row["node"] in {"cloud", "mac", "local"}:
        target_path = inside(result, "targets.json")
        target_data = inputs.json(target_path)
        if target_data.get("paper") != row["code"] or target_data.get("source_sha256") != pdfsha:
            raise ValueError("Targets/PDF identity mismatch")
        targets = target_data["targets"]
    else:
        raise ValueError("Unsupported current OCR source layout: " + str(row["node"]))
    table_targets = [t for t in targets if t.get("kind") == "table"]
    ids = [safe_id(t["region"] if early else t["id"]) for t in table_targets]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate target region")
    if len(table_targets) != row["tables"]:
        raise ValueError("Catalog/target table count mismatch")
    destination = output / "external_packages" / pid
    destination.mkdir(parents=True)
    (output / "pdfs" / (pid + ".pdf")).write_bytes(pdf_bytes)
    package = {"format": FORMAT, "paper_id": pid, "pdf_sha256": pdfsha, "pdf_pages": len(sizes),
        "acceptance": {"asserted_by": "user", "scope": "table_transcription_and_layout",
                       "status": "ready_for_reuse", "repeat_visual_review_required": False},
        "origin": {"format": VERSION, "original_paper_id": original, "source_code": row["code"],
                   "catalog_directory": str(root), "source_identity": row,
                   "catalog_sha256": inputs.hashes[str(root / "paper_catalog.json")],
                   "target_inventory_sha256": inputs.hashes[str(target_path)]},
        "regions": [], "source_accuracy_independently_reverified": False, "analysis_ready": False}
    sources = []
    for target in table_targets:
        rid = safe_id(target["region"] if early else target["id"])
        region = {"region_id": rid, "kind": "table", "page": target.get("pdf_page"),
                  "source_bbox_points": target.get("bbox" if early else "source_bbox_points"),
                  "status": "native_fallback", "reason": ""}
        if early:
            folder = inside(result, "regions", rid, "v190")
            html_path, record_path = folder / "candidate.html", folder / "receipt.json"
        else:
            folder = inside(result, rid)
            html_path, record_path = folder / "candidate_table.html", folder / "record.json"
        try:
            _, page, box = location(target, early, sizes)
            record = inputs.json(record_path)
            if record.get("source_sha256") != pdfsha:
                raise ValueError("Region/PDF fingerprint mismatch")
            if early:
                if (target.get("source_sha256") != pdfsha or target.get("code") != row["code"] or
                        record.get("id") != target.get("id") or record.get("code") != row["code"]):
                    raise ValueError("Receipt/target identity mismatch")
            elif (record.get("paper_id") != original or record.get("paper") != row["code"] or
                  record.get("region") != rid or record.get("pdf_page") != page or
                  record.get("source_bbox_points") != box):
                raise ValueError("Record/target identity or location mismatch")
            html_bytes = inputs.bytes(html_path)
            htmlsha = hashlib.sha256(html_bytes).hexdigest()
            if record.get("candidate_sha256") != htmlsha:
                raise ValueError("Candidate fingerprint mismatch")
            tables = parse_tables(html_bytes.decode("utf-8-sig"))
            for table in tables:
                validate_grid(table)
            data = {"region_id": rid, "tables": tables, "upstream_provenance": {
                "candidate_path": str(html_path), "candidate_sha256": htmlsha,
                "record_path": str(record_path), "record_sha256": inputs.hashes[str(record_path)],
                "record": record, "original_location": target}}
            write_json(destination / (rid + ".json"), data)
            (destination / (rid + ".html")).write_bytes(html_bytes)
            region.update(status="accepted", data_file=rid + ".json",
                data_sha256=hashlib.sha256((destination / (rid + ".json")).read_bytes()).hexdigest(),
                html_file=rid + ".html", html_sha256=htmlsha)
            sources.append({"region_id": rid, "candidate_path": str(html_path), "candidate_sha256": htmlsha})
        except (OSError, ValueError, KeyError, TypeError) as error:
            region["reason"] = f"{type(error).__name__}: {error}"
        package["regions"].append(region)
    write_json(destination / PACKAGE_NAME, package)
    parsed = read_package(destination / PACKAGE_NAME, pid, pdfsha, len(sizes))
    return {"paper_id": original, "extraction_id": pid, "source_code": row["code"], "node": row["node"],
        "pdf_sha256": pdfsha, "pages": len(sizes), "table_regions": len(table_targets),
        "accepted_regions": len(parsed["accepted"]), "fallback_regions": len(parsed["fallback"]),
        "fallback": parsed["fallback"], "source_rows": len(parsed["rows"]),
        "anchor_cells": sum(c["slot_status"] == "anchor" for r in parsed["rows"].values() for c in r["cells"]),
        "package_sha256": parsed["package_sha256"], "selected_sources": sources,
        "body_ocr_available": row.get("body_ocr", False), "body_ocr_imported": False}


def import_results(root, manifest, output, accept_user_ready=False, selected=()):
    if accept_user_ready is not True:
        raise ValueError("Explicit user-ready acceptance required for OCR reuse")
    root, manifest, output = Path(root).resolve(), Path(manifest).resolve(), Path(output).resolve()
    if output.exists():
        raise FileExistsError(output)
    if output.is_relative_to(root) or output.is_relative_to(RELEASE) or manifest.is_relative_to(output):
        raise ValueError("Output must be outside source/release inputs")
    inputs = Inputs()
    manifest_bytes = inputs.bytes(manifest)
    mapping = select_mapping(json.loads(manifest_bytes.decode("utf-8-sig")), selected)
    catalog = inputs.json(root / "paper_catalog.json")
    by_id = {}
    for row in catalog:
        original = safe_id(row["paper_id"])
        if original in by_id:
            raise ValueError("Duplicate catalog paper ID")
        by_id[original] = row
    missing = [r["paper_id"] for r in mapping.values() if r["paper_id"] not in by_id]
    if missing:
        raise ValueError("Mapped papers absent from catalog: " + ", ".join(missing))
    output.mkdir(parents=True)
    (output / "pdfs").mkdir()
    (output / "paper_manifest.json").write_bytes(manifest_bytes)
    papers = [convert_paper(root, by_id[row["paper_id"]], pid, row["sha256"], output, inputs)
              for pid, row in mapping.items()]
    inputs.verify()
    totals = {key: sum(p[key] for p in papers) for key in
              ("table_regions", "accepted_regions", "fallback_regions", "source_rows", "anchor_cells")}
    result = {"format": VERSION, "mode": "user_accepted_external_sources", "papers": papers,
        "totals": {"papers": len(papers), **totals}, "catalog_directory": str(root),
        "mapping_sha256": inputs.hashes[str(manifest)], "selected_extraction_ids": list(mapping),
        "input_files_hashed": len(inputs.hashes), "input_files_changed": 0,
        "model_calls": 0, "ocr_inference_calls": 0, "repeat_transcription_performed": False,
        "source_accuracy_verified": False, "analysis_ready": False, "scientific_rules_changed": False}
    write_json(output / "input_hashes.json", inputs.hashes)
    write_json(output / "paper_identity_map.json", mapping)
    write_json(output / "import_summary.json", result)
    keys = ["paper_id", "extraction_id", "node", "pdf_sha256", "pages", "table_regions", "accepted_regions", "fallback_regions", "source_rows", "anchor_cells"]
    with (output / "import_summary.csv").open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(papers)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ocr-results", type=Path, required=True)
    parser.add_argument("--paper-manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--paper-ids", nargs="+", default=[])
    parser.add_argument("--accept-user-ready", action="store_true")
    args = parser.parse_args()
    def blocked(*args, **kwargs):
        raise RuntimeError("Offline OCR import prohibits network/model calls")
    socket.socket.connect = blocked
    socket.create_connection = blocked
    result = import_results(args.ocr_results, args.paper_manifest, args.output_dir,
                            args.accept_user_ready, args.paper_ids)
    print(json.dumps(result["totals"], ensure_ascii=False))


if __name__ == "__main__":
    main()
