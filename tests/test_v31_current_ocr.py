"""Current OCR reuse: real route wiring, immutable identity, bounded fallbacks."""
import json
from pathlib import Path
import socket
import sys

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import v3_import_current_ocr as imp
import v3_pipeline as pipeline
import external_table_sources as ext

HTML = b'<table><tr><th rowspan="2">Crop</th><th colspan="2">Yield</th></tr><tr><th>Mean</th><th>SE</th></tr><tr><td>Wheat</td><td>12<sup>a</sup></td><td>0</td></tr></table>'


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("No network/model calls in OCR import")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(pipeline, "run", blocked)


@pytest.fixture
def catalog(tmp_path):
    def create(node="cloud", tables=1):
        root = tmp_path / "catalog"
        original, code = "Soriginal", "Ssource"
        base = root / "papers" / original
        result = base / "figures_tables"
        result.mkdir(parents=True)
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Table 1. Wheat yield. 12 0")
        doc.save(base / "source.pdf")
        doc.close()
        pdfsha = imp.hashlib.sha256((base / "source.pdf").read_bytes()).hexdigest()
        row = {"paper_id": original, "code": code, "sha256": pdfsha, "pages": 1, "node": node,
               "directory": f"papers/{original}", "result": f"papers/{original}/figures_tables", "tables": tables}
        save(root / "paper_catalog.json", [row])
        save(base / "identity.json", row)
        early = node.startswith("early295_")
        targets, records, htmls = [], [], []
        for i in range(tables):
            rid = f"p01_table_{i+1:02d}"
            target = {"kind": "table", "pdf_page": 1}
            if early:
                target.update(region=rid, id=pdfsha[:14]+"_"+rid, code=code, source_sha256=pdfsha, bbox=[1, 1, 200, 200])
                folder = result / "regions" / rid / "v190"
                rp, hp = folder / "receipt.json", folder / "candidate.html"
                record = {"id": target["id"], "code": code}
            else:
                target.update(id=rid, source_bbox_points=[1, 1, 200, 200])
                folder = result / rid
                rp, hp = folder / "record.json", folder / "candidate_table.html"
                record = {"paper_id": original, "paper": code, "region": rid, "pdf_page": 1, "source_bbox_points": [1, 1, 200, 200], "review_required": True}
            record.update(source_sha256=pdfsha, candidate_sha256=imp.hashlib.sha256(HTML).hexdigest())
            save(rp, record)
            hp.write_bytes(HTML)
            targets.append(target)
            records.append(rp)
            htmls.append(hp)
        tp = base / "provenance/regions_original.json" if early else result / "targets.json"
        save(tp, targets if early else {"paper": code, "source_sha256": pdfsha, "targets": targets})
        manifest = tmp_path / "manifest.json"
        save(manifest, {"records": [{"paper_id": original, "extraction_id": "A0001", "sha256": pdfsha}]})
        return root, manifest, {"row": row, "base": base, "targets": tp, "records": records, "htmls": htmls}
    return create


@pytest.mark.parametrize("node", ["cloud", "mac", "local", "early295_prior95", "early295_mac100", "early295_local100"])
def test_all_source_layouts_keep_current_candidate_and_raw_cells(catalog, tmp_path, node):
    root, manifest, info = catalog(node)
    # An older output is deliberately different and must never replace v1.9.
    (info["htmls"][0].parent / "raw_table.html").write_bytes(b"old output")
    out = tmp_path / "out"
    result = imp.import_results(root, manifest, out, True)
    assert result["totals"]["accepted_regions"] == 1
    assert result["totals"]["fallback_regions"] == 0
    assert result["model_calls"] == result["ocr_inference_calls"] == 0
    packet = ext.read_package(out / "external_packages/A0001/external_tables.json", "A0001", info["row"]["sha256"], 1)
    assert (out / "external_packages/A0001/p01_table_01.html").read_bytes() == HTML
    cells = packet["rows"]["xt_p01_table_01_t000_r0002"]["cells"]
    assert [c["verbatim_raw"] for c in cells] == ["Wheat", "12^{a}", "0"]
    assert [c["raw"] for c in cells] == ["Wheat", "12a", "0"]
    assert packet["rows"]["xt_p01_table_01_t000_r0000"]["cells"][2]["slot_status"] == "span_covered"
    if not node.startswith("early"):
        data = load(out / "external_packages/A0001/p01_table_01.json")
        assert data["upstream_provenance"]["record"]["review_required"] is True
    hashes = load(out / "input_hashes.json")
    assert all(imp.hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in hashes.items())


def test_actual_pipeline_uses_packages_and_keeps_native_route(catalog, tmp_path):
    root, manifest, info = catalog()
    batch = pipeline.prepare_current_ocr(root, manifest, tmp_path / "integrated", accept_user_ready=True)
    record = load(batch / "batch_preparation.json")
    entry = record["papers"][0]
    pipeline.verify(entry, batch / "A0001")
    assert record["current_ocr_input"]["totals"]["accepted_regions"] == 1
    packet = ext.load_packet(batch / "A0001", {"external_table_package_sha256": entry["external_table_input"]["package_sha256"]})
    assert "xt_p01_table_01_t000_r0002" in packet["rows"]
    assert "不要从 PDF、原生数字行或页图重新转录" in (batch / "A0001/task_prompt.md").read_text(encoding="utf-8")
    native = pipeline.prepare(tmp_path / "integrated/ocr_import/pdfs", tmp_path / "native", ["A0001"])
    for name in ("source_packet.txt", "page_plan.json"):
        assert (batch / "A0001/semantic_input" / name).read_bytes() == (native / "A0001/semantic_input" / name).read_bytes()
    a = load(batch / "A0001/semantic_input/source_lines.json")
    b = load(native / "A0001/semantic_input/source_lines.json")
    # Independent PDF parsing records different elapsed durations, not source changes.
    a.pop("duration_seconds", None)
    b.pop("duration_seconds", None)
    assert a == b
    assert not list(batch.rglob("invocation.json"))


@pytest.mark.parametrize("damage", ["html_missing", "record_missing", "html_hash", "broken_html", "incomplete_grid", "pdf_identity", "region_identity", "page", "bbox"])
def test_bad_region_falls_back_without_losing_good_region(catalog, tmp_path, damage):
    root, manifest, info = catalog(tables=2)
    hp, rp = info["htmls"][0], info["records"][0]
    record = load(rp)
    if damage == "html_missing": hp.unlink()
    elif damage == "record_missing": rp.unlink()
    elif damage == "html_hash": hp.write_bytes(b"changed")
    elif damage in {"broken_html", "incomplete_grid"}:
        body = b"<table><tr><td>bad" if damage == "broken_html" else b"<table><tr><td>1</td><td>2</td></tr><tr><td>3</td></tr></table>"
        hp.write_bytes(body)
        record["candidate_sha256"] = imp.hashlib.sha256(body).hexdigest()
    elif damage == "pdf_identity": record["source_sha256"] = "0" * 64
    elif damage == "region_identity": record["region"] = "p01_table_02"
    elif damage == "page": record["pdf_page"] = 2
    elif damage == "bbox": record["source_bbox_points"] = [2, 2, 200, 200]
    if damage != "record_missing": save(rp, record)
    result = imp.import_results(root, manifest, tmp_path / "out", True)
    assert result["totals"]["accepted_regions"] == 1
    assert result["totals"]["fallback_regions"] == 1
    assert result["papers"][0]["fallback"][0]["region_id"] == "p01_table_01"
    assert result["papers"][0]["fallback"][0]["reason"]


@pytest.mark.parametrize("damage", ["manifest_hash", "catalog_identity", "target_identity", "duplicate_target", "table_count", "directory_escape"])
def test_paper_identity_and_inventory_failures_stop(catalog, tmp_path, damage):
    root, manifest, info = catalog()
    if damage == "manifest_hash":
        data = load(manifest); data["records"][0]["sha256"] = "0" * 64; save(manifest, data)
    elif damage == "catalog_identity":
        data = load(info["base"] / "identity.json"); data["sha256"] = "0" * 64; save(info["base"] / "identity.json", data)
    elif damage in {"target_identity", "duplicate_target", "table_count"}:
        data = load(info["targets"])
        if damage == "target_identity": data["source_sha256"] = "0" * 64
        elif damage == "duplicate_target": data["targets"].append(data["targets"][0])
        else: data["targets"] = []
        save(info["targets"], data)
    else:
        data = load(root / "paper_catalog.json"); data[0]["directory"] = "../outside"; save(root / "paper_catalog.json", data)
    with pytest.raises(ValueError): imp.import_results(root, manifest, tmp_path / "out", True)
    assert not (tmp_path / "out/import_summary.json").exists()


@pytest.mark.parametrize("damage", ["empty", "duplicate_alias", "duplicate_original", "duplicate_catalog", "missing", "bad_alias", "unknown_selection"])
def test_explicit_unique_selection_required(catalog, tmp_path, damage):
    root, manifest, info = catalog()
    data = load(manifest)
    selection = ()
    if damage == "empty": data["records"] = []
    elif damage == "duplicate_alias": data["records"].append({**data["records"][0], "paper_id": "Sanother"})
    elif damage == "duplicate_original": data["records"].append({**data["records"][0], "extraction_id": "A0002"})
    elif damage == "duplicate_catalog": save(root / "paper_catalog.json", [info["row"], info["row"]])
    elif damage == "missing": data["records"][0]["paper_id"] = "Smissing"
    elif damage == "bad_alias": data["records"][0]["extraction_id"] = "Ssource"
    else: selection = ["A0002"]
    save(manifest, data)
    with pytest.raises(ValueError): imp.import_results(root, manifest, tmp_path / "out", True, selection)
    assert not (tmp_path / "out").exists()


def test_selection_limits_work_to_requested_papers(catalog, tmp_path):
    root, manifest, info = catalog()
    data = load(manifest)
    data["records"].append({"paper_id": "Snot_in_catalog", "extraction_id": "A0002", "sha256": "0" * 64})
    save(manifest, data)
    result = imp.import_results(root, manifest, tmp_path / "out", True, ["A0001"])
    assert result["selected_extraction_ids"] == ["A0001"]
    assert result["totals"]["papers"] == 1


def test_zero_tables_retained_without_claiming_table_absence(catalog, tmp_path):
    root, manifest, info = catalog(tables=0)
    result = imp.import_results(root, manifest, tmp_path / "out", True)
    assert result["totals"]["table_regions"] == 0
    assert result["source_accuracy_verified"] is False
    assert (tmp_path / "out/external_packages/A0001/external_tables.json").exists()


def test_acceptance_output_and_source_protection(catalog, tmp_path):
    root, manifest, info = catalog()
    with pytest.raises(ValueError, match="acceptance"):
        imp.import_results(root, manifest, tmp_path / "out")
    with pytest.raises(ValueError, match="outside"):
        imp.import_results(root, manifest, root / "output", True)
    out = tmp_path / "out"; out.mkdir(); keep = out / "keep.txt"; keep.write_text("keep")
    with pytest.raises(FileExistsError): imp.import_results(root, manifest, out, True)
    with pytest.raises(FileExistsError): pipeline.prepare_current_ocr(root, manifest, out, accept_user_ready=True)
    assert keep.read_text() == "keep"


@pytest.mark.parametrize("args", [
    ["--ocr-results", "root"],
    ["--paper-manifest", "manifest"],
    ["--accept-user-ready"],
    ["--ocr-results", "root", "--pdf-dir", "pdfs"],
    ["--ocr-results", "root", "--external-tables", "packages"],
    ["--ocr-results", "root", "--prepared-dir", "prepared"],
])
def test_cli_rejects_incomplete_or_conflicting_routes(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["v3_pipeline.py", *args])
    with pytest.raises(SystemExit) as exc: pipeline.main()
    assert exc.value.code == 2


def test_cli_current_route_prepares_without_execute(catalog, tmp_path, monkeypatch, capsys):
    root, manifest, info = catalog()
    monkeypatch.setattr(sys, "argv", ["v3_pipeline.py", "--ocr-results", str(root), "--paper-manifest", str(manifest), "--output-dir", str(tmp_path / "integrated"), "--accept-user-ready"])
    pipeline.main()
    output = capsys.readouterr().out
    assert '"accepted_regions": 1' in output
    assert (tmp_path / "integrated/batch/batch_preparation.json").exists()
