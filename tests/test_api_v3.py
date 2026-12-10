"""Tests for the v3 direct-API route (offline; no network, no keys)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import api_extract as ax  # noqa: E402
from llm_providers import Usage, cost_usd, make_provider, ProviderError  # noqa: E402

A0339 = Path("D:/CA_meta_analysis/reports/v286_A0339_shared_review_20261104/trial/A0339")


def test_parse_json_variants():
    assert ax.parse_json('{"a": 1}') == {"a": 1}
    assert ax.parse_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert ax.parse_json('Here:\n{"a": 3}\nthanks') == {"a": 3}
    with pytest.raises(ValueError):
        ax.parse_json("no json here")


def test_split_answer():
    assert ax.split_answer({"extraction_plan": {"x": 1}, "outcome_registry": [1]}) == ({"x": 1}, [1])
    assert ax.split_answer({"paper_id": "A"}) == ({"paper_id": "A"}, [])


def test_apply_patches():
    doc = {"a": {"b": 1}, "l": [1, 2]}
    out = ax.apply_patches(doc, [{"op": "replace", "path": "/a/b", "value": 5},
                                 {"op": "add", "path": "/l/-", "value": 3},
                                 {"op": "add", "path": "/new", "value": "n"},
                                 {"op": "remove", "path": "/l/0"}])
    assert out == {"a": {"b": 5}, "l": [2, 3], "new": "n"}
    assert doc == {"a": {"b": 1}, "l": [1, 2]}          # original untouched
    with pytest.raises(ValueError):
        ax.apply_patches(doc, [{"op": "replace", "path": "/missing", "value": 1}])
    with pytest.raises(ValueError):
        ax.apply_patches(doc, [{"op": "replace", "path": "", "value": 1}])


def test_cost_never_fake_zero():
    u = Usage(input_tokens=1_000_000, cached_input_tokens=400_000, output_tokens=100_000)
    assert cost_usd(u, None) is None
    assert cost_usd(u, {"input": None, "output": 1}) is None
    assert cost_usd(u, {"input": 2.0, "cached_input": 0.5, "output": 10.0}) == pytest.approx(1.2 + 0.2 + 1.0)


def test_render_scope_draft_and_full():
    draft = ax.render_scope(ax.DEFAULT_SCOPE, "draft")
    for family in ("Yield", "SOC", "SWC", "CO2", "MBC", "Cost", "NUE", "WUE", "Runoff", "N2O"):
        assert family in draft
    assert "Total C" in draft and "0.58" in draft
    assert "full" in ax.render_scope(ax.DEFAULT_SCOPE, "full")


def test_provider_config_errors(tmp_path):
    cfg = tmp_path / "p.yaml"
    cfg.write_text("providers:\n  x: {type: openai_chat, model: '', api_key_env: NOPE}\n"
                   "  y: {type: weird, model: m}\n", encoding="utf-8")
    with pytest.raises(ProviderError):
        make_provider("x", cfg)          # empty model
    with pytest.raises(ProviderError):
        make_provider("y", cfg)          # unknown type
    with pytest.raises(ProviderError):
        make_provider("z", cfg)          # missing


@pytest.mark.skipif(not A0339.exists(), reason="A0339 prepared folder not available")
def test_replay_end_to_end(tmp_path):
    plan = A0339 / "build_final_03_plan.json"
    cfg = tmp_path / "r.yaml"
    cfg.write_text("providers:\n  replay:\n    type: replay\n    responses: ['%s']\n" % plan.as_posix(), encoding="utf-8")
    folder = ax.copy_prepared(A0339, tmp_path / "A0339")
    assert ax.select_pages(folder, "auto") == [4, 5, 7, 9, 10, 11]
    s = ax.run_paper(folder, make_provider("replay", cfg), scope="full")
    assert s["status"] == "compiled"
    assert s["calls"][0]["compile"]["row_counts"]["arm_observations"] == 790
    assert json.loads((folder / "outcome_registry.json").read_text(encoding="utf-8")) == []
