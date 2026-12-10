"""Offline comparison against frozen deliveries, used only as coverage proxies.

Generate source-only suggestions before reading any observation benchmark.
Baseline image pages and outcome-specific text candidates are different objects;
their page overlap is reported, never interpreted as a measured token saving.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import socket
from pathlib import Path

import v3_localize_outcomes as loc
from semantic_packet import build as build_packet
from v3_pipeline import select_image_pages


def read_csv(path):
    import csv
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def pages_from(value, maximum):
    value = value.strip()
    if not re.fullmatch(r"\d+(?:\s*[-–,;/]\s*\d+)*", value):
        return []
    result = set()
    for part in re.split(r"[,;/]", value):
        numbers = [int(x) for x in re.split(r"[-–]", part)]
        if len(numbers) == 2:
            if numbers[0] > numbers[1] or numbers[1] > maximum:
                return []
            result.update(range(numbers[0], numbers[1]+1))
        else:
            result.update(numbers)
    return sorted(result) if all(0 < p <= maximum for p in result) else []


def compare(result, baseline, observations):
    known = collections.defaultdict(list)
    unknown = []
    for row in observations:
        if row.get("v3_scope") != "in_scope":
            continue
        pages = pages_from(row.get("source_pdf_page", ""), len(result["scan_pages"]))
        if not pages:
            unknown.append(row["arm_observation_id"])
        for page in pages:
            known[(row["v3_family"], page, row.get("table_figure_id", ""))].append(row["arm_observation_id"])
    ranks = {(r["family"], r["page"]): r for r in result["page_suggestions"]}
    rows = []
    for (family, page, source), ids in sorted(known.items()):
        candidate = ranks.get((family, page), {})
        combined = bool(candidate)
        rows.append({"paper_id": result["paper_id"], "family": family, "page": page, "existing_source_id": source,
            "observation_ids": ids, "baseline_image_page": page in baseline["image_pages"],
            "abstract_guided_page": combined and candidate["abstract_guided"],
            "front_guided_page": combined and candidate["front_guided"], "full_text_fallback_page": combined,
            "fallback_added_page": combined and not candidate["front_guided"],
            "direct_text_hit": combined and candidate["suggestion_basis"] == "text_hit",
            "possible_continuation_only": combined and candidate["suggestion_basis"] == "possible_page_continuation",
            "candidate_rank": candidate.get("rank", ""), "combined_top3": combined and candidate["rank"] <= 3,
            "combined_top5": combined and candidate["rank"] <= 5,
            "interpretation": "page_overlap_only_not_source_identity_or_correctness"})
    return rows, unknown


def no_network(*args, **kwargs):
    raise RuntimeError("Offline comparison prohibits network/model connections")


def run(batch, reference, output):
    batch, reference, output = Path(batch).resolve(), Path(reference).resolve(), Path(output).resolve()
    if output.is_relative_to(batch) or output.is_relative_to(reference):
        raise ValueError("Output must be outside input and reference trees")
    output.mkdir(parents=True, exist_ok=False)
    folders = sorted(p for p in batch.iterdir() if p.is_dir() and (p / "papers.csv").is_file())
    if not folders:
        raise ValueError("No paper folders found")
    hashes, generated, reports = {}, {}, []
    for folder in folders:
        pdf, pid = loc.paper_input(folder)
        files = [pdf, *folder.glob("*.csv"), *folder.glob("*.json"), *folder.glob("source/text/*.txt"), folder / "source/render_manifest.json"]
        hashes.update({str(p.resolve()): loc.digest(p) for p in files})
        result = loc.localize(pdf, pid)
        loc.write_outputs(result, output / "localization" / pid)
        packet = build_packet(pdf, output / "baseline_packets" / pid, include_uncertainty=True)
        baseline = select_image_pages(packet)
        generated[pid] = (result, baseline)
    # No benchmark file is read until all localization suggestions are frozen.
    all_rows, unknown_rows, coverage_rows = [], [], []
    for pid, (result, baseline) in generated.items():
        benchmark = reference / pid / "v3_observations.csv"
        hashes[str(benchmark)] = loc.digest(benchmark)
        rows, unknown = compare(result, baseline, read_csv(benchmark))
        all_rows.extend(rows)
        unknown_rows.extend({"paper_id": pid, "arm_observation_id": oid} for oid in unknown)
        report = {"paper_id": pid, "pdf_pages": len(result["scan_pages"]), "baseline_image_pages": baseline["image_pages"],
            "abstract_status": result["front_matter"]["abstract"]["status"], "title_status": result["front_matter"]["title"]["status"],
            "keywords_status": result["front_matter"]["keywords"]["status"], "known_source_page_units": len(rows),
            "unknown_source_page_observations": len(unknown),
            "front_guided_family_page_candidates": sum(r["front_guided"] for r in result["page_suggestions"]),
            "combined_family_page_candidates": len(result["page_suggestions"]),
            "textless_pages": result["fallback_review_pages"]}
        report.update({k: sum(r[k] for r in rows) for k in ("baseline_image_page", "abstract_guided_page", "front_guided_page",
                        "full_text_fallback_page", "fallback_added_page", "direct_text_hit", "possible_continuation_only", "combined_top3", "combined_top5")})
        reports.append(report)
        coverage_rows.extend({"paper_id": pid, **r} for r in result["coverage"])
    assert all(loc.digest(p) == h for p, h in hashes.items()), "An input changed during comparison"
    for name, rows, fields in [
        ("known_source_page_comparison.csv", all_rows, list(all_rows[0]) if all_rows else ["paper_id"]),
        ("missed_known_source_pages.csv", [r for r in all_rows if not r["full_text_fallback_page"]], list(all_rows[0]) if all_rows else ["paper_id"]),
        ("unknown_source_pages.csv", unknown_rows, ["paper_id", "arm_observation_id"]),
        ("family_coverage_differences.csv", coverage_rows, list(coverage_rows[0])),
        ("per_paper_comparison.csv", reports, list(reports[0]))]:
        loc.write_csv(output / name, rows, fields)
    totals = {key: sum(r[key] for r in reports) for key in ("pdf_pages", "known_source_page_units", "unknown_source_page_observations",
        "front_guided_family_page_candidates", "combined_family_page_candidates", "baseline_image_page", "abstract_guided_page",
        "front_guided_page", "full_text_fallback_page", "fallback_added_page", "direct_text_hit", "possible_continuation_only", "combined_top3", "combined_top5")}
    summary = {"format": loc.VERSION, "papers": len(reports), "advisory_only": True, "model_calls": 0,
        "network_disabled": socket.socket.connect is no_network and socket.create_connection is no_network,
        "source_accuracy_verified": False, "analysis_ready": False,
        "input_files_hashed": len(hashes), "input_files_changed": 0,
        "scope_grades_values_and_reading_plan_changed": False, "totals": totals,
        "coverage_denominator": "unique existing (paper, family, physical page, source label) references; all existing grades included",
        "limitations": ["Existing deliveries are regression references, not an independently complete gold standard.",
            "A lexical hit on the same page does not prove the cited table or figure was correctly located.",
            "Image-page baseline and lexical page candidates have different meanings; this is no cost estimate.",
            "All PDFs are scanned; no page is removed from the actual extraction or reading plan.",
            "No A/B/C reclassification is performed by localization; use a separate unchanged-triage regression."],
        "per_paper": reports}
    for name, obj in [("comparison_summary.json", summary), ("input_hashes.json", hashes)]:
        (output / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-dir", type=Path, required=True)
    parser.add_argument("--reference-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    socket.socket.connect = no_network
    socket.create_connection = no_network
    summary = run(args.batch_dir, args.reference_dir, args.output_dir)
    print(json.dumps({k: summary[k] for k in ("papers", "totals", "input_files_changed", "model_calls")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
