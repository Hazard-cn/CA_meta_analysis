"""A source-supported arm identity does not certify its inversion attribute."""
import copy
import json

import pytest

import test_v31 as fixtures
from test_v31_linkage import fx
from test_v31_field_eligibility import design, check_fields
import v3_triage as v
from management_contract import FORMAT, _period


def setup_identity(fx):
    study = design(fx)
    source = study["evidence"][0]
    arms = v.read_csv(fx.folder / "treatment_arms.csv")
    names, metadata, records = [], [], []
    for i, arm in enumerate(arms):
        category = arm["tillage_category"]
        name = "conventional tillage" if category == "CT" else "no tillage"
        label = f"T{i+1}"
        arm.update(arm_label_reported=label, tillage_name_reported=name, soil_inversion="unclear")
        quote = f"{label}: {name}"
        evidence = {**source, "source_quote": quote}
        names.append({"arm_id": arm["arm_id"], "label_value": label, "reported_name": label,
                      "status": "source_resolved_as_reported", "reviewer": "fixture", "evidence": [evidence]})
        metadata.append({"table": "treatment_arms", "record_id": arm["arm_id"], "field": "soil_inversion",
                         "normalized_value": "unclear", "review_status": "unresolved"})
        periods = {_period(r) for r in v.read_csv(fx.folder / "arm_observations.csv") if r["arm_id"] == arm["arm_id"]}
        for year, crop, season in periods:
            records.append({"arm_id": arm["arm_id"], "measurement_year": year, "crop_name": crop, "season_label": season,
                            "dimension": "tillage_operations", "status": "reported", "value_reported": quote, "source": evidence})
    fixtures.write(fx.folder / "treatment_arms.csv", arms)
    fixtures.write(fx.folder / "metadata_evidence.csv", metadata)
    context = {"format": "ca_source_context_evidence_1", "paper_id": "A9999", "arm_names": names, "study_designs": [study]}
    management = {"format": FORMAT, "paper_id": "A9999", "semantic_contract_version": 1, "coverage_status": "complete", "records": records}
    save(fx, context, management)
    return context, management


def save(fx, context, management):
    (fx.folder / "source_context_evidence.json").write_text(json.dumps(context), encoding="utf-8")
    (fx.folder / "management_evidence.json").write_text(json.dumps(management), encoding="utf-8")


def run(fx):
    return v.triage(fx.folder, {"blockers": ["treatment_arms.A9999_E01_A02.soil_inversion: metadata has not been reviewed"]})


def test_independent_author_identity_retains_unknown_inversion_as_field_hold(fx, tmp_path):
    setup_identity(fx)
    before = v.read_csv(fx.folder / "treatment_arms.csv")
    result = run(fx)
    assert result["pairs"][0]["pair_grade"] == "B"
    field = result["field_restrictions"][0]
    assert field["field"] == "soil_inversion" and field["raw_value"] == "unclear"
    assert field["value_usable"] is False and "inversion_subgroup" in field["blocked_uses"]
    assert v.read_csv(fx.folder / "treatment_arms.csv") == before
    assert all(a["soil_inversion_certified"] is False for a in result["treatment_identity"]["arms"])
    v.write_outputs(result, tmp_path / "out")
    assert json.loads((tmp_path / "out/v3_treatment_identity.json").read_text()) == result["treatment_identity"]
    check_fields(result)


@pytest.mark.parametrize("fault", ["name_pending", "label_mismatch", "category_mismatch", "name_not_in_quote",
    "unbound_name", "negated_name", "negated_suffix", "null_evidence", "null_components",
    "bad_name_hash", "missing_metadata", "inversion_mismatch", "explicit_inversion"])
def test_unresolved_identity_is_not_downgraded_by_a_tillage_label(fx, fault):
    ctx, mg = setup_identity(fx)
    name = ctx["arm_names"][1]
    arms = v.read_csv(fx.folder / "treatment_arms.csv")
    if fault == "name_pending": name["status"] = "source_pending"
    elif fault == "label_mismatch": name["label_value"] = "wrong label"
    elif fault == "category_mismatch": arms[1]["tillage_category"] = "CT"
    elif fault == "name_not_in_quote": name["evidence"][0]["source_quote"] = "T2 was studied."
    elif fault == "unbound_name": name["evidence"][0]["source_quote"] = "T2 was studied. T1: no tillage."
    elif fault == "negated_name": name["evidence"][0]["source_quote"] = "T2: not no tillage"
    elif fault == "negated_suffix": name["evidence"][0]["source_quote"] = "T2: no tillage was not used."
    elif fault == "null_evidence": name["evidence"] = None
    elif fault == "null_components": name.update(status="source_components", components=None)
    elif fault == "bad_name_hash": name["evidence"][0]["page_image_sha256"] = "wrong"
    elif fault == "missing_metadata": (fx.folder / "metadata_evidence.csv").write_text("table,record_id,field\n", encoding="utf-8")
    elif fault == "inversion_mismatch": arms[1]["soil_inversion"] = ""
    elif fault == "explicit_inversion": arms[1]["soil_inversion"] = "yes"
    fixtures.write(fx.folder / "treatment_arms.csv", arms)
    save(fx, ctx, mg)
    result = run(fx)
    assert result["observations"][1]["v3_grade"] == "C"
    assert not result["field_restrictions"]


@pytest.mark.parametrize("fault", ["pending", "missing", "wrong_period", "duplicate", "bad_hash", "opposite",
    "value_negated", "source_negated", "wrong_paper", "physical_mixed_negation", "physical_contradiction"])
def test_period_evidence_must_be_unique_reported_and_consistent(fx, fault):
    ctx, mg = setup_identity(fx)
    row = next(r for r in mg["records"] if r["arm_id"] == "A9999_E01_A02" and r["measurement_year"] == "2001")
    if fault == "pending": row["status"] = "source_pending"
    elif fault == "missing": mg["records"].remove(row)
    elif fault == "wrong_period": row["measurement_year"] = "1999"
    elif fault == "duplicate": mg["records"].append(copy.deepcopy(row))
    elif fault == "bad_hash": row["source"] = {**row["source"], "page_image_sha256": "wrong"}
    elif fault == "opposite": row["value_reported"] = "CT conventional tillage"
    elif fault == "value_negated": row["value_reported"] = "T2: no tillage was not used"
    elif fault == "source_negated": row["source"] = {**row["source"], "source_quote": "T2: no tillage was not used"}
    elif fault == "wrong_paper": mg["paper_id"] = "A0000"
    elif fault == "physical_mixed_negation": row["source"] = {**row["source"], "source_quote": "T2 plots were not inverted but ploughed."}
    else: row["source"] = {**row["source"], "source_quote": "T2: no tillage. T2 plots were inverted."}
    save(fx, ctx, mg)
    result = run(fx)
    assert result["pairs"][0]["pair_grade"] == "C"
    assert result["field_restrictions"][0]["dependency_blocked_pair_ids"]
    check_fields(result)


@pytest.mark.parametrize("method,notes", [("calculated", ""), ("", ""),
    ("direct_table", "Calculated using soil inversion classification.")])
def test_identity_does_not_resolve_mean_derivation_dependencies(fx, method, notes):
    setup_identity(fx)
    rows = v.read_csv(fx.folder / "arm_observations.csv")
    for row in rows:
        row["extraction_notes"] = ""
    rows[1].update(extraction_method=method, extraction_notes=notes)
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    result = run(fx)
    assert result["observations"][1]["v3_grade"] == "C"
    assert result["pairs"][0]["pair_grade"] == "C"
    check_fields(result)


def test_unresolved_comparator_blocks_pair_even_if_treatment_identity_is_known(fx):
    ctx, mg = setup_identity(fx)
    ctx["arm_names"][0]["status"] = "source_pending"
    save(fx, ctx, mg)
    result = run(fx)
    assert result["observations"][1]["v3_grade"] == "B"
    assert result["pairs"][0]["pair_grade"] == "C"
    field = result["field_restrictions"][0]
    assert not field["dependency_blocked_observation_ids"] and field["dependency_blocked_pair_ids"]
    pending = next(p for p in result["pending"] if p["reason"].startswith("field_dependency_unresolved:") and p["pair_count"])
    assert json.loads(pending["message_ids"]) and json.loads(pending["field_restriction_ids"])
    check_fields(result)


@pytest.mark.parametrize("valid", [True, False])
def test_constructed_factorial_name_needs_explicit_tillage_component(valid, fx):
    ctx, mg = setup_identity(fx)
    arms = v.read_csv(fx.folder / "treatment_arms.csv")
    arms[1].update(arm_label_reported="NT + S", tillage_name_reported="no tillage (NT)")
    name = ctx["arm_names"][1]
    name.update(label_value="NT + S", status="source_components", display_label_is_constructed=True,
                components=[{"reported_token": "NT", "role": "tillage" if valid else "arbitrary code"}, {"reported_token": "S", "role": "residue"}])
    name["evidence"][0]["source_quote"] = "Treatments: no tillage (NT), conventional tillage (CT), straw retained (S)."
    fixtures.write(fx.folder / "treatment_arms.csv", arms)
    for row in mg["records"]:
        if row["arm_id"] == arms[1]["arm_id"]:
            row.update(value_reported="NT no tillage", source={**name["evidence"][0]})
    save(fx, ctx, mg)
    result = run(fx)
    assert result["pairs"][0]["pair_grade"] == ("B" if valid else "C")


def test_marginal_identity_needs_every_explicit_member(fx):
    ctx, mg = setup_identity(fx)
    fixtures.write(fx.folder / "arm_scopes.csv", [{"scope_id": "A9999_S01", "scope_type": "marginal_mean",
                   "member_arm_ids": '["A9999_E01_A02", "A9999_E01_A03"]'}])
    rows = v.read_csv(fx.folder / "arm_observations.csv")
    rows[1]["arm_id"] = "A9999_S01"
    fixtures.write(fx.folder / "arm_observations.csv", rows)
    ctx["arm_names"][2]["status"] = "source_pending"
    save(fx, ctx, mg)
    result = run(fx)
    assert result["observations"][1]["v3_grade"] == "C"
    check_fields(result)


def test_known_identity_does_not_override_cointervention_or_other_scientific_c(fx):
    setup_identity(fx)
    arms = v.read_csv(fx.folder / "treatment_arms.csv")
    arms[1]["n_fertilizer_reported"] = "0"
    fixtures.write(fx.folder / "treatment_arms.csv", arms)
    result = run(fx)
    assert all(p["pair_grade"] == "C" and "cointervention_differs" in p["pair_c_reasons"] for p in result["pairs"])
    check_fields(result)
