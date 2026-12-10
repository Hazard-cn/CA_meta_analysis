"""Synthetic dependency labels test identities, not scientific independence."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dependency_contract import dependency_issues_by_comparison, dependency_review_blockers, validate_dependency_contract


def comparison(cid, treatment, control, shared="", multiarm="M1", paper="P1", experiment="E1"):
    return dict(comparison_id=cid, paper_id=paper, experiment_id=experiment,
                treatment_arm_id=treatment, control_arm_id=control,
                shared_control_id=shared, multiarm_set_id=multiarm)


class DependencyContractTests(unittest.TestCase):
    def test_consistent_shared_control_passes_without_mutation(self):
        rows = [comparison("C1", "T1", "C", "S1"), comparison("C2", "T2", "C", "S1")]
        original = copy.deepcopy(rows)
        self.assertEqual(dependency_issues_by_comparison(rows), {"C1": [], "C2": []})
        self.assertEqual(rows, original)

    def test_same_control_split_is_rejected_for_every_comparison(self):
        rows = [comparison("C1", "T1", "C", "S1"), comparison("C2", "T2", "C", "S2")]
        issues = dependency_issues_by_comparison(rows)
        self.assertTrue(all(any("conflicting grouping" in msg for msg in items) for items in issues.values()))

    def test_missing_shared_identifier_marks_all_participating_comparisons(self):
        rows = [comparison("C1", "T1", "C", "S1"), comparison("C2", "T2", "C")]
        self.assertTrue(all(dependency_issues_by_comparison(rows).values()))

    def test_one_shared_identifier_cannot_alias_different_controls(self):
        rows = [comparison("C1", "T1", "C1", "S1"), comparison("C2", "T2", "C2", "S1")]
        self.assertTrue(any("different experiment/control" in issue for issue in validate_dependency_contract(rows)))

    def test_shared_identifier_cannot_cross_experiments_in_same_paper(self):
        rows = [comparison("C1", "T1", "C1", "S1", "M1"), comparison("C2", "T2", "C2", "S1", "M2", experiment="E2")]
        self.assertTrue(any("different experiment/control" in issue for issue in validate_dependency_contract(rows)))

    def test_cross_paper_reuse_is_source_blocker_not_structural_error(self):
        rows = [comparison("C1", "T1", "C1", "S1", "M1"), comparison("C2", "T2", "C2", "S1", "M2", paper="P2", experiment="E2")]
        self.assertEqual(validate_dependency_contract(rows), [])
        self.assertEqual(len(dependency_review_blockers(rows)), 2)
        self.assertTrue(all(dependency_issues_by_comparison(rows).values()))

    def test_connected_multiarm_split_is_rejected(self):
        rows = [comparison("C1", "T1", "C", "S1", "M1"), comparison("C2", "T2", "C", "S1", "M2")]
        self.assertTrue(any("connected comparisons have conflicting" in issue for issue in validate_dependency_contract(rows)))

    def test_connected_chain_can_have_different_control_arms(self):
        rows = [comparison("C1", "A", "B", "S1"), comparison("C2", "B", "C", "S2")]
        self.assertEqual(validate_dependency_contract(rows), [])

    def test_disconnected_factorial_contrasts_can_share_multiarm_set(self):
        rows = [comparison("C1", "A", "B", "S1"), comparison("C2", "C", "D", "S2")]
        self.assertEqual(validate_dependency_contract(rows), [])

    def test_multiarm_cross_experiment_is_rejected(self):
        rows = [comparison("C1", "T1", "C1"), comparison("C2", "T2", "C2", experiment="E2")]
        self.assertTrue(any("crosses paper/experiment" in issue for issue in validate_dependency_contract(rows)))

    def test_connected_missing_multiarm_is_rejected(self):
        rows = [comparison("C1", "A", "B", "S1", ""), comparison("C2", "B", "C", "S2", "M1")]
        self.assertTrue(all(dependency_issues_by_comparison(rows).values()))

    def test_single_comparison_requires_no_dependency_labels(self):
        self.assertEqual(validate_dependency_contract([comparison("C1", "T", "C", "", "")]), [])


if __name__ == "__main__":
    unittest.main()
