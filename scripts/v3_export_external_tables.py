"""Export already accepted table transcriptions to compiler packages, offline."""
from __future__ import annotations

import argparse
import csv
import json
import socket
from pathlib import Path

from external_table_sources import export_package, read_package, PACKAGE_NAME
from numeric_contract import parse_printed_number
from v3_paddle_tables import digest, read_json


def blocked(*args, **kwargs):
    raise RuntimeError("External table packaging prohibits model/network calls")


def export_batch(inputs, output, accept_user_ready=False):
    inputs, output = Path(inputs).resolve(), Path(output).resolve()
    if output.is_relative_to(inputs):
        raise ValueError("Output must be outside input tree")
    if output.exists():
        raise FileExistsError(output)
    sources = sorted(inputs.glob("*/semantic_input/paddle_tables/manifest.json"))
    if not sources:
        raise ValueError("Expected <paper>/semantic_input/paddle_tables/manifest.json")
    if not accept_user_ready:
        raise ValueError("User-ready acceptance required; it does not certify scientific semantics")
    output.mkdir(parents=True)
    reports, fallback, hashes = [], [], {}
    for manifest in sources:
        source = read_json(manifest)
        pid = source["paper_id"]
        package = export_package(manifest.parent, output / pid, True)
        hashes.update(read_json(output / pid / "packaging_input_hashes.json"))
        loaded = read_package(output / pid / PACKAGE_NAME, pid, source["pdf_sha256"], source["pdf_pages"])
        cells = [c for row in loaded["rows"].values() for c in row["cells"] if c["slot_status"] == "anchor"]
        parsed = [parse_printed_number(c["raw"]) for c in cells]
        report = {"paper_id": pid, "regions": len(package["regions"]), "accepted_regions": len(loaded["accepted"]),
            "fallback_regions": len(loaded["fallback"]), "source_rows": len(loaded["rows"]), "anchor_cells": len(cells),
            "supported_numeric_expressions": sum(p["status"] == "parsed" and not p["approximate"] for p in parsed),
            "source_accuracy_rechecked": False, "model_calls": 0}
        reports.append(report)
        fallback.extend({"paper_id": pid, **r} for r in loaded["fallback"])
    if any(digest(p) != h for p, h in hashes.items()):
        raise ValueError("Input changed during packaging")
    totals = {k: sum(r[k] for r in reports) for k in ("regions", "accepted_regions", "fallback_regions", "source_rows", "anchor_cells", "supported_numeric_expressions")}
    summary = {"papers": len(reports), "totals": totals, "per_paper": reports, "fallback": fallback,
        "acceptance_basis": "user_statement_ready_for_reuse_transcription_and_layout", "repeat_content_review_performed": False,
        "scientific_semantics_or_abc_changed": False, "model_calls": 0, "ocr_inference_calls": 0,
        "input_files_hashed": len(hashes), "input_files_changed": 0, "analysis_ready": False}
    for name, value in (("export_summary.json", summary), ("input_hashes.json", hashes)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    with (output / "per_paper_export.csv").open("x", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(reports[0]))
        writer.writeheader()
        writer.writerows(reports)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paddle-inputs", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--accept-user-ready", action="store_true", help="record existing user acceptance; no repeated visual review")
    args = parser.parse_args()
    socket.socket.connect = blocked
    socket.create_connection = blocked
    result = export_batch(args.paddle_inputs, args.output_dir, args.accept_user_ready)
    print(json.dumps({k: result[k] for k in ("papers", "totals", "input_files_changed", "model_calls")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
