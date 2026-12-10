"""Cross-source regression fixtures; these do not establish source accuracy."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import test_validation as fixtures
from evidence_contract import SIDECAR_HEADERS
from merge_validate import merge
from validate_extraction import read_csv, validate_paper

PACKAGE = Path(__file__).resolve().parents[1]
csv_write, modify = fixtures.csv_write, fixtures.modify


class SourceLinkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="source_link_test_", dir=PACKAGE / "tests")
        self.base = Path(self.temp.name)
        self.paper = fixtures.complete_fixture(self.base / "papers")

    def tearDown(self):
        assert self.base.resolve().is_relative_to((PACKAGE / "tests").resolve())
        self.temp.cleanup()

    def report(self):
        return validate_paper(self.paper)

    def add_page_two(self):
        (self.paper / "source/pages/page_0002.png").write_bytes(b"SYNTHETIC SECOND PAGE")
        path = self.paper / "paper_review.json"
        review = json.loads(path.read_text())
        review.update(pdf_page_count=2, reviewed_pdf_pages=[1, 2])
        path.write_text(json.dumps(review), encoding="utf-8")
        path = self.paper / "source/render_manifest.json"
        manifest = json.loads(path.read_text())
        manifest["page_count"] = 2
        manifest["pages"].append({"page": 2, "image": "pages/page_0002.png", "text": "text/page_0002.txt"})
        path.write_text(json.dumps(manifest), encoding="utf-8")

    def corroboration_fixture(self):
        self.add_page_two()
        header, rows, _ = read_csv(self.paper / "source_inventory.csv")
        rows.append(dict(rows[0], source_id="SRC2", source_pdf_page="2", table_figure_id="Abstract",
                         source_kind="text", evidence_image="source/pages/page_0002.png"))
        csv_write(self.paper / "source_inventory.csv", header, rows)
        link = dict(source_id="SRC2", arm_observation_id="A9999-O1", source_role="corroborating_mean",
                    reported_value="1.0", unit_reported="kg ha-1", source_locator="PDF 2 Abstract yield sentence",
                    evidence_image="source/pages/page_0002.png", review_status="reviewed", reviewer="reader",
                    notes="Repeated source report of the same observation, not another observation.")
        csv_write(self.paper / "observation_source_links.csv", SIDECAR_HEADERS["observation_source_links"], [link])

    def secondary_sd_fixture(self):
        bundle = fixtures.ValidationTests.digitization_fixture(self, printed_mean=True)
        self.add_page_two()
        modify(self.paper, "arm_observations", "source_pdf_page", "2")
        modify(self.paper, "observation_evidence", "evidence_image", "source/pages/page_0002.png")
        modify(self.paper, "observation_evidence", "source_locator", "PDF 2 Text paragraph")
        header, rows, _ = read_csv(self.paper / "source_inventory.csv")
        rows[0].update(source_pdf_page="2", evidence_image="source/pages/page_0002.png")
        rows.append(dict(rows[0], source_id="SRC-SD", source_pdf_page="1", table_figure_id="Figure 1",
                         source_kind="figure_digitized", evidence_image="figure_bundle/panel.png"))
        csv_write(self.paper / "source_inventory.csv", header, rows)
        return bundle

    def test_old_output_without_optional_sidecar_still_completes(self):
        self.assertFalse((self.paper / "observation_source_links.csv").exists())
        self.assertTrue(self.report()["extraction_complete"], self.report())

    def test_valid_printed_mean_with_separate_graph_sd_completes(self):
        self.secondary_sd_fixture()
        report = self.report()
        self.assertTrue(report["extraction_complete"], report)
        self.assertEqual(report["row_counts"]["arm_observations"], 1)
        self.assertFalse(report["source_accuracy_verified"])
        self.assertFalse(report["analysis_ready"])

    def test_secondary_graph_wrong_figure_is_not_a_bypass(self):
        self.secondary_sd_fixture()
        modify(self.paper, "source_inventory", "table_figure_id", "Figure 2", 1)
        self.assertTrue(any("inventory table/figure" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_wrong_page_is_not_a_bypass(self):
        self.secondary_sd_fixture()
        modify(self.paper, "source_inventory", "source_pdf_page", "2", 1)
        self.assertTrue(any("inventory source kind" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_wrong_year_still_fails_numeric_chain(self):
        self.secondary_sd_fixture()
        modify(self.paper, "arm_observations", "measurement_year", "2021")
        self.assertTrue(any("graph year differs" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_matching_wrong_inventory_and_log_figure_still_fails(self):
        self.secondary_sd_fixture()
        modify(self.paper, "source_inventory", "table_figure_id", "Figure 2", 1)
        modify(self.paper, "digitization_log", "table_figure_id", "Figure 2")
        self.assertTrue(any("point source locator disagrees" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_wrong_sd_still_fails_numeric_chain(self):
        self.secondary_sd_fixture()
        modify(self.paper, "arm_observations", "uncertainty_value", "5")
        self.assertTrue(any("core uncertainty_value differs" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_changed_bundle_is_still_recomputed(self):
        bundle = self.secondary_sd_fixture()
        with (bundle / "raw_points_independent.csv").open("a", encoding="utf-8") as handle:
            handle.write("changed")
        self.assertTrue(any("changed bundle file" in issue for issue in self.report()["blockers"]))

    def test_secondary_graph_without_explicit_digitized_uncertainty_fails(self):
        self.secondary_sd_fixture()
        modify(self.paper, "observation_digitization_links", "uncertainty_source", "printed")
        self.assertTrue(any("inventory source kind" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_wrong_digitization_reference_fails(self):
        self.secondary_sd_fixture()
        modify(self.paper, "observation_digitization_links", "digitization_id", "OTHER")
        self.assertTrue(any("inventory source kind" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_log_must_refer_back_to_the_same_observation(self):
        self.secondary_sd_fixture()
        modify(self.paper, "digitization_log", "arm_observation_ids", "UNKNOWN")
        self.assertTrue(any("inventory source kind" in issue for issue in self.report()["errors"]))

    def test_secondary_graph_does_not_replace_primary_mean_inventory(self):
        self.secondary_sd_fixture()
        header, rows, _ = read_csv(self.paper / "source_inventory.csv")
        csv_write(self.paper / "source_inventory.csv", header, rows[1:])
        self.assertTrue(any("primary mean location" in issue for issue in self.report()["blockers"]))

    def test_valid_corroboration_keeps_one_core_observation(self):
        self.corroboration_fixture()
        report = self.report()
        self.assertTrue(report["extraction_complete"], report)
        self.assertEqual(report["row_counts"]["arm_observations"], 1)

    def test_corroboration_without_explicit_sidecar_still_fails(self):
        self.corroboration_fixture()
        (self.paper / "observation_source_links.csv").unlink()
        self.assertTrue(any("inventory source page" in issue for issue in self.report()["errors"]))

    def test_conflicting_corroborating_value_is_rejected(self):
        self.corroboration_fixture()
        modify(self.paper, "observation_source_links", "reported_value", "1.00000000001")
        self.assertTrue(any("reported_value differs" in issue for issue in self.report()["errors"]))

    def test_nonfinite_corroborating_value_is_rejected(self):
        self.corroboration_fixture()
        for value in ("NaN", "Inf", "", "not numeric"):
            with self.subTest(value=value):
                modify(self.paper, "observation_source_links", "reported_value", value)
                self.assertTrue(any("reported_value differs" in issue for issue in self.report()["errors"]))

    def test_corroborating_unit_mismatch_is_rejected(self):
        self.corroboration_fixture()
        modify(self.paper, "observation_source_links", "unit_reported", "t ha-1")
        self.assertTrue(any("unit_reported differs" in issue for issue in self.report()["errors"]))

    def test_standardized_core_mean_cannot_use_reported_corroboration(self):
        self.corroboration_fixture()
        modify(self.paper, "observation_evidence", "value_scale", "standard")
        self.assertTrue(any("requires value_scale=reported" in issue for issue in self.report()["errors"]))

    def test_orphan_corroboration_is_rejected(self):
        self.corroboration_fixture()
        for field, value in (("source_id", "UNKNOWN"), ("arm_observation_id", "UNKNOWN")):
            with self.subTest(field=field):
                original = read_csv(self.paper / "observation_source_links.csv")[1][0][field]
                modify(self.paper, "observation_source_links", field, value)
                self.assertTrue(any("orphan" in issue for issue in self.report()["errors"]))
                modify(self.paper, "observation_source_links", field, original)

    def test_duplicate_corroboration_is_rejected(self):
        self.corroboration_fixture()
        header, rows, _ = read_csv(self.paper / "observation_source_links.csv")
        csv_write(self.paper / "observation_source_links.csv", header, rows + rows)
        self.assertTrue(any("duplicate source/observation" in issue for issue in self.report()["errors"]))

    def test_unreviewed_corroboration_does_not_unlock_mismatches(self):
        self.corroboration_fixture()
        modify(self.paper, "observation_source_links", "review_status", "pending")
        report = self.report()
        self.assertTrue(any("corroborating source not reviewed" in issue for issue in report["blockers"]))
        self.assertTrue(any("inventory source page" in issue for issue in report["errors"]))

    def test_corroboration_without_reviewer_does_not_complete(self):
        self.corroboration_fixture()
        modify(self.paper, "observation_source_links", "reviewer", "")
        self.assertTrue(any("corroborating source not reviewed" in issue for issue in self.report()["blockers"]))

    def test_corroboration_must_be_linked_by_inventory(self):
        self.corroboration_fixture()
        modify(self.paper, "source_inventory", "arm_observation_ids", "", 1)
        self.assertTrue(any("must be linked" in issue for issue in self.report()["errors"]))

    def test_corroboration_image_must_match_its_inventory_source(self):
        self.corroboration_fixture()
        modify(self.paper, "observation_source_links", "evidence_image", "source/pages/page_0001.png")
        self.assertTrue(any("evidence_image differs" in issue for issue in self.report()["errors"]))

    def test_corroboration_requires_locator_and_supported_role(self):
        self.corroboration_fixture()
        modify(self.paper, "observation_source_links", "source_locator", "")
        self.assertTrue(any("source_locator missing" in issue for issue in self.report()["blockers"]))
        modify(self.paper, "observation_source_links", "source_role", "independent_mean")
        self.assertTrue(any("only corroborating_mean" in issue for issue in self.report()["errors"]))

    def test_graphical_estimate_cannot_claim_printed_corroboration_role(self):
        self.corroboration_fixture()
        modify(self.paper, "source_inventory", "source_kind", "figure_digitized", 1)
        self.assertTrue(any("must be a printed source" in issue for issue in self.report()["errors"]))

    def test_corroboration_does_not_replace_primary_mean_inventory(self):
        self.corroboration_fixture()
        header, rows, _ = read_csv(self.paper / "source_inventory.csv")
        csv_write(self.paper / "source_inventory.csv", header, rows[1:])
        self.assertTrue(any("primary mean location" in issue for issue in self.report()["blockers"]))

    def test_merge_preserves_optional_source_links_without_duplicate_observations(self):
        self.corroboration_fixture()
        output = self.base / "merged"
        report = merge(self.paper.parent, output, PACKAGE / "codebook")
        self.assertTrue(report["exported"], report)
        self.assertEqual(len(read_csv(output / "arm_observations.csv")[1]), 1)
        self.assertEqual(read_csv(output / "observation_source_links.csv")[1],
                         read_csv(self.paper / "observation_source_links.csv")[1])

    def test_known_sd_with_unreadable_cap_retains_type_and_blocks_completion(self):
        fixtures.ValidationTests.digitization_fixture(self)
        modify(self.paper, "arm_observations", "uncertainty_value", "")
        modify(self.paper, "observation_evidence", "uncertainty_scale", "none")
        modify(self.paper, "observation_evidence", "uncertainty_unit", "")
        modify(self.paper, "observation_digitization_links", "uncertainty_source", "unavailable")
        report = self.report()
        self.assertTrue(report["structure_valid"], report["errors"])
        self.assertFalse(report["extraction_complete"])
        self.assertTrue(any("uncertainty_source remains unavailable" in issue for issue in report["blockers"]))
        self.assertEqual(read_csv(self.paper / "arm_observations.csv")[1][0]["uncertainty_type"], "SD")


if __name__ == "__main__":
    unittest.main()
