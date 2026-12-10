"""Definition workflow regressions; synthetic fixtures are not source evidence."""
import copy
import json
from pathlib import Path
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_abstract_scope_v27 as fixtures
from abstract_scope import freeze_abstract_capsule, sha256, validate_abstract_output
from source_definition_contract import validate_source_definition_reviews
from validate_extraction import validate_paper


class SourceDefinitionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.AbstractScopeTests()
        self.fixture.setUp()
        self.root = self.fixture.root
        self.folder = self.fixture.complete_output(pending=True)
        self.decision = json.loads((self.folder / "abstract_scope_decision.json").read_text(encoding="utf-8"))
        self.target = {k: self.decision["targets"][0][k] for k in ("family", "source_term", "role")}
        self.review = {"target": self.target, "status": "source_resolved_as_reported",
                       "reviewer": "fixture-reader", "reported_definition": {
                           "reported_name": "Grain yield", "measurement_object": "Harvested grain",
                           "quantity_basis": "Mass per harvested area"},
                       "ontology_mapping_status": "represented_as_reported", "evidence": [{
                           "physical_page": 1, "locator": "Table 1, grain yield",
                           "source_quote": "Grain yield was measured.",
                           "page_image": "source/pages/page_0001.png",
                           "page_image_sha256": sha256(self.folder / "source/pages/page_0001.png")}],
                       "remaining_source_fields": [], "retained_unmapped_observation_ids": []}
        self.obj = {"format": "ca_source_definition_reviews_1", "paper_id": self.folder.name,
                    "decision_sha256": sha256(self.folder / "abstract_scope_decision.json"),
                    "source_pdf_sha256": self.decision["source_pdf_sha256"],
                    "analysis_ready": False, "source_accuracy_verified": False,
                    "analysis_policy_notes": ["Choose later analytical model separately."],
                    "reviews": [self.review]}

    def tearDown(self):
        self.fixture.tearDown()

    def write(self):
        (self.folder / "source_definition_reviews.json").write_text(json.dumps(self.obj), encoding="utf-8")

    def result(self):
        self.write()
        return validate_abstract_output(self.folder)

    def reject(self):
        result = self.result()
        self.assertTrue(result["errors"])
        self.assertEqual(result["pending_families"], ["Yield"])
        self.assertFalse(result["source_definition_review"]["retained_unmapped_observation_ids"])

    def test_source_known_resolves_exact_target_without_changing_frozen_decision(self):
        before = sha256(self.folder / "abstract_scope_decision.json")
        result = self.result()
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["pending_families"], [])
        self.assertEqual(result["original_pending_families"], ["Yield"])
        self.assertEqual(sha256(self.folder / "abstract_scope_decision.json"), before)
        self.assertFalse(validate_paper(self.folder)["analysis_ready"])

    def test_teacher_approved_flag_does_not_resolve(self):
        self.obj["reviews"] = []
        self.obj["teacher_approved"] = True
        result = self.result()
        self.assertTrue(result["blockers"])

    def test_approval_status_rejected(self):
        self.review["status"] = "teacher_approved"
        self.reject()

    def test_missing_evidence_rejected(self):
        self.review["evidence"] = []
        self.reject()

    def test_missing_quote_rejected(self):
        self.review["evidence"][0]["source_quote"] = ""
        self.reject()

    def test_wrong_paper_rejected(self):
        self.obj["paper_id"] = "A0000"
        self.reject()

    def test_wrong_pdf_rejected(self):
        self.obj["source_pdf_sha256"] = "0" * 64
        self.reject()

    def test_wrong_decision_rejected(self):
        self.obj["decision_sha256"] = "0" * 64
        self.reject()

    def test_wrong_target_rejected(self):
        self.target["source_term"] = "Other yield"
        self.reject()

    def test_duplicate_target_rejected(self):
        self.obj["reviews"].append(copy.deepcopy(self.review))
        self.reject()

    def test_changed_image_rejected(self):
        (self.folder / "source/pages/page_0001.png").write_bytes(b"changed")
        self.reject()

    def test_different_page_image_even_with_matching_hash_rejected(self):
        other = self.folder / "different.png"
        other.write_bytes(b"different")
        self.review["evidence"][0].update(page_image="different.png", page_image_sha256=sha256(other))
        self.reject()

    def test_absolute_image_path_rejected(self):
        self.review["evidence"][0]["page_image"] = str(self.folder / "source/pages/page_0001.png")
        self.reject()

    def test_parent_escape_rejected(self):
        self.review["evidence"][0]["page_image"] = "../A9999/source/pages/page_0001.png"
        self.reject()

    def test_same_family_second_target_stays_pending(self):
        verified = {"paper_id": self.folder.name, "targets": copy.deepcopy(self.decision["targets"]),
                    "decision_sha256": self.obj["decision_sha256"], "source_pdf_sha256": self.obj["source_pdf_sha256"]}
        second = copy.deepcopy(verified["targets"][0])
        second["source_term"] = "Rice equivalent yield"
        verified["targets"].append(second)
        self.write()
        result = validate_source_definition_reviews(self.folder, verified)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["resolved_targets"]), 1)
        self.assertEqual([t["source_term"] for t in result["pending_targets"]], ["Rice equivalent yield"])

    def test_field_uncertainty_keeps_its_own_blocker(self):
        self.review["remaining_source_fields"] = [{"field": "sampling_depth", "status": "source_pending", "reason": "Two conflicting source descriptions."}]
        result = self.result()
        self.assertEqual(result["pending_families"], [])
        self.assertEqual(result["errors"], [])
        self.assertIn("sampling_depth", result["blockers"][0])

    def test_not_reported_retained_without_inventing_field_value(self):
        self.review["remaining_source_fields"] = [{"field": "price_year", "status": "not_reported", "reason": "Not reported in the checked methods."}]
        result = self.result()
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["source_definition_review"]["remaining_source_fields"][0]["status"], "not_reported")

    def test_analysis_notes_cannot_remove_source_pending(self):
        self.review["status"] = "source_pending"
        self.review["reason"] = "Definition cannot be determined."
        result = self.result()
        self.assertTrue(result["blockers"])
        self.assertEqual(result["source_definition_review"]["analysis_policy_notes"], self.obj["analysis_policy_notes"])

    def test_copied_capsule_preserves_source_resolution(self):
        self.write()
        target = self.root / "copied" / self.folder.name
        shutil.copytree(self.folder, target)
        freeze_abstract_capsule(self.folder, target)
        self.fixture.evidence.rename(self.root / "unavailable_original")
        result = validate_abstract_output(target)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["blockers"], [])
        (target / "source_definition_reviews.json").rename(target / "removed_review.json")
        self.assertEqual(validate_abstract_output(target)["pending_families"], ["Yield"])

    def test_source_review_without_frozen_scope_is_rejected(self):
        from test_validation import complete_fixture
        folder = complete_fixture(self.root / "legacy")
        (folder / "source_definition_reviews.json").write_text(json.dumps(self.obj), encoding="utf-8")
        self.assertTrue(validate_abstract_output(folder)["errors"])

    def unmapped(self):
        from test_validation import modify, read_csv
        for field in ("outcome_id", "outcome_domain", "outcome_name_standard", "outcome_metric"):
            modify(self.folder, "arm_observations", field, "")
        row = read_csv(self.folder / "arm_observations.csv")[1][0]
        self.review["ontology_mapping_status"] = "unmapped_as_reported"
        self.review["retained_unmapped_observation_ids"] = [row["arm_observation_id"]]
        self.review["observation_bindings"] = [{k: row[k] for k in ("arm_observation_id", "outcome_name_reported", "value_raw", "unit_reported", "source_pdf_page", "table_figure_id", "source_row_or_text")}]

    def test_real_contract_keeps_unmapped_values_and_holds_analysis(self):
        self.unmapped()
        self.write()
        before = (self.folder / "arm_observations.csv").read_bytes()
        report = validate_paper(self.folder)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["blockers"], [])
        self.assertTrue(report["extraction_complete"])
        self.assertTrue(report["analysis_holds"])
        self.assertFalse(report["analysis_ready"])
        self.assertEqual((self.folder / "arm_observations.csv").read_bytes(), before)

    def test_unmapped_binding_to_nonexistent_id_rejected(self):
        self.unmapped()
        self.review["retained_unmapped_observation_ids"] = ["A9999-missing"]
        self.review["observation_bindings"][0]["arm_observation_id"] = "A9999-missing"
        self.reject()

    def test_unmapped_binding_to_other_reported_name_rejected(self):
        self.unmapped()
        self.review["reported_definition"]["reported_name"] = "Soil total carbon"
        self.reject()

    def test_unmapped_binding_changed_value_rejected(self):
        self.unmapped()
        self.review["observation_bindings"][0]["value_raw"] = "999"
        self.reject()

    def test_unmapped_binding_cannot_keep_standardized_outcome_id(self):
        from test_validation import modify
        self.unmapped()
        modify(self.folder, "arm_observations", "outcome_id", "FP01")
        self.reject()

    def test_unmapped_binding_requires_observation_page_evidence(self):
        from test_validation import modify
        self.unmapped()
        modify(self.folder, "arm_observations", "source_pdf_page", "2")
        self.review["observation_bindings"][0]["source_pdf_page"] = "2"
        self.reject()

    def test_prepare_revision_preserves_resolution_without_changing_original(self):
        from prepare_revision import prepare_revision
        self.write()
        before = sha256(self.folder / "source_definition_reviews.json")
        target = self.root / "revision" / self.folder.name
        prepare_revision(self.folder, target, "synthetic source")
        result = validate_abstract_output(target)
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["pending_families"], [])
        self.assertEqual(sha256(target / "source_definition_reviews.json"), before)
        self.assertEqual(sha256(self.folder / "source_definition_reviews.json"), before)


if __name__ == "__main__":
    unittest.main()
