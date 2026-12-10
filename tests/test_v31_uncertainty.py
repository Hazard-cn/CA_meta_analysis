"""Source-only SD/SE extraction, provenance, backward compatibility and rejection cases."""
import copy
import csv
import json
from pathlib import Path

import pytest
from test_semantic_v284 import fixture
from test_shared_v286 import extended
from compile_semantics import materialize, digest, CORE, header
from numeric_contract import validate_numeric_contract
from semantic_packet import numeric_cells
from shared_materialize import build
from source_uncertainty import POLICY, binding_for


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def configure(paper, plan, layout="same_cell", kind="SD"):
    source = paper / "semantic_input/source_lines.json"
    packet = json.loads(source.read_text())
    plan["uncertainty_policy"] = POLICY
    evidence = {"page": 1, "locator": "Synthetic table header/footnote", "quote": "Synthetic reported " + kind}
    for i, row in enumerate(plan["table_groups"][0]["rows"]):
        line = packet["rows"][row["line"]]
        cell = line["cells"][0]
        error = str(i / 10)  # Includes a genuine reported zero in this synthetic source.
        binding = {"mode": "same_cell", "type": kind, "unit": "kg N/ha", "evidence": evidence}
        if layout == "same_cell":
            cell["raw"] += " ± " + error
        elif layout == "column":
            line["cells"].append({"raw": error, "bbox": [3, 1, 4, 2], "word_id": "error" + str(i)})
            binding.update(mode="separate_cell", line=row["line"], index=1)
        else:
            line_id = "p001r" + str(100 + i)
            packet["rows"][line_id] = {"page": 1, "text": "Synthetic error row", "cells": [
                {"raw": error, "bbox": [1, 3, 2, 4], "word_id": "error" + str(i)}]}
            binding.update(mode="separate_cell", line=line_id, index=0)
        row["uncertainty"] = binding
    source.write_text(json.dumps(packet), encoding="utf-8")
    plan["packet_sha256"] = digest(source)


@pytest.mark.parametrize("layout", ["same_cell", "column", "row"])
@pytest.mark.parametrize("kind", ["SD", "SE", "SEM"])
def test_three_layouts_preserve_values_type_n_and_numeric_contract(tmp_path, layout, kind):
    p, f, plan = fixture(tmp_path)
    configure(p, plan, layout, kind)
    f.write_text(json.dumps(plan))
    before = {x: x.read_bytes() for x in (f, p / "semantic_input/source_lines.json", p / "source.pdf")}
    output = p / "build"
    result = materialize(p, f, output)
    obs = read(output / "arm_observations.csv")
    assert [r["mean_value"] for r in obs] == ["0", "12.5", "8"]
    assert [r["uncertainty_value"] for r in obs] == ["0.0", "0.1", "0.2"]
    assert [r["n"] for r in obs] == ["4", "4", ""]
    assert all(r["uncertainty_type"] == kind and r["sd_derived"] == "" for r in obs)
    bindings = json.loads((output / "uncertainty_source_bindings.json").read_text())
    for row, ev, ledger, binding in zip(obs, read(output / "observation_evidence.csv"),
                                      read(output / "source_result_ledger.csv"), bindings):
        assert ev["uncertainty_scale"] == "reported" and ev["uncertainty_unit"] == "kg N/ha"
        assert binding["arm_observation_id"] == row["arm_observation_id"] and not binding["derived"]
        assert binding["source_packet_sha256"] == plan["packet_sha256"]
        assert binding["uncertainty_source"]["raw"]
        numeric = validate_numeric_contract(row, ev, ledger)
        assert not numeric["errors"] and not numeric["blockers"], numeric
    metadata = read(output / "metadata_evidence.csv")
    assert sum(r["field"] == "uncertainty_value" for r in metadata) == 3
    assert sum(r["field"] == "uncertainty_type" for r in metadata) == 3
    assert result["table_source_cells"] == 3
    assert not result["analysis_ready"] and not result["source_accuracy_verified"]
    for table in CORE:
        with (output / (table + ".csv")).open(encoding="utf-8", newline="") as stream:
            assert next(csv.reader(stream)) == header(table)
    assert all(x.read_bytes() == data for x, data in before.items())
    with pytest.raises(FileExistsError):
        materialize(p, f, output)


@pytest.mark.parametrize("damage", ["no_binding", "no_type", "ambiguous_type", "lsd", "ci", "different_unit",
    "typed_value", "negative", "nonfinite", "range", "parentheses", "wrong_index", "wrong_line", "no_evidence",
    "bad_evidence_page", "false_exact_quote", "old_policy", "mean_override", "same_mean_cell", "type_conflict"])
def test_invalid_bindings_never_materialize_output(tmp_path, damage):
    p, f, plan = fixture(tmp_path)
    configure(p, plan, "column")
    row = plan["table_groups"][0]["rows"][0]
    binding = row["uncertainty"]
    if damage == "no_binding": row.pop("uncertainty")
    elif damage == "no_type": binding.pop("type")
    elif damage == "ambiguous_type": binding["type"] = "SD or SE"
    elif damage == "lsd": binding["type"] = "LSD"
    elif damage == "ci": binding["type"] = "CI95_lower_upper"
    elif damage == "different_unit": binding["unit"] = "g N/ha"
    elif damage == "typed_value": binding["value"] = "99"
    elif damage == "wrong_index": binding["index"] = 99
    elif damage == "wrong_line": binding["line"] = "absent"
    elif damage == "no_evidence": binding.pop("evidence")
    elif damage == "bad_evidence_page": binding["evidence"]["page"] = 2
    elif damage == "false_exact_quote":
        (p / "source/text").mkdir()
        (p / "source/text/page_0001.txt").write_text("No matching quote")
        binding["evidence"]["exact_quote"] = True
    elif damage == "old_policy": plan["uncertainty_policy"] = "not_reported_source_declared"
    elif damage == "mean_override": row["fields"] = {"uncertainty_value": "4"}
    elif damage == "same_mean_cell": binding["index"] = 0
    elif damage == "type_conflict": row["fields"] = {"uncertainty_type": "SE"}
    else:
        packet_path = p / "semantic_input/source_lines.json"
        packet = json.loads(packet_path.read_text())
        packet["rows"][row["line"]]["cells"][1]["raw"] = {
            "negative": "-0.1", "nonfinite": "NaN", "range": "0.1-0.5", "parentheses": "(0.1)"}[damage]
        packet_path.write_text(json.dumps(packet))
        plan["packet_sha256"] = digest(packet_path)
    f.write_text(json.dumps(plan))
    with pytest.raises(ValueError): materialize(p, f, p / "invalid_build")
    assert not (p / "invalid_build").exists()


def test_missing_sd_explicit_in_mixed_paper_and_old_route_unchanged(tmp_path):
    p, f, plan = fixture(tmp_path)
    old = materialize(p, f, p / "old")
    assert not (p / "old/uncertainty_source_bindings.json").exists()
    configure(p, plan, "column")
    plan["table_groups"][0]["rows"][1]["uncertainty"] = {
        "mode": "not_reported", "reason": "Synthetic source has no reported error for this row",
        "evidence": {"page": 1, "locator": "Synthetic row", "quote": "Synthetic absence declaration"}}
    f.write_text(json.dumps(plan))
    materialize(p, f, p / "mixed")
    rows = read(p / "mixed/arm_observations.csv")
    assert rows[1]["uncertainty_type"] == "none" and rows[1]["uncertainty_value"] == ""
    assert [r["mean_value"] for r in rows] == [r["mean_value"] for r in read(p / "old/arm_observations.csv")]
    assert old["row_counts"]["arm_observations"] == len(rows)


@pytest.mark.parametrize("damage", ["reused_error", "error_as_later_mean", "previous_mean_as_error", "both_printed_and_separate"])
def test_source_cells_have_one_numeric_role(tmp_path, damage):
    p, f, plan = fixture(tmp_path)
    configure(p, plan, "column")
    rows = plan["table_groups"][0]["rows"]
    if damage == "reused_error": rows[1]["uncertainty"] = copy.deepcopy(rows[0]["uncertainty"])
    elif damage == "error_as_later_mean": rows[0]["uncertainty"].update(line=rows[1]["line"], index=0)
    elif damage == "previous_mean_as_error": rows[1]["uncertainty"].update(line=rows[0]["line"], index=0)
    else:
        path = p / "semantic_input/source_lines.json"
        packet = json.loads(path.read_text());packet["rows"][rows[0]["line"]]["cells"][0]["raw"] = "0 ± 0.1"
        path.write_text(json.dumps(packet));plan["packet_sha256"] = digest(path)
    f.write_text(json.dumps(plan))
    with pytest.raises(ValueError): materialize(p, f, p / "invalid")
    assert not (p / "invalid").exists()


@pytest.mark.parametrize("layout", ["same_cell", "column", "row"])
def test_shared_materialization_preserves_uncertainty_sidecar(tmp_path, layout):
    p, f, plan, evidence = extended(tmp_path)
    configure(p, plan, layout, "SE")
    f.write_text(json.dumps(plan))
    result = build(p, f, p / "shared")
    assert result["shared_extension"]["statistics"] == 1  # LSD stays separate.
    assert [r["uncertainty_type"] for r in read(p / "shared/arm_observations.csv")] == ["SE"] * 3
    assert (p / "shared/uncertainty_source_bindings.json").exists()
    assert not result["analysis_ready"]


def test_error_cell_cannot_also_be_a_comparison_statistic(tmp_path):
    p, f, plan, evidence = extended(tmp_path)
    configure(p, plan, "column")
    plan["statistics_groups"][0]["rows"][0]["line"] = "p001r000"
    plan["statistics_groups"][0]["columns"][0]["index"] = 1
    f.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="comparison statistic"): build(p, f, p / "invalid")
    assert not (p / "invalid").exists()


def words(tokens):
    return [(i, (i * 20, 0, i * 20 + 15, 10, token)) for i, token in enumerate(tokens)]


@pytest.mark.parametrize("tokens", [["12.5±0.8"], ["12.5", "±", "0.8"], ["12.5±", "0.8"],
    ["12.5", "±0.8"], ["12.5", "+/-", "0.8"], ["12.5+/-0.8"]])
def test_pdf_tokenization_preserves_compact_and_split_expressions(tokens):
    cells = numeric_cells(words(tokens + ["24"]), 1, True)
    assert len(cells) == 2 and cells[1]["raw"] == "24"
    assert [w["raw"] for w in cells[0]["source_words"]] == tokens
    assert len({w["word_id"] for w in cells[0]["source_words"]}) == len(tokens)


def test_legacy_tokenization_is_default_and_binding_override_is_whole():
    cells = numeric_cells(words(["12.5", "±", "0.8"]), 1)
    assert [c["raw"] for c in cells] == ["12.5", "0.8"]
    assert all("source_words" not in c for c in cells)
    assert binding_for({"uncertainty": {"mode": "same_cell"}}, {"uncertainty": {"mode": "not_reported"}}, {}) == {"mode": "not_reported"}


def test_real_synthetic_pdf_preparation_to_shared_build_without_model(tmp_path):
    import fitz
    import v3_pipeline
    inputs = tmp_path / "pdfs";inputs.mkdir()
    pdf = inputs / "A9999-synthetic.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Table 1")
        page.insert_text((72, 100), "CT 12.5 +/- 0.8")
        page.insert_text((72, 125), "NT 14.0 +/- 0.9")
        page.insert_text((72, 150), "Values are means +/- SD; four independent plots per treatment.")
        doc.save(pdf)
    batch = v3_pipeline.prepare(inputs, tmp_path / "prepared", ["A9999"])
    paper = batch / "A9999"
    packet = json.loads((paper / "semantic_input/source_lines.json").read_text())
    assert packet["numeric_tokenization"] == "source_sd_se_1"
    assert (paper / "semantic_input/uncertainty_protocol.md").is_file()
    assert "uncertainty_protocol.md" in (paper / "task_prompt.md").read_text(encoding="utf-8")
    template_dir = tmp_path / "fixture";template_dir.mkdir()
    _, _, plan, _ = extended(template_dir)
    plan["packet_sha256"] = digest(paper / "semantic_input/source_lines.json")
    plan["uncertainty_policy"] = POLICY
    plan["statistics_groups"] = [];plan["statistics_expected_counts"] = {};plan["glyph_overrides"] = []
    evidence = {"page": 1, "locator": "Table 1 footnote", "quote": "Values are means +/- SD", "exact_quote": True}
    plan["experiments"][0]["n_evidence"] = evidence
    plan["management_rules"] = [dict(r, evidence=evidence) for r in plan["management_rules"]]
    table = plan["table_groups"][0]
    table["rows"] = [{"line": key, "selector": {"T": tag, "N": "zero"}} for tag in ("CT", "NT")
                     for key, row in packet["rows"].items() if row["text"].startswith(tag + " ")]
    table["uncertainty"] = {"mode": "same_cell", "type": "SD", "unit": "kg N/ha", "evidence": evidence}
    plan["table_expected_counts"] = {"Table 1": 2}
    plan_file = paper / "extraction_plan.json";plan_file.write_text(json.dumps(plan))
    build(paper, plan_file, paper / "build_01")
    obs = read(paper / "build_01/arm_observations.csv")
    assert [(r["mean_value"], r["uncertainty_value"]) for r in obs] == [("12.5", "0.8"), ("14.0", "0.9")]
    assert not (paper / "telemetry").exists()
