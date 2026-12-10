import copy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import screening_v2 as app
from credentials import crypt, store_key, read_key, redact
from decisions import validate_decision, route
from deepseek_client import DeepSeekClient, make_payload, ProviderError
from extraction_bridge import accepted_rows, prepare_extraction, verify_release
from sources import sample_rows, fulltext, metadata, sha256, request_content


def pdf(path, text="Conservation farming trial\nAbstract\nA field experiment compared conventional tillage with residue retention.\nKeywords: soil carbon\nIntroduction\nWe studied field soils."):
    path.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), text, fontsize=12)
        doc.save(path)


def packet(stage="full_text", complete=True):
    return {"paper_id": "S001", "stage": stage, "complete": complete, "images": [],
            "sources": [{"source_id": "p0001", "text": "This review summarizes published tillage experiments. Farmers were interviewed about soil management."}]}


def answer(stage="full_text", decision="exclude", reason="E13", kind="other"):
    return {"paper_id": "S001", "stage": stage, "decision": decision, "primary_reason": reason,
            "study_type": kind, "rationale": "来源明确说明研究类型", "uncertainties": [],
            "initial_assessment": {"direct_comparison": "absent", "target_outcome_scope": "clearly_outside"},
            "evidence": [{"source_id": "p0001", "quote": "This review summarizes published tillage experiments.", "role": "decisive", "supports_reason": True}]}


class FakeClient:
    def __init__(self, ta="uncertain", ft="include", kind="field_experiment", fail=False):
        self.calls = []
        self.ta, self.ft, self.kind, self.fail = ta, ft, kind, fail

    def complete(self, system, content):
        p = json.loads(content[0]["text"])
        self.calls.append((p["paper_id"], p["stage"]))
        if self.fail:
            raise ProviderError("synthetic failure", {"usage_available": False})
        dec = self.ta if p["stage"] == "title_abstract" else self.ft
        src = p["sources"][0]
        a = {"paper_id": p["paper_id"], "stage": p["stage"], "decision": dec,
             "primary_reason": ("TA06" if p["stage"] == "title_abstract" else "E13") if dec == "exclude" else "",
             "study_type": self.kind, "rationale": "合成筛选结果，仅用于路由测试", "uncertainties": [],
             "initial_assessment": {"direct_comparison": "absent" if dec == "exclude" else "unclear", "target_outcome_scope": "unclear"},
             "evidence": [{"source_id": src["source_id"], "quote": src["text"], "role": "decisive", "supports_reason": True}]}
        return json.dumps(a), {"request_model": "deepseek-flash", "response_model": "deepseek-flash",
             "duration_seconds": 1.0, "usage_available": True,
             "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}


@pytest.mark.parametrize("code", ["TA01", "TA02", "TA03", "TA04", "TA05", "TA06", "TA07", "TA08"])
def test_ta_supported_exclusion(code):
    out = validate_decision(answer("title_abstract", reason=code), packet("title_abstract"))
    assert out["decision"] == "exclude"
    assert out["analysis_ready"] is False


@pytest.mark.parametrize("code", ["E03", "E07", "E08", "E09", "E10", "E11", "E14", "TA99", "made_up"])
def test_unsupported_or_unconfirmed_exclusion_is_uncertain(code):
    assert validate_decision(answer(reason=code), packet())["decision"] == "uncertain"


@pytest.mark.parametrize("code", ["E01", "E02", "E03", "E12"])
@pytest.mark.parametrize("kind", ["survey", "mixed"])
def test_survey_label_does_not_block_supported_exclusion(code, kind):
    expected = "uncertain" if code == "E03" else "exclude"
    assert validate_decision(answer(reason=code, kind=kind), packet())["decision"] == expected


def test_unmatched_quote_and_partial_input_never_exclude():
    a = answer()
    a["evidence"][0]["quote"] = "a completely invented quote"
    assert validate_decision(a, packet())["decision"] == "uncertain"
    assert validate_decision(answer(), packet(complete=False))["decision"] == "uncertain"


@pytest.mark.parametrize("field,value", [("paper_id", "wrong"), ("stage", "wrong"), ("decision", "yes"),
                                         ("study_type", "random"), ("rationale", ""), ("evidence", "bad")])
def test_bad_model_json_rejected(field, value):
    a = answer()
    a[field] = value
    with pytest.raises(ValueError):
        validate_decision(a, packet())


def test_route_keeps_unknown_and_survey():
    assert route({"decision": "include"}, {"decision": "uncertain", "study_type": "unclear"}) == "retained_uncertain"
    assert route({"decision": "include"}, {"decision": "include", "study_type": "survey"}) == "retained_survey"
    assert route({"decision": "exclude"}, None) == "excluded_title_abstract"


def test_sampling_reproducible_and_proportional():
    rows = [{"stratum": "a" if i < 80 else "b", "relative_path": str(i)} for i in range(100)]
    chosen, quota = sample_rows(rows, 10, 20261109)
    assert quota == {"a": 8, "b": 2}
    assert (chosen, quota) == sample_rows(rows, 10, 20261109)
    assert len(set(x["relative_path"] for x in chosen)) == 10
    with pytest.raises(ValueError):
        sample_rows(rows, 101, 0)


def test_packet_sources_fulltext_limit_and_scan(tmp_path):
    p = tmp_path / "one.pdf"
    pdf(p)
    row = {"paper_id": "S001", "pdf_path": str(p)}
    assert metadata(row)["stage"] == "title_abstract"
    config = app.read(app.PACKAGE / "config.json")
    full = fulltext(row, config)
    assert full["complete"] is True and full["page_coverage"][0]["physical_page"] == 1
    config["input_limits"]["max_text_chars"] = 10
    assert fulltext(row, config)["complete"] is False
    scan = tmp_path / "scan.pdf"
    with fitz.open() as d:
        d.new_page()
        d.save(scan)
    row["pdf_path"] = str(scan)
    scanned = fulltext(row, config)
    assert len(scanned["images"]) == 1
    assert request_content(scanned)[-1]["type"] == "image_url"
    config["input_limits"]["max_sparse_page_images"] = 0
    assert fulltext(row, config)["complete"] is False


def test_api_payload_uses_exact_requested_provider_effort():
    config = app.read(app.PACKAGE / "config.json")
    p = make_payload(config, "system", [{"type": "text", "text": "JSON"}])
    assert p["model"] == "deepseek-flash" and p["reasoning_effort"] == "high"
    assert p["thinking"] == {"type": "enabled"}
    assert "temperature" not in p and "api_key" not in json.dumps(p)
    config["provider"]["endpoint"] = "https://example.com"
    with pytest.raises(ValueError):
        make_payload(config, "s", [])


def prepared(tmp_path, count=1):
    source = tmp_path / "source"
    for i in range(count):
        pdf(source / f"200{i}" / f"test{i}.pdf", f"Conservation trial {i}\nAbstract\nThis field experiment measured soil carbon.\nKeywords: soil\nIntroduction\nMethods.")
    target = app.prepare(source, tmp_path / "run", count, 42)
    return target


def test_two_stages_resume_no_duplicate_calls_and_summary(tmp_path):
    run = prepared(tmp_path, 2)
    client = FakeClient()
    summary = app.run(run, 2, client=client)
    assert len(client.calls) == 4
    assert client.calls[0][1] == "title_abstract"
    assert [s for _, s in client.calls] == ["title_abstract", "title_abstract", "full_text", "full_text"]
    data = app.read(summary / "summary.json")
    assert data["statuses"] == {"retained_for_extraction": 2}
    assert data["token_usage"]["total_tokens"] == 60
    app.run(run, 2, client=client)
    assert len(client.calls) == 4


def test_ta_excluded_skips_fulltext(tmp_path):
    run = prepared(tmp_path)
    client = FakeClient(ta="exclude")
    app.run(run, 1, client=client)
    assert len(client.calls) == 1


def test_failed_not_implicitly_retried(tmp_path):
    run = prepared(tmp_path)
    failed = FakeClient(fail=True)
    app.run(run, 1, client=failed)
    app.run(run, 1, client=failed)
    assert len(failed.calls) == 1
    fixed = FakeClient()
    summary = app.run(run, 1, retry_failed=True, client=fixed)
    assert len(fixed.calls) == 2
    assert app.read(summary / "summary.json")["model_requests"] == 3
    assert app.read(summary / "summary.json")["usage_missing_requests"] == 1


def test_edited_sources_and_existing_outputs_refused(tmp_path):
    run = prepared(tmp_path)
    manifest = app.read(run / "run_manifest.json")
    source = Path(manifest["papers"][0]["pdf_path"])
    source.write_bytes(source.read_bytes() + b"edited")
    with pytest.raises(ValueError, match="PDF"):
        app.verify_run(run)
    with pytest.raises(ValueError):
        app.output_guard(source.parent / "result", [source.parent])


def test_survey_kept_separate_in_handoff(tmp_path):
    run = prepared(tmp_path)
    app.run(run, 1, client=FakeClient(kind="survey"))
    accepted, surveys = accepted_rows(run, app.read(run / "run_manifest.json"))
    assert accepted == [] and len(surveys) == 1


def test_bridge_invokes_only_unchanged_preparation(tmp_path):
    run = prepared(tmp_path)
    app.run(run, 1, client=FakeClient())
    calls = []
    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        assert "--execute" not in cmd
        assert "DEEPSEEK_API_KEY" not in kwargs["env"]
        return SimpleNamespace(stdout="ok", stderr="", returncode=0)
    out = prepare_extraction(run, tmp_path / "handoff", runner=fake_runner)
    assert len(calls) == 1
    assert (out / "screened_pdf_copies/A0001.pdf").exists()
    assert app.read(out / "handoff.json")["extraction_model_executed"] is False


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_credentials_roundtrip_encrypted_and_no_overwrite(tmp_path, monkeypatch):
    path = tmp_path / "key.dpapi"
    key = "sk-" + "a" * 32
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    store_key(key, path)
    assert key.encode() not in path.read_bytes()
    assert read_key(path) == key
    with pytest.raises(FileExistsError):
        store_key(key, path)
    assert key not in redact("error " + key)


def test_original_comparison_scope_unchanged():
    release = Path(app.read(app.PACKAGE / "config.json")["extraction_release"])
    verify_release(release)
    sys.path.insert(0, str(release / "scripts"))
    from v3_triage import _contrast, derive_n
    a = {"arm_id": "t", "tillage_category": "CT", "residue_management": "retained_surface", "crop_diversity_category": "monoculture"}
    b = {**a, "arm_id": "c", "residue_management": "removed"}
    assert _contrast(["t"], ["c"], {"t": a, "c": b})[0] == "residue"
    assert derive_n({"n": "", "arm_id": "t", "experiment_id": "e"}, {"e": {}}, "number_blocks_conservative") == ("", "missing")
