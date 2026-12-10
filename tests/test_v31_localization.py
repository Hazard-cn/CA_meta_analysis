"""Outcome retrieval is advisory; absence, ambiguity and grading stay separate."""
import copy
import json
import sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import v3_localize_outcomes as loc
from v3_compare_localization import compare, pages_from


def make_pdf(tmp_path, pages, name="paper.pdf"):
    path = tmp_path / name
    with fitz.open() as doc:
        for items in pages:
            page = doc.new_page(width=600, height=800)
            for x, y, text, size in items:
                page.insert_text((x, y), text, fontsize=size)
        doc.save(path)
    return path


def standard(tmp_path, abstract="We evaluated grain yield.", body="Table 1\nGrain yield of wheat", keywords="Wheat", title="Tillage effects on grain yield"):
    return make_pdf(tmp_path, [[(40, 130, title, 18), (240, 250, "A B S T R A C T", 11),
        (240, 275, abstract, 10), (40, 275, "Keywords:", 10), (40, 290, keywords, 10),
        (40, 430, "1. Introduction", 12)], [(40, 130, body, 11)]])


def test_geometry_separates_keywords_and_abstract(tmp_path):
    result = loc.localize(standard(tmp_path, keywords="Soil organic carbon"), "P")
    assert "Soil organic carbon" not in result["front_matter"]["abstract"]["text"]
    assert any(h["family"] == "SOC" and h["section"] == "keywords" for h in result["hints"])
    assert not any(h["family"] == "SOC" and h["section"] == "abstract" for h in result["hints"])
    assert result["front_matter"]["title"]["text"] == "Tillage effects on grain yield"


def test_full_text_finds_family_absent_from_all_front_sections(tmp_path):
    result = loc.localize(standard(tmp_path, body="Table 2\nSoil organic carbon stock"), "P")
    soc = next(r for r in result["coverage"] if r["family"] == "SOC")
    assert soc["status"] == "full_text_added_family" and soc["body_candidate_pages"] == [2]
    assert all(r["discovery_route"] == "full_text_fallback" for r in result["locations"] if r["family"] == "SOC")


def test_absent_abstract_does_not_exclude_any_family(tmp_path):
    path = make_pdf(tmp_path, [[(40, 130, "Unlabelled paper", 18)], [(40, 130, "Soil moisture content", 11)]])
    result = loc.localize(path, "P")
    assert result["front_matter"]["abstract"]["status"] == "not_located"
    assert next(r for r in result["coverage"] if r["family"] == "SWC")["body_candidate_pages"] == [2]
    assert len(result["coverage"]) == len(loc.load_config()["families"])


@pytest.mark.parametrize("text,family,flag", [
    ("Total carbon and organic matter", "SOC", "total_c_or_som_requires_existing_scientific_conditions"),
    ("Rice equivalent yield REY", "Yield", "grain_yield_vs_equivalent_system_or_biomass_unresolved"),
    ("Net returns and economic profitability", "Cost", "cost_vs_returns_or_profitability_unresolved"),
    ("Water productivity", "WUE", "formula_denominator_and_reference_required"),
    ("Nitrogen use efficiency", "NUE", "formula_denominator_and_reference_required"),
    ("CO2 emission", "CE/SCE/CO2", "field_vs_incubation_and_co2_equivalent_unresolved"),
])
def test_related_terms_are_not_scientifically_mapped(tmp_path, text, family, flag):
    result = loc.localize(standard(tmp_path, body=text), "P")
    hit = next(c for c in result["locations"] if c["family"] == family and c["page"] == 2)
    assert flag in hit["meaning_checks"]
    assert "outcome_id" not in hit and "grade" not in hit
    assert result["source_accuracy_verified"] is False and result["analysis_ready"] is False


def test_negated_measurement_is_retained_as_a_search_cue_only(tmp_path):
    result = loc.localize(standard(tmp_path, abstract="Soil organic carbon was not measured."), "P")
    hint = next(h for h in result["hints"] if h["family"] == "SOC")
    assert "explicit_nonmeasurement_or_nonreporting_mention" in hint["meaning_checks"]
    assert next(r for r in result["coverage"] if r["family"] == "SOC")["reported_or_absent_certified"] is False


def test_unknown_background_role_not_turned_into_measured_outcome(tmp_path):
    result = loc.localize(standard(tmp_path, abstract="Labour cost constrains farming."), "P")
    hint = next(h for h in result["hints"] if h["family"] == "Cost")
    assert hint["role"] == "mention_role_unresolved"


def test_objective_cue_cannot_promote_unrelated_background_sentence(tmp_path):
    result = loc.localize(standard(tmp_path, abstract="Labour cost constrains farming. We evaluated grain yield."), "P")
    hint = next(h for h in result["hints"] if h["family"] == "Cost" and h["section"] == "abstract")
    assert hint["role"] == "mention_role_unresolved"
    assert hint["matched_excerpts"] == ["Labour cost constrains farming."]


def test_effect_direction_and_significance_do_not_drive_ranking(tmp_path):
    scores = []
    for i, conclusion in enumerate(("increased significantly by 50%", "decreased by 2%", "did not differ")):
        path = make_pdf(tmp_path, [[(40, 130, "Grain yield " + conclusion, 11)]], name=f"{i}.pdf")
        result = loc.localize(path, "P")
        scores.append([(r["family"], r["score"]) for r in result["locations"]])
    assert scores[0] == scores[1] == scores[2]


def test_reference_only_hit_does_not_count_as_body_evidence(tmp_path):
    path = make_pdf(tmp_path, [[(40, 130, "A paper", 18)], [(40, 130, "References", 12),
        (40, 160, "Smith 2020. Soil organic carbon.", 11)]])
    result = loc.localize(path, "P")
    assert any(c["family"] == "SOC" for c in result["locations"])
    assert not next(r for r in result["coverage"] if r["family"] == "SOC")["body_candidate_pages"]


def test_mention_is_not_claimed_as_actual_table_location(tmp_path):
    result = loc.localize(standard(tmp_path, body="Grain yield was reported in Table 8."), "P")
    hit = next(c for c in result["locations"] if c["page"] == 2 and c["family"] == "Yield")
    assert hit["locators"] == [{"label": "Table 8", "relation": "cross_reference_only"}]


def test_no_text_page_retained_for_visual_route(tmp_path):
    path = make_pdf(tmp_path, [[]])
    result = loc.localize(path, "P")
    assert result["fallback_review_pages"] == [1] and result["all_input_pages_retained"]
    assert not result["scan_pages"][0]["image_reviewed"]


def test_hyphenated_line_break_and_ligature_normalization():
    assert loc.normal("water use effi-\nciency ﬁeld") == "water use efficiency field"


def test_word_boundaries_do_not_match_soc_inside_other_words():
    assert loc.terms_in("association", loc.lexicon(loc.load_config())["SOC"]) == []


def test_pdf_and_config_unchanged_and_outputs_deterministic(tmp_path):
    path = standard(tmp_path)
    config = copy.deepcopy(loc.load_config())
    before, config_before = loc.digest(path), copy.deepcopy(config)
    first = loc.localize(path, "P", config)
    second = loc.localize(path, "P", config)
    assert first == second and config == config_before and loc.digest(path) == before
    assert first["changes_to_scope_grades_values_or_reading_plan"] is False


def test_new_output_required_and_source_locations_preserved(tmp_path):
    result = loc.localize(standard(tmp_path), "P")
    out = tmp_path / "output"
    loc.write_outputs(result, out)
    with pytest.raises(FileExistsError):
        loc.write_outputs(result, out)
    saved = json.loads((out / "v3_localization.json").read_text(encoding="utf-8"))
    assert saved == result
    assert all(c["source_locations"] and c["bbox"] for c in saved["locations"])


def test_fingerprint_mismatch_rejected(tmp_path):
    folder = tmp_path / "P"
    (folder / "source").mkdir(parents=True)
    pdf = make_pdf(tmp_path, [[]])
    (folder / "source/render_manifest.json").write_text(json.dumps({"pdf": str(pdf), "pdf_sha256": "wrong"}), encoding="utf-8")
    (folder / "papers.csv").write_text("paper_id,source_pdf_sha256\nP,wrong\n", encoding="utf-8")
    with pytest.raises(ValueError, match="fingerprints"):
        loc.paper_input(folder)


@pytest.mark.parametrize("raw,expected", [("2", [2]), ("1-3;5", [1, 2, 3, 5]), ("2,4", [2, 4]),
    ("3-1", []), ("99", []), ("page unknown", []), ("", [])])
def test_reference_page_parser_does_not_guess(raw, expected):
    assert pages_from(raw, 8) == expected


def test_compare_counts_page_overlap_without_claiming_source_identity(tmp_path):
    result = loc.localize(standard(tmp_path, body="Soil organic carbon"), "P")
    obs = [{"arm_observation_id": "O1", "v3_scope": "in_scope", "v3_family": "SOC", "source_pdf_page": "2", "table_figure_id": "Table 99"}]
    rows, unknown = compare(result, {"image_pages": [1]}, obs)
    assert not unknown and rows[0]["fallback_added_page"] and not rows[0]["baseline_image_page"]
    assert rows[0]["interpretation"] == "page_overlap_only_not_source_identity_or_correctness"


def test_dependency_locations_do_not_establish_independent_n(tmp_path):
    result = loc.localize(standard(tmp_path, body="There were four replicates. Standard errors are shown."), "P")
    assert {d["dependency"] for d in result["dependency_locations"]} >= {"design_and_independent_n", "reported_uncertainty"}
    assert all(d["binding_status"] == "locator_only_not_bound_to_any_observation" for d in result["dependency_locations"])


def test_short_last_title_line_is_preserved(tmp_path):
    path = make_pdf(tmp_path, [[(40, 130, "Long-term crop", 18), (40, 155, "productivity", 18),
        (40, 250, "Abstract", 11), (40, 275, "An experiment was conducted.", 10), (40, 400, "1. Introduction", 12)]])
    result = loc.localize(path, "P")
    assert result["front_matter"]["title"]["text"] == "Long-term crop productivity"


def test_fragmented_abstract_heading_across_native_blocks():
    def unit(i, x, y, text):
        line = {"line_id": str(i), "bbox": [x, y, x+len(text)*5, y+10], "raw_text": text, "font_size": 10}
        return {"unit_id": str(i), "page": 1, "bbox": line["bbox"], "lines": [line], "raw_text": text, "font_size": 10}
    units = [unit(1, 200, 250, "a"), unit(2, 210, 250, "b"), unit(3, 220, 250, "s      t      r      a      c      t"),
             unit(4, 200, 280, "We measured grain yield."), unit(5, 40, 400, "1. Introduction")]
    front = loc.front_matter(units, [{"height": 800}])
    assert "grain yield" in front["abstract"]["text"]


def test_title_fragments_with_small_vertical_offsets_read_left_to_right():
    units = []
    for i, (x, y, text, size) in enumerate([(40, 130.4, "Effects on crop", 18), (180, 130, "yield", 18),
                                           (40, 250, "Abstract", 10), (40, 280, "An experiment.", 10)]):
        line = {"line_id": str(i), "bbox": [x, y, x+len(text)*6, y+size], "raw_text": text, "font_size": size}
        units.append({"unit_id": str(i), "page": 1, "lines": [line], **line})
    assert loc.front_matter(units, [{"height": 800}])["title"]["text"] == "Effects on crop yield"


def test_abstract_result_page_is_retained_as_a_low_priority_location(tmp_path):
    result = loc.localize(standard(tmp_path), "P")
    page = next(r for r in result["page_suggestions"] if r["family"] == "Yield" and r["page"] == 1)
    assert page["suggestion_basis"] == "text_hit"
    assert page["rank"] > next(r["rank"] for r in result["page_suggestions"] if r["family"] == "Yield" and r["page"] == 2)


def test_page_continuation_is_explicitly_unconfirmed(tmp_path):
    path = make_pdf(tmp_path, [[(40, 700, "Soil organic carbon was greater", 11)], [(40, 130, "than the comparison value.", 11)]])
    result = loc.localize(path, "P")
    suggestion = next(r for r in result["page_suggestions"] if r["family"] == "SOC" and r["page"] == 2)
    assert suggestion["suggestion_basis"] == "possible_page_continuation" and suggestion["evidence_pages"] == [1]
    assert not any(c["family"] == "SOC" and c["page"] == 2 for c in result["locations"])
    assert next(r for r in result["coverage"] if r["family"] == "SOC")["body_candidate_pages"] == [1]


def test_seed_mass_alias_requires_definition_check(tmp_path):
    result = loc.localize(standard(tmp_path, body="Table 2\nWeight of seeds (g per square metre)"), "P")
    hit = next(c for c in result["locations"] if c["family"] == "Yield" and c["page"] == 2)
    assert "seed_mass_vs_area_yield_definition_required" in hit["meaning_checks"]


def test_cli_refuses_output_inside_source_tree(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    output = source / "new_output"
    monkeypatch.setattr(sys, "argv", ["localize", "--input-dir", str(source), "--output-dir", str(output)])
    with pytest.raises(SystemExit):
        loc.main()
    assert not output.exists()


def test_cli_writes_advisory_without_touching_inputs(tmp_path, monkeypatch):
    folder = tmp_path / "P"
    (folder / "source").mkdir(parents=True)
    pdf = standard(tmp_path)
    sha = loc.digest(pdf)
    manifest = folder / "source/render_manifest.json"
    manifest.write_text(json.dumps({"pdf": str(pdf), "pdf_sha256": sha}), encoding="utf-8")
    paper = folder / "papers.csv"
    paper.write_text("paper_id,source_pdf_sha256\nP,"+sha+"\n", encoding="utf-8")
    before = {str(p): loc.digest(p) for p in (pdf, paper, manifest)}
    output = tmp_path / "advisory"
    monkeypatch.setattr(sys, "argv", ["localize", "--input-dir", str(folder), "--output-dir", str(output)])
    assert loc.main() == 0
    assert all(loc.digest(p) == h for p, h in before.items())
    assert json.loads((output / "P/v3_localization.json").read_text(encoding="utf-8"))["advisory_only"]
