"""Offline checks for observation/pair/message-to-pending traceability."""
import copy
import json

import pytest
import test_v31 as fixtures
import v3_triage as v


@pytest.fixture
def fx():
    case = fixtures.TriageTests()
    case.setUp()
    try:
        yield case
    finally:
        case.tearDown()


def check_links(result):
    pending = result["pending"]
    for row in result["observations"]:
        if row["v3_grade"] == "C":
            for reason in row["v3_c_reasons"].split(";"):
                assert any(p["reason"] == reason and row["arm_observation_id"] in json.loads(p["observation_ids"])
                           for p in pending)
    for pair in result["pairs"]:
        if pair["pair_grade"] == "C":
            for reason in pair["pair_c_reasons"].split(";"):
                assert any(p["reason"] == reason and pair["pair_id"] in json.loads(p["pair_ids"])
                           for p in pending)
    for message in result["unresolved_messages"]:
        assert any(message["message_id"] in json.loads(p["message_ids"]) for p in pending)


def test_pair_only_c_is_retained_with_both_source_ids_and_pages(fx):
    arms = v.read_csv(fx.folder / "treatment_arms.csv")
    arms[1]["n_fertilizer_reported"] = "0"
    fixtures.write(fx.folder / "treatment_arms.csv", arms)
    result = v.triage(fx.folder, fx.report)
    assert len(result["pairs"]) == 2
    assert all(p["pair_grade"] == "C" for p in result["pairs"])
    assert all(r["v3_grade"] == "B" for r in result["observations"][:3])
    p = next(p for p in result["pending"] if p["reason"] == "cointervention_differs")
    assert p["pair_count"] == 2 and p["record_count"] == 3 and p["pages"] == "4"
    check_links(result)


def test_inherited_c_reason_merges_observations_and_pair_in_one_root(fx):
    report = copy.deepcopy(fx.report)
    report["errors"] = ["A9999_O0002: mean is malformed"]
    result = v.triage(fx.folder, report)
    reason = next(r for r in result["pending"] if r["reason"].startswith("validation_error:"))
    assert reason["issue_levels"] == "observation;pair;validation"
    assert reason["pair_count"] == 1
    assert result["pairs"][0]["pair_grade"] == "C"
    assert result["summary"]["paper_status"] == "structure_error"
    check_links(result)


@pytest.mark.parametrize("identity", ["A9999_R01", "A9999_SRC01", "A9999_E01_A02"])
def test_unclassified_blocker_follows_explicit_result_source_or_arm_links(fx, identity):
    fixtures.write(fx.folder / "source_result_ledger.csv", [{"result_id": "A9999_R01", "source_id": "A9999_SRC01",
                   "arm_observation_id": "A9999_O0002"}])
    report = copy.deepcopy(fx.report)
    report["blockers"] += [identity + ": new unsupported rule"]
    result = v.triage(fx.folder, report)
    obs = {r["arm_observation_id"]: r for r in result["observations"]}
    assert obs["A9999_O0002"]["v3_grade"] == "C"
    assert obs["A9999_O0001"]["v3_grade"] == "B"
    check_links(result)


def test_unclassified_paper_blocker_is_not_silently_a_note(fx):
    report = copy.deepcopy(fx.report)
    report["blockers"] += ["Unrecognized paper-wide evidence failure"]
    result = v.triage(fx.folder, report)
    assert all(r["v3_grade"] == "C" for r in result["observations"] if r["v3_scope"] != "registry")
    assert result["unresolved_messages"][0]["impact_scope"] == "paper"
    check_links(result)


def test_known_process_declaration_keeps_same_semantics_at_paper_level(fx):
    report = copy.deepcopy(fx.report)
    report["blockers"] += ["A9999: core extraction_completeness is not complete"]
    result = v.triage(fx.folder, report)
    assert result["observations"][0]["v3_grade"] == "B"
    assert not result["unresolved_messages"]


def test_management_rule_also_matches_nonempty_period_fields(fx):
    report = dict(fx.report, blockers=["management A9999_E01_A01/2001/wheat/Fall/n_input: source_pending: source lacks rate"])
    result = v.triage(fx.folder, report)
    assert result["observations"][0]["v3_grade"] == "B"
    assert not result["unresolved_messages"]


def test_pending_visual_position_without_observation_does_not_taint_other_data(fx):
    fixtures.write(fx.folder / "visual_value_positions.csv", [{"position_id": "F1_V1", "panel_id": "F1_P1",
                   "arm_observation_id": "", "mean_result_id": ""}])
    report = dict(fx.report, blockers=["visual position F1_V1: unknown source problem"])
    result = v.triage(fx.folder, report)
    assert result["observations"][0]["v3_grade"] == "B"
    assert result["unresolved_messages"][0]["impact_scope"] == "source_without_observations"
    check_links(result)


def test_paper_wide_root_is_counted_once_across_outcomes(fx):
    rows = v.read_csv(fx.folder / "arm_observations.csv")
    rows[2]["outcome_name_reported"] = "Seed yield"
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    result = v.triage(fx.folder, {"blockers": ["Unknown paper issue"]})
    assert len([p for p in result["pending"] if p["reason"].startswith("unclassified:")]) == 1
    check_links(result)


def test_empty_paper_still_preserves_unresolved_error(fx):
    fixtures.write(fx.folder / "arm_observations.csv", [], ["arm_observation_id", "paper_id"])
    result = v.triage(fx.folder, {"errors": ["Cannot load a required table"]})
    assert result["pending"][0]["record_count"] == 0
    assert result["pending"][0]["paper_id"] == "A9999"
    check_links(result)


def test_all_ids_preserved_beyond_display_examples_and_superseded_pairs():
    rows = [{"arm_observation_id": f"A9999_O{i:04d}", "paper_id": "A9999", "v3_grade": "A",
             "v3_family": "Yield", "outcome_name_reported": "Yield", "table_figure_id": "Table 1", "source_pdf_page": "3"}
            for i in range(10)]
    pairs = [{"paper_id": "A9999", "family": "Yield", "outcome_name_reported": "Yield", "table_figure_id": "Table 1",
              "pair_id": f"A9999_P{i}", "pair_grade": "C", "pair_c_reasons": "superseded_by_cell_means",
              "treatment_obs_id": rows[i]["arm_observation_id"], "control_obs_id": rows[9]["arm_observation_id"]}
             for i in range(9)]
    pending = v.build_pending(rows, [], {"source_inventory": [], "source_result_ledger": []}, pairs=pairs)
    assert len(pending) == 1 and pending[0]["pair_count"] == 9
    assert len(json.loads(pending[0]["observation_ids"])) == 10
    assert len(pending[0]["example_ids"].split(";")) == 5


def test_pair_ids_stable_and_csv_contains_complete_links(fx, tmp_path):
    report = dict(fx.report, errors=["A9999_O0002: source mismatch"])
    result = v.triage(fx.folder, report)
    rows = v.read_csv(fx.folder / "arm_observations.csv")
    fixtures.write(fx.folder / "arm_observations.csv", list(reversed(rows)))
    again = v.triage(fx.folder, report)
    assert {p["pair_id"] for p in again["pairs"]} == {p["pair_id"] for p in result["pairs"]}
    v.write_outputs(result, tmp_path / "result")
    disk = v.read_csv(tmp_path / "result/pending_human_review.csv")
    assert all(json.loads(p["pair_ids"]) is not None for p in disk)
    assert json.loads((tmp_path / "result/v3_unresolved_messages.json").read_text()) == result["unresolved_messages"]
    check_links(result)
