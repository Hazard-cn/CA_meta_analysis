"""Offline input-size and source-overlap comparison using existing table outputs.

Freeze source-only table packets before reading historical extraction references.
Character/UTF-8 counts are exact text measurements, not billed/image/model tokens.
"""
from __future__ import annotations

import argparse
import collections
import json
import socket
import time
from pathlib import Path

import v3_paddle_tables as pt
from semantic_packet import build as build_packet
from v3_compare_localization import pages_from, read_csv
from v3_localize_outcomes import paper_input, write_csv
from v3_pipeline import select_image_pages


def lengths(text):
    return {"chars": len(text), "utf8_bytes": len(text.encode("utf-8"))}


def input_lengths(native, result):
    raw = "".join(r["raw_html"] for r in result["regions"])
    selected = "".join(r["selected_html"] for r in result["regions"])
    compact = "".join(r["compact_text"] for r in result["regions"])
    index = pt.index_text(result)
    texts = {"native_source_packet": native, "ocr_original_html": raw, "ocr_selected_html": selected,
             "ocr_compact_tables": compact, "ocr_index": index,
             "native_plus_selected_html": native + selected,
             "integrated_initial": native + index + pt.PROMPT_NOTE,
             "integrated_read_all_tables": native + index + pt.PROMPT_NOTE + compact}
    out = {name + "_" + unit: value for name, text in texts.items() for unit, value in lengths(text).items()}
    out["initial_added_chars"] = out["integrated_initial_chars"] - out["native_source_packet_chars"]
    out["all_tables_added_chars"] = out["integrated_read_all_tables_chars"] - out["native_source_packet_chars"]
    return out


def coverage(result, page_plan, observations):
    known, unknown = collections.defaultdict(list), []
    for row in observations:
        if row.get("v3_scope") != "in_scope":
            continue
        pages = pages_from(row.get("source_pdf_page", ""), result["pdf_pages"])
        if not pages:
            unknown.append(row["arm_observation_id"])
        for page in pages:
            known[(row["v3_family"], page, row.get("table_figure_id", ""), row.get("data_location_type", ""))].append(row["arm_observation_id"])
    rows = []
    for (family, page, source, kind), ids in sorted(known.items()):
        candidates = [r["region_id"] for r in result["regions"] if r["page"] == page and r["tables"]]
        rows.append({"paper_id": result["paper_id"], "family": family, "page": page, "source_label": source,
            "source_kind": kind, "observation_ids": ids, "baseline_image_page": page in page_plan["image_pages"],
            "native_reading_retained": True, "table_candidate_same_page": kind == "table" and bool(candidates),
            "table_candidate_ids_on_page": candidates if kind == "table" else [],
            "source_identity_verified": False, "interpretation": "page_overlap_only_not_table_or_cell_accuracy"})
    return rows, unknown


def no_network(*args, **kwargs):
    raise RuntimeError("Offline comparison prohibits network and model calls")


def run(batch, reference, snapshot, output, reviewed=None):
    started = time.perf_counter()
    batch, reference, snapshot, output = [Path(x).resolve() for x in (batch, reference, snapshot, output)]
    protected = [batch, reference, snapshot] + ([Path(reviewed).resolve()] if reviewed else [])
    if any(output.is_relative_to(p) for p in protected):
        raise ValueError("Output must be outside all source/reference directories")
    if output.exists():
        raise FileExistsError(output)
    folders = sorted(p for p in batch.iterdir() if p.is_dir() and (p / "papers.csv").is_file())
    if not folders:
        raise ValueError("No paper deliveries found")
    output.mkdir(parents=True)
    generated, hashes = {}, {}
    for folder in folders:
        pdf, pid = paper_input(folder)
        result = pt.build(pdf, pid, snapshot, reviewed)
        hashes.update(result["input_hashes"])
        for path in [*folder.glob("*.csv"), *folder.glob("*.json"), folder / "source/render_manifest.json"]:
            hashes[str(path)] = pt.digest(path)
        packet_path = output / "papers" / pid / "semantic_input"
        packet = build_packet(pdf, packet_path, include_uncertainty=True)
        pt.write_outputs(result, packet_path / "paddle_tables")
        page_plan = select_image_pages(packet)
        native = (packet_path / "source_packet.txt").read_text(encoding="utf-8")
        generated[pid] = (result, page_plan, input_lengths(native, result))
    # Benchmark data cannot select, repair or prune OCR grids.
    reports, units, unknown_rows, pending = [], [], [], []
    for pid, (result, page_plan, sizes) in generated.items():
        obs_file = reference / pid / "v3_observations.csv"
        pending_file = reference / pid / "pending_human_review.csv"
        for path in (obs_file, pending_file):
            hashes[str(path)] = pt.digest(path)
        rows, unknown = coverage(result, page_plan, read_csv(obs_file))
        units.extend(rows)
        unknown_rows.extend({"paper_id": pid, "observation_id": oid} for oid in unknown)
        pending.extend(result["pending"])
        table_units = [r for r in rows if r["source_kind"] == "table"]
        reports.append({"paper_id": pid, "pdf_pages": result["pdf_pages"], **sizes,
            **{k: v for k, v in result["summary"].items() if not isinstance(v, dict)},
            "known_source_page_units": len(rows), "known_table_source_page_units": len(table_units),
            "known_table_units_with_candidate_on_page": sum(r["table_candidate_same_page"] for r in table_units),
            "known_table_units_missing_candidate_on_page": sum(not r["table_candidate_same_page"] for r in table_units),
            "native_source_page_units_retained": len(rows), "unknown_source_page_observations": len(unknown),
            "existing_scientific_pending_groups": len(read_csv(pending_file)),
            "scientific_pending_cleared_by_ocr": 0, "model_calls": 0})
    if any(pt.digest(path) != h for path, h in hashes.items()):
        raise ValueError("Input changed during comparison")
    for name, rows, fields in [
        ("per_paper_comparison.csv", reports, list(reports[0])),
        ("source_page_coverage.csv", units, list(units[0]) if units else ["paper_id"]),
        ("tables_without_candidate_on_page.csv", [r for r in units if r["source_kind"] == "table" and not r["table_candidate_same_page"]], list(units[0]) if units else ["paper_id"]),
        ("unknown_source_pages.csv", unknown_rows, ["paper_id", "observation_id"]),
        ("v3_table_input_pending.csv", pending, ["paper_id", "region_id", "page", "reason", "disposition"])]:
        write_csv(output / name, rows, fields)
    totals = {key: sum(r[key] for r in reports) for key in reports[0] if key != "paper_id"}
    summary = {"format": pt.VERSION, "papers": len(reports), "model_calls": 0,
        "network_disabled": socket.socket.connect is no_network and socket.create_connection is no_network,
        "source_accuracy_verified": False, "analysis_ready": False, "totals": totals,
        "ocr_pending_by_reason": dict(collections.Counter(p["reason"] for p in pending)),
        "input_files_hashed": len(hashes), "input_files_changed": 0, "duration_seconds": time.perf_counter()-started,
        "coverage_denominator": "existing in-scope (paper,family,physical page,source label,source kind) units; all grades retained",
        "input_length_contract": "Unicode code points and UTF-8 bytes. Common protocols/task footer excluded on both sides. Initial=full native packet+OCR index+integration note; all-tables adds every compact table. No image, output or reasoning token estimate.",
        "limitations": ["Full native packet and image reading plan remain unchanged; OCR is additive, read on demand.",
            "HTML compression is not a measured saving against the native-only v3.1 baseline.",
            "Same-page detection is not exact source identity, completeness or numeric accuracy.",
            "Historical deliveries are not a complete gold standard. Figure/text outcomes are outside the table-overlap denominator.",
            "No scientific pending item is resolved by importing OCR; verify unchanged triage separately.",
            "Reviewed overrides remain document-specific, provenance-bound artifacts, not new generic scientific rules."],
        "per_paper": reports}
    for name, value in (("comparison_summary.json", summary), ("input_hashes.json", hashes)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-dir", type=Path, required=True)
    parser.add_argument("--reference-dir", type=Path, required=True)
    parser.add_argument("--snapshot-dir", type=Path, required=True)
    parser.add_argument("--reviewed-dir", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    socket.socket.connect = no_network
    socket.create_connection = no_network
    summary = run(args.batch_dir, args.reference_dir, args.snapshot_dir, args.output_dir, args.reviewed_dir)
    print(json.dumps({k: summary[k] for k in ("papers", "totals", "model_calls", "input_files_changed")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
