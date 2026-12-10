"""External-source compiler parity, no rereview, and region-scoped fallback."""
import copy
import csv
import json
import socket
from pathlib import Path

import pytest

from test_semantic_v284 import fixture
from test_shared_v286 import extended
from test_v31_paddle_tables import source as paddle_source
import external_table_sources as ext
import v3_paddle_tables as pt
import v3_pipeline as pipeline
from compile_semantics import materialize, CORE, header
from shared_materialize import build, expand_statistics, apply_review
from shared_evidence import fingerprint
from numeric_contract import validate_numeric_contract


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise RuntimeError("No model or network calls in external-source tests")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(pipeline, "run", blocked)


def package_for(paper, rows, name="region", kind="table"):
    packet = pt.read_json(paper / "semantic_input/source_lines.json")
    pid = pt.read_json(paper / "task_paths.json")["paper_id"]
    root = paper / "supplied_package"
    root.mkdir(exist_ok=True)
    html = "<table>" + "".join("<tr>" + "".join("<td>" + str(c) + "</td>" for c in row) + "</tr>" for row in rows) + "</table>"
    (root / (name + ".html")).write_text(html, encoding="utf-8")
    save(root / (name + ".json"), {"region_id": name, "tables": pt.parse_tables(html)})
    region = {"region_id": name, "kind": kind, "page": 1, "source_bbox_points": [1, 1, 200, 300], "status": "accepted",
        "data_file": name + ".json", "data_sha256": pt.digest(root / (name + ".json")),
        "html_file": name + ".html", "html_sha256": pt.digest(root / (name + ".html"))}
    package = {"format": ext.FORMAT, "paper_id": pid, "pdf_sha256": packet["pdf_sha256"], "pdf_pages": packet["pages"],
        "acceptance": {"asserted_by": "user", "scope": "table_transcription_and_layout", "status": "ready_for_reuse", "repeat_visual_review_required": False},
        "regions": [region]}
    path = root / ext.PACKAGE_NAME
    save(path, package)
    return path


def attach_plan(paper, plan, package):
    packet = pt.read_json(paper / "semantic_input/source_lines.json")
    report = ext.attach(paper, package, plan["paper_id"], packet)
    plan["external_table_package_sha256"] = report["package_sha256"]
    for i, row in enumerate(plan["table_groups"][0]["rows"]):
        row["line"] = f"xt_region_t000_r{i:04d}"
    return report


def test_compiler_reads_external_values_and_preserves_native_inputs(tmp_path):
    paper, plan_path, plan = fixture(tmp_path)
    materialize(paper, plan_path, paper / "baseline")
    native = paper / "semantic_input/source_lines.json"
    before = native.read_bytes()
    package = package_for(paper, [["0"], ["12.5"], ["8"]])
    attach_plan(paper, plan, package)
    save(plan_path, plan)
    result = materialize(paper, plan_path, paper / "external")
    old, new = read_csv(paper / "baseline/arm_observations.csv"), read_csv(paper / "external/arm_observations.csv")
    for a, b in zip(old, new):
        for key in ("mean_value", "value_raw", "n", "unit_reported", "soil_depth_top_cm", "soil_depth_bottom_cm", "arm_id"):
            assert a[key] == b[key]
    bindings = pt.read_json(paper / "external/external_table_source_bindings.json")
    assert len(bindings["bindings"]) == 3
    assert not bindings["repeat_visual_review_performed"] and not bindings["scientific_semantics_and_grades_approved_by_import"]
    assert bindings["bindings"][0]["source_cell"]["bbox_scope"] == "table_region_not_cell"
    assert native.read_bytes() == before
    assert not result["analysis_ready"] and not result["source_accuracy_verified"]
    assert all("no repeated table-image inspection" in r["notes"] for r in read_csv(paper / "external/visual_page_review.csv"))
    for table in CORE:
        with (paper / "external" / (table + ".csv")).open(encoding="utf-8") as stream:
            assert next(csv.reader(stream)) == header(table)


@pytest.mark.parametrize("layout", ["same_cell", "column", "row"])
@pytest.mark.parametrize("kind", ["SD", "SE", "SEM"])
def test_external_sd_se_roundtrip_and_zero(layout, kind, tmp_path):
    paper, plan_path, plan = fixture(tmp_path)
    means, errors = ["0", "12.5", "8"], ["0", "0.2", "0.3"]
    if layout == "same_cell": rows = [[v + " ± " + e] for v, e in zip(means, errors)] + [[kind]]
    elif layout == "column": rows = [[v, e] for v, e in zip(means, errors)] + [[kind, ""]]
    else: rows = [[v] for v in means + errors + [kind]]
    package = package_for(paper, rows)
    attach_plan(paper, plan, package)
    plan["uncertainty_policy"] = "source_linked_sd_se"
    header_row = 6 if layout == "row" else 3
    proof = {"page": 1, "locator": "External header", "quote": kind, "exact_quote": True,
        "external_source": {"package_sha256": plan["external_table_package_sha256"], "line": f"xt_region_t000_r{header_row:04d}", "index": 0}}
    for i, row in enumerate(plan["table_groups"][0]["rows"]):
        binding = {"mode": "same_cell", "type": kind, "unit": "kg N/ha", "evidence": proof}
        if layout != "same_cell":
            binding.update(mode="separate_cell", line=row["line"] if layout == "column" else f"xt_region_t000_r{i+3:04d}", index=1 if layout == "column" else 0)
        row["uncertainty"] = binding
    save(plan_path, plan)
    materialize(paper, plan_path, paper / "out")
    rows = read_csv(paper / "out/arm_observations.csv")
    ev = read_csv(paper / "out/observation_evidence.csv")
    ledger = read_csv(paper / "out/source_result_ledger.csv")
    assert [r["mean_value"] for r in rows] == means
    assert [r["uncertainty_value"] for r in rows] == errors
    for r, e, l in zip(rows, ev, ledger):
        report = validate_numeric_contract(r, e, l)
        assert not report["errors"] and not report["blockers"], report
    assert all(b["external_table_package_sha256"] == plan["external_table_package_sha256"] for b in pt.read_json(paper / "out/uncertainty_source_bindings.json"))


@pytest.mark.parametrize("damage", ["type", "unit", "negative", "unbound", "fake_value", "quote", "wrong_page", "wrong_hash"])
def test_external_source_acceptance_does_not_remove_uncertainty_rules(tmp_path, damage):
    paper, plan_path, plan = fixture(tmp_path)
    package = package_for(paper, [["0", "-1" if damage == "negative" else "0.2"], ["12.5", "0.2"], ["8", "0.2"], ["SD", ""]])
    attach_plan(paper, plan, package)
    plan["uncertainty_policy"] = "source_linked_sd_se"
    proof = {"page": 1, "locator": "Header", "quote": "wrong" if damage == "quote" else "SD",
        "external_source": {"package_sha256": plan["external_table_package_sha256"], "line": "xt_region_t000_r0003", "index": 0}}
    if damage == "wrong_page": proof["page"] = 2
    if damage == "wrong_hash": proof["external_source"]["package_sha256"] = "bad"
    for row in plan["table_groups"][0]["rows"]:
        row["uncertainty"] = {"mode": "separate_cell", "type": "LSD" if damage == "type" else "SD",
            "unit": "g/ha" if damage == "unit" else "kg N/ha", "line": row["line"], "index": 1, "evidence": proof}
        if damage == "fake_value": row["uncertainty"]["value"] = 0.2
        if damage == "unbound": row.pop("uncertainty")
    save(plan_path, plan)
    with pytest.raises((ValueError, KeyError)):
        materialize(paper, plan_path, paper / "out")
    assert not (paper / "out").exists()


@pytest.mark.parametrize("raw", ["10^{2}", "10-12", "<5", "10 ± 0.2", "", "ns", "3,5", "NaN", "about 4"])
def test_unsupported_or_nonmean_cell_not_forced_into_mean(tmp_path, raw):
    paper, plan_path, plan = fixture(tmp_path)
    package = package_for(paper, [[raw], ["12.5"], ["8"]])
    attach_plan(paper, plan, package)
    save(plan_path, plan)
    with pytest.raises(ValueError): materialize(paper, plan_path, paper / "out")


@pytest.mark.parametrize("raw,expected", [("$ 10^{{a}} $", "10a"), (r"$ 10 \pm 0.2 $", "10 ± 0.2"),
    ("10^{2}", "10^{2}"), (r"$ \mathrm{ns} $", "ns"), ("12•", "12•"), ("0", "0")])
def test_notation_decoding_preserves_exponents_and_markers(raw, expected):
    assert ext.typography(raw) == expected


def test_external_statistics_and_full_shared_build(tmp_path):
    paper, plan_path, plan, _ = extended(tmp_path)
    package = package_for(paper, [["0"], ["12.5"], ["8"], ["0.8•"], ["LSD"]])
    attach_plan(paper, plan, package)
    plan["glyph_overrides"] = []
    plan["statistics_groups"][0]["rows"] = [{"line": "xt_region_t000_r0003"}]
    proof = {"page": 1, "locator": "Accepted statistic header", "quote": "LSD", "exact_quote": True,
        "external_source": {"package_sha256": plan["external_table_package_sha256"], "line": "xt_region_t000_r0004", "index": 0}}
    plan["statistics_groups"][0]["evidence"] = proof
    save(plan_path, plan)
    result = build(paper, plan_path, paper / "out")
    assert result["shared_extension"]["statistics"] == 1
    assert read_csv(paper / "out/table_comparison_statistics.csv")[0]["raw"] == "0.8•"
    assert not result["shared_extension"]["source_review_coverage"]["source_review_declared_complete"]
    assert all(r["source_cell"]["origin"] == "external_table" for r in pt.read_json(paper / "out/semantic_record_bindings.json"))


@pytest.mark.parametrize("damage", ["hash", "paper", "pdf", "acceptance", "format"])
def test_package_identity_cannot_be_bypassed(tmp_path, damage):
    paper, plan_path, plan = fixture(tmp_path)
    package = package_for(paper, [["0"], ["12.5"], ["8"]])
    if damage != "hash":
        obj = pt.read_json(package)
        if damage == "paper": obj["paper_id"] = "A0000"
        if damage == "pdf": obj["pdf_sha256"] = "bad"
        if damage == "acceptance": obj["acceptance"]["asserted_by"] = "ocr_confidence"
        if damage == "format": obj["format"] = "unknown"
        save(package, obj)
        with pytest.raises(ValueError): attach_plan(paper, plan, package)
    else:
        attach_plan(paper, plan, package)
        plan["external_table_package_sha256"] = "bad"
        save(plan_path, plan)
        with pytest.raises(ValueError): materialize(paper, plan_path, paper / "out")


@pytest.mark.parametrize("damage", ["missing", "corrupt", "coordinates", "kind", "excluded"])
def test_failed_region_uses_native_fallback(tmp_path, damage):
    paper, plan_path, plan = fixture(tmp_path)
    package = package_for(paper, [["0"], ["12.5"], ["8"]])
    obj = pt.read_json(package)
    if damage == "missing": (package.parent / "region.json").unlink()
    if damage == "corrupt": (package.parent / "region.json").write_text("corrupt", encoding="utf-8")
    if damage == "coordinates": obj["regions"][0]["page"] = 5
    if damage == "kind": obj["regions"][0]["kind"] = "chart"
    if damage == "excluded": obj["regions"][0].update(status="native_fallback", reason="user_excluded")
    save(package, obj)
    packet = pt.read_json(paper / "semantic_input/source_lines.json")
    report = ext.attach(paper, package, "A9999", packet)
    assert report["accepted_regions"] == 0 and report["fallback_regions"] == 1
    plan["external_table_package_sha256"] = report["package_sha256"]
    save(plan_path, plan)
    materialize(paper, plan_path, paper / "out")
    assert [r["mean_value"] for r in read_csv(paper / "out/arm_observations.csv")] == ["0", "12.5", "8"]


def test_no_external_hash_means_native_only_and_no_sidecar(tmp_path):
    paper, plan_path, plan = fixture(tmp_path)
    materialize(paper, plan_path, paper / "out")
    assert not (paper / "out/external_table_source_bindings.json").exists()


def test_native_and_external_same_table_not_double_counted(tmp_path):
    paper, plan_path, plan = fixture(tmp_path)
    package = package_for(paper, [["0"], ["12.5"], ["8"]])
    attach_plan(paper, plan, package)
    plan["table_groups"][0]["rows"][1]["line"] = "p001r001"
    save(plan_path, plan)
    with pytest.raises(ValueError, match="one source provider"):
        materialize(paper, plan_path, paper / "out")


def test_source_package_hash_protected_from_patch(tmp_path):
    paper, _, plan = fixture(tmp_path)
    plan["external_table_package_sha256"] = "first"
    review = {"input_plan_sha256": fingerprint(plan), "patches": [{"path": "/external_table_package_sha256", "op": "replace", "old_value": "first", "value": "second", "reason": "change"}]}
    with pytest.raises(ValueError, match="Protected"):
        apply_review(plan, review, paper)


def test_export_and_real_prepare_reuse_without_repeat_review(paddle_source, tmp_path):
    pdf, snapshot = paddle_source
    result = pt.build(pdf, "A0001", snapshot)
    frozen = tmp_path / "frozen"
    pt.write_outputs(result, frozen)
    package_root = tmp_path / "packages"
    with pytest.raises(ValueError, match="user-ready"):
        ext.export_package(frozen, package_root / "A0001")
    ext.export_package(frozen, package_root / "A0001", True)
    old = pipeline.prepare(pdf.parent, tmp_path / "native", ["A0001"])
    new = pipeline.prepare(pdf.parent, tmp_path / "external", ["A0001"], external_tables=package_root)
    record = pt.read_json(new / "batch_preparation.json")["papers"][0]
    pipeline.verify(record, new / "A0001")
    prompt = (new / "A0001/task_prompt.md").read_text(encoding="utf-8")
    assert "已接受区域不再重复识别或复核" in prompt
    assert "external_table_package_sha256" in prompt
    assert "不要从 PDF、原生数字行或页图重新转录" in prompt
    patch_path = pipeline.patch_prompt(new / "A0001", {"triggers": []}, {}, {})
    patch_prompt = patch_path.read_text(encoding="utf-8")
    assert "已接受区域不再重复识别或复核" in patch_prompt
    assert "不要修改原计划或外部来源包" in patch_prompt
    assert "在 extraction_plan.json 中增加" not in patch_prompt
    assert record["external_table_input"]["accepted_regions"] == 1
    assert (old / "A0001/semantic_input/source_packet.txt").read_bytes() == (new / "A0001/semantic_input/source_packet.txt").read_bytes()
    assert pt.read_json(old / "A0001/semantic_input/page_plan.json") == pt.read_json(new / "A0001/semantic_input/page_plan.json")
    with pytest.raises(FileExistsError): ext.export_package(frozen, package_root / "A0001", True)


def test_missing_package_keeps_native_preparation(paddle_source, tmp_path):
    pdf, _ = paddle_source
    new = pipeline.prepare(pdf.parent, tmp_path / "new", ["A0001"], external_tables=tmp_path / "missing")
    record = pt.read_json(new / "batch_preparation.json")["papers"][0]
    assert record["external_table_input"]["accepted_regions"] == 0
    assert "external_table_package_sha256" not in (new / "A0001/task_prompt.md").read_text(encoding="utf-8")
    pipeline.verify(record, new / "A0001")


def test_bad_region_does_not_discard_good_regions(tmp_path):
    paper, _, _ = fixture(tmp_path)
    package = package_for(paper, [["0"], ["12.5"], ["8"]])
    obj = pt.read_json(package)
    broken = {**obj["regions"][0], "region_id": "broken", "data_file": "absent.json"}
    obj["regions"].append(broken)
    save(package, obj)
    packet = pt.read_json(paper / "semantic_input/source_lines.json")
    result = ext.read_package(package, "A9999", packet["pdf_sha256"], 1)
    assert [r["region_id"] for r in result["accepted"]] == ["region"]
    assert [r["region_id"] for r in result["fallback"]] == ["broken"]


def test_mean_and_statistic_cannot_mix_representations(tmp_path):
    paper, _, plan, _ = extended(tmp_path)
    package = package_for(paper, [["0"], ["12.5"], ["8"]])
    attach_plan(paper, plan, package)
    with pytest.raises(ValueError, match="one source provider"):
        expand_statistics(paper, plan)


def test_external_reference_without_opt_in_fails(tmp_path):
    paper, plan_path, plan = fixture(tmp_path)
    plan["table_groups"][0]["rows"][0]["line"] = "xt_region_t000_r0000"
    save(plan_path, plan)
    with pytest.raises(KeyError): materialize(paper, plan_path, paper / "out")


def test_external_mean_cannot_reuse_native_copy_as_its_uncertainty(tmp_path):
    paper, plan_path, plan = fixture(tmp_path)
    package = package_for(paper, [["0"], ["12.5"], ["8"]])
    attach_plan(paper, plan, package)
    plan["uncertainty_policy"] = "source_linked_sd_se"
    for row in plan["table_groups"][0]["rows"]:
        row["uncertainty"] = {"mode": "separate_cell", "type": "SD", "unit": "kg N/ha", "line": "p001r001", "index": 0,
            "evidence": {"page": 1, "locator": "Synthetic header", "quote": "SD"}}
    save(plan_path, plan)
    with pytest.raises(ValueError, match="same source provider"):
        materialize(paper, plan_path, paper / "out")


@pytest.mark.parametrize("raw,primary,cv", [("307, CV (%) = 10.73", "307", "10.73"),
    ("NS, CV (%) = 9.50", "NS", "9.50"), ("0; CV(%)=0", "0", "0"), ("1.2e2*, cv (%) = 2.1e1", "1.2e2*", "2.1e1")])
def test_explicit_external_statistic_cv_components(raw, primary, cv):
    parts = ext.labeled_statistic_components(raw)
    assert parts[0]["raw"] == primary and parts[1]["raw"] == cv
    assert parts[1]["role"] == "coefficient_of_variation"


@pytest.mark.parametrize("raw", ["307 10.73", "307, 10.73", "307, SD = 10.73", "307, CV = 10.73", "307, CV (%) = -1", "307, CV (%) = 1e999", "1e999, CV (%) = 10", "NS, CV (%) = 2, CV (%) = 3", "307, CV (%) = 10.73 extra", "307, CV (%) = <2"])
def test_unlabelled_or_ambiguous_statistic_is_not_split(raw):
    assert ext.labeled_statistic_components(raw) is None


def test_compound_external_statistics_preserve_full_raw_and_mean_contract(tmp_path):
    paper, plan_path, plan, _ = extended(tmp_path)
    plan["glyph_overrides"] = []
    package = package_for(paper, [["0"], ["12.5"], ["8"], ["NS, CV (%) = 9.50"]])
    attach_plan(paper, plan, package)
    group = plan["statistics_groups"][0]
    group["rows"] = [{"line": "xt_region_t000_r0003"}]
    group["columns"] = [{"index": 0, "comparison": "treatment", "outcome": "N"}]
    plan["statistics_expected_counts"] = {group["table"]: 1}
    save(plan_path, plan)
    result = build(paper, plan_path, paper / "out")
    assert result["shared_extension"]["statistics"] == 1
    assert read_csv(paper / "out/table_comparison_statistics.csv")[0]["raw"] == "NS, CV (%) = 9.50"
    components = pt.read_json(paper / "out/external_statistic_components.json")
    assert components[0]["components"][1]["raw"] == "9.50"
    assert not components[0]["derived_sd_se"]
    plan["table_groups"][0]["rows"][0]["line"] = "xt_region_t000_r0003"
    save(plan_path, plan)
    with pytest.raises(ValueError, match="External mean needs an unambiguous number"):
        materialize(paper, plan_path, paper / "bad_mean")
