"""Frozen OCR inputs must not become scientific evidence or compiler values."""
import csv
import json
import socket
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import v3_paddle_tables as pt
import v3_compare_paddle_tables as compare
import v3_pipeline as pipeline


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", compare.no_network)
    monkeypatch.setattr(socket, "create_connection", compare.no_network)
    monkeypatch.setattr(pipeline, "run", compare.no_network)


@pytest.fixture
def source(tmp_path):
    pdfdir = tmp_path / "pdfs"
    pdfdir.mkdir()
    pdf = pdfdir / "A0001-test.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((50, 50), "Table 1. Grain yield (kg/ha)")
        page.insert_text((50, 75), "CT 10 0 NT 12 2 SE")
        doc.new_page(width=600, height=800).insert_text((50, 50), "Methods: four independent blocks.")
        doc.save(pdf)
    snapshot = tmp_path / "snapshot"
    region = snapshot / "A0001/p01_table_01"
    region.mkdir(parents=True)
    html = '<table><tr><th rowspan="2">Crop</th><th colspan="2">Yield</th></tr><tr><td>CT</td><td>NT</td></tr><tr><td>Wheat</td><td>0</td><td>12<sup>*</sup></td></tr><tr><td>SE</td><td></td><td>2</td></tr></table>'
    (region / "raw_table.html").write_text(html, encoding="utf-8")
    target = {"id": "p01_table_01", "pdf_page": 1, "kind": "table", "source_bbox_points": [30, 25, 550, 150],
              "orientation": {"review_required": False, "rotation_clockwise": 0}}
    save(snapshot / "A0001/targets.json", {"paper": "A0001", "source_sha256": pt.digest(pdf), "targets": [target]})
    save(snapshot / "recognition_summary.json", {"tables": [{**target, "paper": "A0001", "status": "success",
         "raw_html_sha256": pt.digest(region / "raw_table.html")}]})
    return pdf, snapshot


def build(source, reviewed=None):
    pdf, snapshot = source
    return pt.build(pdf, "A0001", snapshot, reviewed)


def test_cells_spans_markers_blanks_and_zero_retained(source):
    result = build(source)
    table = result["regions"][0]["tables"][0]
    assert (table["rows"], table["columns"]) == (4, 3)
    assert table["cells"][0]["rowspan"] == 2
    assert table["cells"][1]["colspan"] == 2
    assert [c["text"] for c in table["cells"]][-6:] == ["Wheat", "0", "12^{*}", "SE", "", "2"]
    assert "r0c0=2x1" in result["regions"][0]["compact_text"]
    assert "r0c1=1x2" in result["regions"][0]["compact_text"]
    assert result["regions"][0]["compiler_eligible"] is False
    assert result["summary"]["pending_by_reason"] == {"source_binding_unverified": 1}


@pytest.mark.parametrize("html", ["<table><tr><td>1", "<table></table>", "<table><tr><td rowspan='0'>1</td></tr></table>",
    "<table><tr><td rowspan='3'>1</td></tr></table>", "<table><tr><td><table></table></td></tr></table>",
    "<table><tr><td><img src='x'></td></tr></table>"])
def test_invalid_html_rejected(html):
    with pytest.raises(ValueError):
        pt.parse_tables(html)


def test_subscript_caption_and_entities_kept():
    tables = pt.parse_tables('<table><caption>CO<sub>2</sub> &amp; water</caption><tr><td>ha<sup>-1</sup></td><td>x<sub>2</sub><br>SD &lt; 1</td></tr></table>')
    assert tables[0]["caption"] == "CO_{2} & water"
    assert [c["text"] for c in tables[0]["cells"]] == ["ha^{-1}", "x_{2}\nSD < 1"]


def test_multiple_tables_kept():
    assert len(pt.parse_tables('<table><tr><td>1</td></tr></table>' * 2)) == 2


def test_outside_footnote_preserved_in_compact_text():
    tables = pt.parse_tables('<table><tr><td>0</td></tr></table><p>SD in kg ha<sup>-1</sup>; n=4</p>')
    assert tables[0]["outside_table_text"] == "SD in kg ha^{-1}; n=4"
    assert "SD in kg ha^{-1}; n=4" in pt.compact("test", 1, tables)


@pytest.mark.parametrize("which", ["pdf", "paper", "page", "bbox", "raw_hash", "duplicate"])
def test_invalid_provenance_fails_closed(source, which):
    pdf, snapshot = source
    target_path = snapshot / "A0001/targets.json"
    targets = pt.read_json(target_path)
    if which == "pdf": targets["source_sha256"] = "0" * 64
    if which == "paper": targets["paper"] = "A9999"
    if which == "page": targets["targets"][0]["pdf_page"] = 9
    if which == "bbox": targets["targets"][0]["source_bbox_points"] = [0, 0, 999, 999]
    if which == "duplicate": targets["targets"] *= 2
    if which == "raw_hash": (snapshot / "A0001/p01_table_01/raw_table.html").write_text("changed", encoding="utf-8")
    save(target_path, targets)
    with pytest.raises(ValueError): build(source)


@pytest.mark.parametrize("which", ["missing", "failed", "malformed"])
def test_failed_region_keeps_native_fallback(source, which):
    _, snapshot = source
    path = snapshot / "A0001/p01_table_01/raw_table.html"
    record = pt.read_json(snapshot / "recognition_summary.json")
    if which == "missing": path.unlink()
    if which == "failed": record["tables"][0]["status"] = "failed"
    if which == "malformed":
        path.write_text("<table><tr><td>bad", encoding="utf-8")
        record["tables"][0]["raw_html_sha256"] = pt.digest(path)
    save(snapshot / "recognition_summary.json", record)
    result = build(source)
    assert result["summary"]["fallback_regions"] == 1
    assert result["all_native_pages_retained"]
    assert "native_fallback_required" in result["regions"][0]["pending_reasons"]


def test_charts_not_imported_and_empty_detection_not_absence(source):
    _, snapshot = source
    targets = pt.read_json(snapshot / "A0001/targets.json")
    targets["targets"][0]["kind"] = "chart"
    save(snapshot / "A0001/targets.json", targets)
    result = build(source)
    assert result["regions"] == [] and len(result["skipped_non_table_regions"]) == 1
    assert "not evidence of table absence" in pt.index_text(result)


def overlay(source, tmp_path):
    pdf, snapshot = source
    root = tmp_path / "reviewed"
    folder = root / "A0001/p01_table_01"
    folder.mkdir(parents=True)
    html = (snapshot / "A0001/p01_table_01/raw_table.html").read_text(encoding="utf-8")
    (folder / "selected_raw_table.html").write_text(html, encoding="utf-8")
    (folder / "corrected_table.html").write_text(html, encoding="utf-8")
    sha = pt.digest(folder / "corrected_table.html")
    save(root / "manifest.json", [{"paper": "A0001", "region": "p01_table_01", "pdf_page": 1,
         "source_pdf_sha256": pt.digest(pdf), "selected_raw_sha256": sha, "corrected_sha256": sha}])
    for name in ("typography", "content", "structure"):
        save(folder / (name + "_audit.json"), {"raw_html_sha256": sha, "output_html_sha256": sha,
             "source_sha256": pt.digest(pdf), "pdf_page": 1, "review_required_cells": 0})
    return root


def test_reviewed_artifacts_frozen_without_promoting_accuracy(source, tmp_path):
    reviewed = overlay(source, tmp_path)
    result = build(source, reviewed)
    assert result["regions"][0]["selection"] == "reviewed_snapshot"
    assert not result["source_accuracy_verified"] and not result["analysis_ready"]
    out = tmp_path / "out"
    pt.write_outputs(result, out)
    assert (out / "p01_table_01.raw.html").is_file()
    assert (out / "p01_table_01.selected.html").is_file()
    assert all(pt.digest(p) == h for p, h in result["input_hashes"].items())
    with pytest.raises(FileExistsError): pt.write_outputs(result, out)
    with pytest.raises(ValueError): pt.write_outputs(result, reviewed / "new")


@pytest.mark.parametrize("which", ["chain", "source", "final", "duplicate", "foreign_region"])
def test_reviewed_corruption_is_not_silently_accepted(source, tmp_path, which):
    reviewed = overlay(source, tmp_path)
    path = reviewed / "manifest.json"
    manifest = pt.read_json(path)
    if which == "source": manifest[0]["source_pdf_sha256"] = "bad"
    if which == "final": manifest[0]["corrected_sha256"] = "bad"
    if which == "duplicate": manifest *= 2
    if which == "foreign_region": manifest[0]["region"] = "missing"
    save(path, manifest)
    if which == "chain":
        audit = reviewed / "A0001/p01_table_01/content_audit.json"
        obj = pt.read_json(audit)
        obj["raw_html_sha256"] = "bad"
        save(audit, obj)
    with pytest.raises(ValueError): build(source, reviewed)


def test_same_page_overlap_is_not_exact_source_coverage(source):
    result = build(source)
    observations = [{"v3_scope": "in_scope", "source_pdf_page": page, "v3_family": "Yield",
        "table_figure_id": label, "data_location_type": kind, "arm_observation_id": str(i)}
        for i, (page, label, kind) in enumerate([("1", "Table 9", "table"), ("1", "Fig 1", "figure"), ("2", "Table 2", "table"), ("unknown", "Table 3", "table")])]
    rows, unknown = compare.coverage(result, {"image_pages": [1]}, observations)
    assert sum(r["table_candidate_same_page"] for r in rows) == 1
    assert unknown == ["3"]
    assert all(not r["source_identity_verified"] and r["native_reading_retained"] for r in rows)


def test_input_metrics_show_additive_overhead_not_token_claim(source):
    result = build(source)
    metric = compare.input_lengths("全文", result)
    assert metric["native_source_packet_chars"] == 2 and metric["native_source_packet_utf8_bytes"] == 6
    assert metric["initial_added_chars"] > 0 and metric["all_tables_added_chars"] > metric["initial_added_chars"]
    assert not any("tokens" in key for key in metric)


def test_real_prepare_default_unchanged_optional_sidecar_hashed(source, tmp_path):
    pdf, snapshot = source
    baseline = pipeline.prepare(pdf.parent, tmp_path / "baseline", ["A0001"])
    added = pipeline.prepare(pdf.parent, tmp_path / "added", ["A0001"], paddle_tables=snapshot)
    a, b = baseline / "A0001", added / "A0001"
    record = pt.read_json(added / "batch_preparation.json")["papers"][0]
    assert not (a / "semantic_input/paddle_tables").exists()
    assert (a / "semantic_input/source_packet.txt").read_bytes() == (b / "semantic_input/source_packet.txt").read_bytes()
    assert pt.read_json(a / "semantic_input/page_plan.json") == pt.read_json(b / "semantic_input/page_plan.json")
    assert pt.read_json(a / "semantic_input/source_lines.json")["rows"] == pt.read_json(b / "semantic_input/source_lines.json")["rows"]
    assert "paddle_tables/index.txt" in record["semantic_input_hashes"]
    pipeline.verify(record, b)
    (b / "semantic_input/paddle_tables/p01_table_01.txt").write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="Frozen semantic input changed"):
        pipeline.verify(record, b)


def test_reviewed_flag_requires_original_snapshot(tmp_path):
    with pytest.raises(ValueError):
        pipeline.prepare(None, tmp_path / "out", [], paddle_reviewed=tmp_path)


def test_compare_freezes_before_reference_and_keeps_inputs(source, tmp_path, monkeypatch):
    pdf, snapshot = source
    paper = tmp_path / "batch/A0001"
    save(paper / "source/render_manifest.json", {"pdf": str(pdf), "pdf_sha256": pt.digest(pdf)})
    (paper / "papers.csv").write_text("paper_id,source_pdf_sha256\nA0001," + pt.digest(pdf) + "\n", encoding="utf-8")
    reference = tmp_path / "reference/A0001"
    reference.mkdir(parents=True)
    (reference / "v3_observations.csv").write_text("v3_scope,source_pdf_page,v3_family,table_figure_id,data_location_type,arm_observation_id\nin_scope,1,Yield,Table 1,table,O1\n", encoding="utf-8")
    (reference / "pending_human_review.csv").write_text("reason\nuncertain_n\n", encoding="utf-8")
    out = tmp_path / "compare"
    old_reader = compare.read_csv
    def read(path):
        assert (out / "papers/A0001/semantic_input/paddle_tables/manifest.json").is_file()
        return old_reader(path)
    monkeypatch.setattr(compare, "read_csv", read)
    summary = compare.run(paper.parent, reference.parent, snapshot, out)
    assert summary["network_disabled"] and summary["input_files_changed"] == 0
    assert summary["totals"]["scientific_pending_cleared_by_ocr"] == 0
    assert summary["totals"]["existing_scientific_pending_groups"] == 1
    assert summary["totals"]["known_table_units_with_candidate_on_page"] == 1
    with pytest.raises(FileExistsError): compare.run(paper.parent, reference.parent, snapshot, out)


@pytest.mark.parametrize("value", ["../x", "a/b", "a\\b", "", "a:foo"])
def test_unsafe_identifiers_rejected(value):
    with pytest.raises(ValueError): pt.safe_id(value)
