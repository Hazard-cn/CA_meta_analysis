"""Unavailable covariates never become approved values or missing pair inputs."""
import hashlib
import json

import pytest

import test_v31 as fixtures
from test_v31_linkage import check_links, fx
import v3_triage as v


def direct_observations(fx):
    rows = v.read_csv(fx.folder / "arm_observations.csv")
    for row in rows:
        row["extraction_method"] = "direct_table"
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    return rows


def design(fx):
    direct_observations(fx)
    experiments = v.read_csv(fx.folder / "experiments.csv")
    experiments[0].update(randomized="yes", experimental_unit="field plot")
    fixtures.write(fx.folder / "experiments.csv", experiments)
    fixtures.write(fx.folder / "papers.csv", [{"paper_id": "A9999", "source_pdf_sha256": "frozen_pdf"}])
    path = fx.folder / "source/pages/page_0002.png"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"frozen synthetic page fixture")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (fx.folder / "source/render_manifest.json").write_text(json.dumps({"pdf_sha256": "frozen_pdf", "pages": [
        {"page": 2, "image": "pages/page_0002.png", "image_sha256": digest}]}), encoding="utf-8")
    record = {"experiment_id": "A9999_E01", "status": "source_pending", "reviewer": "fixture",
              "reason": "Random allocation is explicit; the actual manager of the plots is not explicitly identified.",
              "design": "station_field_experiment", "allocation": "randomized complete blocks; four replicates",
              "management_actor": "not_reported", "setting": "research farm",
              "evidence": [{"physical_page": 2, "locator": "Methods", "source_pdf_sha256": "frozen_pdf",
                            "page_image": "source/pages/page_0002.png", "page_image_sha256": digest,
                            "source_quote": "The field experiment used a randomized complete block design with four replicates."}]}
    return record


def save_design(fx, record):
    (fx.folder / "source_context_evidence.json").write_text(json.dumps({"format": "ca_source_context_evidence_1",
        "paper_id": "A9999", "study_designs": [record]}), encoding="utf-8")
    return "A9999_E01: study_designs source pending: " + record["reason"]


def check_fields(result):
    check_links(result)
    fields = {f["restriction_id"]: f for f in result["field_restrictions"]}
    for field in fields.values():
        assert field["value_usable"] is False and field["field_status"] == "unavailable"
        assert any(field["restriction_id"] in json.loads(p["field_restriction_ids"]) for p in result["pending"])
        assert field["message_ids"]
    for pair in result["pairs"]:
        for fid in json.loads(pair["field_restriction_ids"]):
            assert pair["pair_id"] in fields[fid]["pair_ids"]


@pytest.mark.parametrize("field", ["baseline_ph", "baseline_soc_value", "baseline_total_n", "baseline_available_p_value", "baseline_available_k_value"])
def test_unverified_baseline_is_disabled_but_direct_means_remain_b(fx, field):
    rows = direct_observations(fx)
    experiments = v.read_csv(fx.folder / "experiments.csv")
    experiments[0][field] = "6.2"
    fixtures.write(fx.folder / "experiments.csv", experiments)
    message = f"baseline A9999_E01.{field}: source-bound value/unit/timing evidence required; legacy value not approved"
    result = v.triage(fx.folder, {"blockers": [message]})
    assert result["observations"][1]["v3_grade"] == "B"
    assert result["pairs"][0]["pair_grade"] == "B"
    assert result["field_restrictions"][0]["raw_value"] == "6.2"
    assert [{k: r[k] for k in old} for old, r in zip(rows, result["observations"])] == rows
    check_fields(result)


@pytest.mark.parametrize("method,notes", [("calculated", ""), ("", ""), ("direct_table", "Calculated from initial SOC and final SOC.")])
def test_derived_or_unknown_mean_dependency_stays_c(fx, method, notes):
    rows = direct_observations(fx)
    for row in rows:
        row["extraction_notes"] = ""
    rows[1].update(extraction_method=method, extraction_notes=notes)
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    result = v.triage(fx.folder, {"blockers": ["baseline A9999_E01.baseline_soc_value: source review pending"]})
    assert result["observations"][1]["v3_grade"] == "C"
    assert "field_dependency_unresolved" in result["pairs"][0]["pair_c_reasons"]
    assert result["field_restrictions"][0]["dependency_blocked_observation_ids"] == ["A9999_O0002"]
    assert result["field_restrictions"][0]["dependency_blocked_pair_ids"] == [result["pairs"][0]["pair_id"]]
    assert any(p["reason"].startswith("field_dependency_unresolved:") and json.loads(p["message_ids"])
               for p in result["pending"])
    check_fields(result)


def test_unassigned_auxiliary_baseline_is_not_guessed_into_an_experiment(fx):
    direct_observations(fx)
    fixtures.write(fx.folder / "context_table_text_values.csv", [{"side_id": "A9999_X1", "category": "baseline",
                   "column": "SOC", "value_raw": "1.2", "page": "2"}])
    result = v.triage(fx.folder, {"blockers": ["baseline reconciliation A9999_X1: auxiliary baseline_soc_value needs explicit experiment/depth/timing disposition"]})
    field = result["field_restrictions"][0]
    assert field["experiment_id"] == "" and field["owner_table"] == "context_table_text_values"
    assert result["pairs"][0]["pair_grade"] == "B"
    assert next(p for p in result["pending"] if "field" in p["issue_levels"])["pages"] == "2;4"
    check_fields(result)


@pytest.mark.parametrize("message", [
    "baseline reconciliation absent: auxiliary baseline_ph needs explicit experiment/depth/timing disposition",
    "baseline A9999_E01.baseline_bulk_density: source review pending",
    "baseline A9999_E01.baseline_ph: brand new unsupported failure",
    "experiments.A9999_E01.number_blocks: metadata has not been reviewed",
    "treatment_arms.A9999_E01_A02.soil_inversion: metadata has not been reviewed",
    "arm_observations.A9999_O0002.soil_depth_top_cm: metadata has not been reviewed",
    "formula source pending A9999_O0002: zero-N reference unspecified",
])
def test_critical_or_unrecognized_gap_still_blocks(fx, message):
    direct_observations(fx)
    result = v.triage(fx.folder, {"blockers": [message]})
    assert result["observations"][1]["v3_grade"] == "C"
    assert not result["field_restrictions"]


def test_source_bound_randomized_trial_needs_no_invented_manager(fx):
    record = design(fx)
    message = save_design(fx, record)
    result = v.triage(fx.folder, {"blockers": [message]})
    assert result["observations"][1]["v3_grade"] == "B"
    field = result["field_restrictions"][0]
    assert field["field"] == "management_actor" and field["raw_value"] == "not_reported"
    assert field["source_pages"] == ["2"]
    assert "management_actor_subgroup" in field["blocked_uses"]
    check_fields(result)


def test_generic_unclear_design_requires_actor_to_be_the_only_design_gap(fx):
    record = design(fx)
    record.update(status="source_resolved_as_reported", design="other",
                  setting="Research field experiment; station ownership is not reported.")
    save_design(fx, record)
    result = v.triage(fx.folder, {"blockers": ["A9999_E01: study design remains unclear"]})
    assert result["pairs"][0]["pair_grade"] == "B"
    check_fields(result)


@pytest.mark.parametrize("filename", ["papers.csv", "context_table_text_values.csv"])
def test_unreadable_extra_field_evidence_cannot_release_pairs(fx, filename):
    record = design(fx)
    save_design(fx, record)
    (fx.folder / filename).write_bytes(b"\xff\xfe\x81")
    message = ("A9999_E01: study_designs source pending: " + record["reason"] if filename == "papers.csv" else
               "baseline reconciliation A9999_X1: auxiliary baseline_ph needs explicit experiment/depth/timing disposition")
    result = v.triage(fx.folder, {"blockers": [message]})
    assert result["observations"][1]["v3_grade"] == "C" and not result["field_restrictions"]


@pytest.mark.parametrize("bad", ["no_randomization", "negated_quote", "missing_evidence", "bad_hash", "observational",
                                 "missing_allocation", "missing_setting", "negated_setting", "other_confounding",
                                 "other_unknown", "unknown_unit", "annotated_unknown_unit", "core_not_randomized"])
def test_manager_rule_requires_design_and_bound_evidence(fx, bad):
    record = design(fx)
    if bad == "no_randomization": record["allocation"] = "not randomized block design"
    elif bad == "negated_quote": record["evidence"][0]["source_quote"] = "The experiment did not use a randomized block design."
    elif bad == "missing_evidence": record["evidence"] = []
    elif bad == "bad_hash": record["evidence"][0]["page_image_sha256"] = "wrong"
    elif bad == "observational": record["design"] = "farmer_observation"
    elif bad == "missing_allocation": record["allocation"] = "unclear"
    elif bad == "missing_setting": record["setting"] = "unknown"
    elif bad == "negated_setting": record["setting"] = "Not a research farm"
    elif bad == "other_confounding": record["reason"] += " Cointervention imbalance remains unresolved."
    elif bad == "other_unknown": record["reason"] += " Outcome units are not reported."
    else:
        experiments = v.read_csv(fx.folder / "experiments.csv")
        experiments[0]["experimental_unit" if bad in {"unknown_unit", "annotated_unknown_unit"} else "randomized"] = (
            "plot unit not specified" if bad == "annotated_unknown_unit" else "unclear")
        fixtures.write(fx.folder / "experiments.csv", experiments)
    result = v.triage(fx.folder, {"blockers": [save_design(fx, record)]})
    assert result["observations"][1]["v3_grade"] == "C"
    assert not result["field_restrictions"]


def test_manager_flag_does_not_establish_cointervention_balance(fx):
    record = design(fx)
    arms = v.read_csv(fx.folder / "treatment_arms.csv")
    arms[1]["n_fertilizer_reported"] = "0"
    fixtures.write(fx.folder / "treatment_arms.csv", arms)
    result = v.triage(fx.folder, {"blockers": [save_design(fx, record)]})
    assert all(p["pair_grade"] == "C" and "cointervention_differs" in p["pair_c_reasons"] for p in result["pairs"])
    check_fields(result)


@pytest.mark.parametrize("field", ["latitude", "longitude"])
def test_coordinate_gap_disables_external_linkage_without_changing_values(fx, field):
    direct_observations(fx)
    result = v.triage(fx.folder, {"blockers": [f"experiments.A9999_E01.{field}: raw DMS coordinate anomaly remains unresolved"]})
    assert result["pairs"][0]["pair_grade"] == "B"
    assert "climate_lookup" in result["field_restrictions"][0]["blocked_uses"]


def test_adoption_year_hold_does_not_infer_duration(fx):
    rows = direct_observations(fx)
    result = v.triage(fx.folder, {"blockers": ["treatment_arms.A9999_E01_A02.arm_established_year: metadata has not been reviewed"]})
    assert result["observations"][0]["v3_field_restriction_ids"] == "[]"
    assert result["pairs"][0]["pair_grade"] == "B"
    assert "adoption_duration_derivation" in result["field_restrictions"][0]["blocked_uses"]
    assert [{k: r[k] for k in old} for old, r in zip(rows, result["observations"])] == rows


def test_multiple_messages_share_one_field_hold_and_csv_links(fx, tmp_path):
    direct_observations(fx)
    messages = ["baseline A9999_E01.baseline_ph: source review pending",
                "baseline A9999_E01.baseline_ph: missing timing"]
    result = v.triage(fx.folder, {"blockers": messages})
    assert len(result["field_restrictions"]) == 1
    assert len(result["field_restrictions"][0]["message_ids"]) == 2
    v.write_outputs(result, tmp_path / "result")
    rows = v.read_csv(tmp_path / "result/v3_field_restrictions.csv")
    assert rows[0]["value_usable"] == "false" and len(json.loads(rows[0]["message_ids"])) == 2
    check_fields(result)


def test_errors_and_missing_means_are_not_downgraded(fx):
    rows = direct_observations(fx)
    rows[1]["mean_value"] = ""
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    result = v.triage(fx.folder, {"blockers": ["baseline A9999_E01.baseline_ph: source review pending"],
                                 "errors": ["baseline A9999_E01.baseline_ph: source mismatch"]})
    assert result["observations"][1]["v3_grade"] == "C"
    assert "mean_missing" in result["observations"][1]["v3_c_reasons"]
    assert any(r.startswith("validation_error:") for r in result["observations"][0]["v3_c_reasons"].split(";"))
    check_fields(result)


def test_covariate_hold_never_establishes_total_carbon_is_organic(fx):
    rows = direct_observations(fx)
    rows[1].update(outcome_name_reported="Total C", outcome_metric="concentration", unit_reported="g kg-1",
                   mean_value="20", soil_depth_top_cm="0", soil_depth_bottom_cm="10")
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    result = v.triage(fx.folder, {"blockers": ["baseline A9999_E01.baseline_ph: source review pending",
        "A9999_O0002: outcome candidate requires ontology review; reported definition remains preserved"]})
    assert result["observations"][1]["v3_grade"] == "C"
    assert "total_carbon_requires_inorganic_evidence" in result["observations"][1]["v3_c_reasons"]
