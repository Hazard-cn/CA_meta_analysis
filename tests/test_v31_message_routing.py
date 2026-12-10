"""Routing regressions: keep evidence gaps, remove unrelated C propagation."""
import json

import pytest

import test_v31 as fixtures
from test_v31_linkage import check_links, fx
import v3_message_routing as routing
import v3_triage as v
from management_contract import DIMENSIONS


@pytest.mark.parametrize("identity", ["T1I", "SRC-T1", "TXT_WATER", "F7_soil aggregation >0.25 mm", "F8_mean weight diameter"])
def test_opaque_source_identity_uses_existing_coverage_rule(fx, identity):
    fixtures.write(fx.folder / "source_inventory.csv", [{"source_id": identity, "paper_id": "A9999",
                   "source_kind": "figure", "arm_observation_ids": "", "source_pdf_page": "9"}])
    report = {"blockers": [identity + ": in-scope source not fully extracted/reviewed",
                           identity + ": in-scope source has no linked observations"]}
    result = v.triage(fx.folder, report)
    assert result["observations"][0]["v3_grade"] == "B"
    assert all(m["disposition"] == "source_pending" and m["linked_ids"] == [identity]
               for m in result["unresolved_messages"])
    assert any(t["reason"] == "in_scope_source_without_observations" for t in result["triggers"])
    assert any(p["pages"] == "9" and "source" in p["issue_levels"] for p in result["pending"])
    check_links(result)


@pytest.mark.parametrize("linked", ["", "A9999_O0002"])
def test_unreviewed_known_source_keeps_c_on_its_explicit_links_only(fx, linked):
    sid = "F7_soil aggregation >0.25 mm"
    fixtures.write(fx.folder / "source_inventory.csv", [{"source_id": sid, "arm_observation_ids": linked}])
    report = {"blockers": [sid + ": expected 9 observations but linked 0"]}
    result = v.triage(fx.folder, report)
    assert result["observations"][0]["v3_grade"] == "B"
    assert result["observations"][1]["v3_grade"] == ("C" if linked else "B")
    check_links(result)


def test_unknown_source_is_still_conservative(fx):
    result = v.triage(fx.folder, {"blockers": ["unknown source: in-scope source not fully extracted/reviewed"]})
    assert result["observations"][0]["v3_grade"] == "C"
    assert result["unresolved_messages"][0]["impact_scope"] == "paper"


def test_source_pending_is_one_group_with_all_observations_and_pages(fx):
    rows = v.read_csv(fx.folder / "arm_observations.csv")
    rows[1]["outcome_name_reported"] = "Seed yield"
    rows[1]["source_pdf_page"] = "5"
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    fixtures.write(fx.folder / "source_inventory.csv", [{"source_id": "Table 1 stats",
                   "arm_observation_ids": "A9999_O0001;A9999_O0002", "source_pdf_page": "4"}])
    result = v.triage(fx.folder, {"blockers": ["Table 1 stats: in-scope source not fully extracted/reviewed"]})
    pending = [p for p in result["pending"] if p["reason"] == "source_incomplete"]
    assert len(pending) == 1 and pending[0]["record_count"] == 2 and pending[0]["pages"] == "4;5"
    assert json.loads(pending[0]["observation_ids"]) == ["A9999_O0001", "A9999_O0002"]
    check_links(result)


def test_subject_wins_over_other_ids_in_explanation(fx):
    result = v.triage(fx.folder, {"blockers": ["A9999_O0002: identity differs from A9999_O0001"]})
    assert result["observations"][0]["v3_grade"] == "B"
    assert result["observations"][1]["v3_grade"] == "C"
    assert routing.subject_id("visual panel Panel.1: compare Panel", {"Panel", "Panel.1"}) == "Panel.1"


def test_unlocated_failure_cannot_be_narrowed_by_incidental_reference(fx):
    result = v.triage(fx.folder, {"blockers": ["Unknown global failure; example A9999_O0002"]})
    assert result["unresolved_messages"][0]["impact_scope"] == "paper"
    assert result["observations"][0]["v3_grade"] == "C"


def test_slash_in_reported_season_keeps_existing_management_note_semantics(fx):
    message = "management A9999_E01_A02//wheat/autumn 2001 / spring 2002 conflict/n_input: source_pending: period unresolved"
    result = v.triage(fx.folder, {"blockers": [message]})
    assert result["observations"][1]["v3_grade"] == "B"
    assert result["summary"]["management_core_pending_reasons"] == {"period unresolved": ["A9999_E01_A02"]}


def add_comparison(fx):
    comp = {"comparison_id": "CMP 1", "treatment_arm_id": "A9999_E01_A02", "control_arm_id": "A9999_E01_A01"}
    fixtures.write(fx.folder / "comparisons.csv", [comp])
    return comp


def test_period_mismatch_does_not_block_common_period_pair(fx):
    add_comparison(fx)
    message = "management CMP 1: " + routing.PERIOD_MISMATCH
    result = v.triage(fx.folder, {"blockers": [message]})
    pair = next(p for p in result["pairs"] if p["treatment_obs_id"] == "A9999_O0002")
    assert pair["pair_grade"] == "B"
    m = result["unresolved_messages"][0]
    assert m["observation_ids"] == ["A9999_O0005"] and m["pair_ids"] == []
    assert m["impact_scope"] == "comparison" and m["disposition"] == "comparison_pending"
    check_links(result)


def test_comparison_gap_blocks_both_arms_only_not_shared_control_neighbors(fx):
    add_comparison(fx)
    arms = v.read_csv(fx.folder / "treatment_arms.csv")
    arms[2]["n_fertilizer_reported"] = "100"
    fixtures.write(fx.folder / "treatment_arms.csv", arms)
    message = "management CMP 1: residue_only not established while management dimensions remain unknown"
    result = v.triage(fx.folder, {"blockers": [message]})
    pairs = {p["treatment_obs_id"]: p for p in result["pairs"]}
    assert pairs["A9999_O0002"]["pair_grade"] == "C"
    assert pairs["A9999_O0003"]["pair_grade"] == "B"
    assert all(r["v3_grade"] == "B" for r in result["observations"][:3])
    assert result["unresolved_messages"][0]["pair_ids"] == [pairs["A9999_O0002"]["pair_id"]]
    assert next(r for r in result["summary"]["root_causes"] if r["rule"] == "comparison_pending")["severity"] == "grade_c"
    check_links(result)


@pytest.mark.parametrize("members", ['["NT1", "NT2"]', "NT1; NT2", "NT1|NT2"])
def test_comparison_route_uses_explicit_scope_members(members):
    data = {"treatment_arms": [{"arm_id": a} for a in ["NT1", "NT2", "CT1", "CT2"]],
            "arm_scopes": [{"scope_id": "NTs", "member_arm_ids": members},
                           {"scope_id": "CTs", "member_arm_ids": '["CT1", "CT2"]'}],
            "arm_observations": [{"arm_observation_id": "a", "arm_id": "NTs"},
                                 {"arm_observation_id": "b", "arm_id": "CTs"}],
            "comparisons": [{"comparison_id": "C1", "treatment_arm_id": "NT1", "control_arm_id": "CT1"}]}
    route = routing.comparison_route("management C1: unknown management dimensions", data)
    pair = {"treatment_obs_id": "a", "control_obs_id": "b"}
    assert routing.affected_pairs(route, [pair], data) == [pair]
    data["arm_scopes"][0]["member_arm_ids"] = "unknown"
    assert routing.affected_pairs(route, [pair], data) == []


def test_stale_period_mismatch_retains_conservative_fallback(fx):
    add_comparison(fx)
    rows = v.read_csv(fx.folder / "arm_observations.csv")
    fixtures.write(fx.folder / "arm_observations.csv", rows[:4])
    result = v.triage(fx.folder, {"blockers": ["management CMP 1: " + routing.PERIOD_MISMATCH]})
    assert result["observations"][0]["v3_grade"] == "C"
    assert result["unresolved_messages"][0]["disposition"] == "grade_c"


def test_comparison_root_escalates_when_later_message_blocks_a_pair(fx):
    fixtures.write(fx.folder / "comparisons.csv", [
        {"comparison_id": "A9999_C01", "treatment_arm_id": "A9999_E01_A03", "control_arm_id": "A9999_E01_A01"},
        {"comparison_id": "A9999_C02", "treatment_arm_id": "A9999_E01_A02", "control_arm_id": "A9999_E01_A01"},
    ])
    result = v.triage(fx.folder, {"blockers": [f"management A9999_C0{i}: unresolved management dimensions" for i in (1, 2)]})
    roots = [r for r in result["summary"]["root_causes"] if r["rule"] == "comparison_pending"]
    assert len(roots) == 1 and roots[0]["severity"] == "grade_c" and roots[0]["count"] == 2


@pytest.mark.parametrize("reported_missing", [10, 11])
def test_missing_management_slots_are_localized_only_if_counts_reconcile(fx, reported_missing):
    records = [{"arm_id": a, "measurement_year": "2001", "crop_name": "wheat", "season_label": "", "dimension": d}
               for a in ["A9999_E01_A01", "A9999_E01_A02", "A9999_E01_A03"] for d in DIMENSIONS]
    (fx.folder / "management_evidence.json").write_text(json.dumps({"records": records}), encoding="utf-8")
    message = f"management evidence missing {reported_missing} arm/period/dimension slots; first-year values cannot cover unrecorded periods"
    result = v.triage(fx.folder, {"blockers": [message]})
    assert result["observations"][0]["v3_grade"] == ("B" if reported_missing == 10 else "C")
    assert result["observations"][4]["v3_grade"] == "C"
    if reported_missing == 10:
        assert result["unresolved_messages"][0]["observation_ids"] == ["A9999_O0005"]
    check_links(result)


@pytest.mark.parametrize("message", [
    "A9999_E01: study_designs source pending: manager not reported",
    "baseline A9999_E01.baseline_ph: source-bound value/unit/timing evidence required; legacy value not approved",
    "formula source pending A9999_O0002: zero-N reference unspecified",
    "treatment_arms.A9999_E01_A02.soil_inversion: metadata has not been reviewed",
])
def test_actual_unresolved_evidence_keeps_c(fx, message):
    result = v.triage(fx.folder, {"blockers": [message]})
    assert result["observations"][1]["v3_grade"] == "C"
    check_links(result)


def test_error_stays_c_even_if_coverage_wording_is_familiar(fx):
    fixtures.write(fx.folder / "source_inventory.csv", [{"source_id": "T1", "arm_observation_ids": "A9999_O0002"}])
    result = v.triage(fx.folder, {"errors": ["T1: in-scope source not fully extracted/reviewed"]})
    assert result["observations"][1]["v3_grade"] == "C"
    assert result["summary"]["structure_valid"] is False
