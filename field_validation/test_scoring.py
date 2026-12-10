import unittest
from .score import decide


class ScoringTests(unittest.TestCase):
    def test_context_only_does_not_turn_a_verified_negative_into_a_failure(self):
        c=dict(t={"mean":4.9},c={},contrast="ineligible",scope="context")
        ref=dict(checks=[c],sources=[],complete=True,paper_result="negative")
        a=dict(i=0,t_id="context",means_units=True,uncertainty_n=True,context=True)
        review=dict(checks=[a],coverage=[],reverse=[],negative_valid=True)
        obs={"context":dict(mean_value=4.9)}
        score=decide(ref,review,dict(census=[],reverse=[]),obs,{},set(),[])
        self.assertEqual(score["status"],"provisional_pass")
        c["scope"]="target"
        self.assertIn("negative_not_verified",decide(ref,review,dict(census=[],reverse=[]),obs,{},set(),[])["reasons"])

    def test_documented_abstention_is_not_a_missed_quantitative_anchor(self):
        c=dict(t={"mean":None},c={"mean":None},contrast="ineligible")
        a=dict(i=0,t_id=None,c_id=None,pair_id=None,context=True,means_units=True,uncertainty_n=True)
        ref=dict(checks=[c],sources=[],complete=True,paper_result="negative")
        review=dict(checks=[a],coverage=[],reverse=[],negative_valid=True)
        score=decide(ref,review,dict(census=[],reverse=[]),{},{},set(),[])
        self.assertEqual(score["status"],"provisional_pass")

    def test_negative_effect_does_not_erase_measured_outcomes(self):
        c=dict(t={"mean":1},c={"mean":1},contrast="strict")
        a=dict(i=0,t_id="a",c_id="b",pair_id="x",means_units=True,uncertainty_n=True,context=True,direction=True,class_ok=True)
        source=dict(source="table",status="read",decision="target")
        ref=dict(checks=[c],sources=[dict(role="target")],complete=True,paper_result="negative")
        observations={"a":{"mean_value":1},"b":{"mean_value":1}}
        pairs={"x":dict(treatment_arm_observation_id="a",control_arm_observation_id="b",observation_id="x",contrast="strict")}
        result=decide(ref,dict(checks=[a],coverage=[dict(i=0,covered=True,source_key="table")],reverse=[]),
                      dict(census=[source],reverse=[]),observations,pairs,{"x"},[])
        self.assertEqual(result["paper_result"],"positive")
        self.assertEqual(result["status"],"provisional_pass")

    def test_reversed_pair_cannot_pass(self):
        c=dict(t={"mean":5},c={"mean":4},contrast="strict")
        a=dict(i=0,t_id="a",c_id="b",pair_id="x",means_units=True,uncertainty_n=True,context=True,direction=True,class_ok=True)
        obs={"a":{"mean_value":5},"b":{"mean_value":4}}
        bad={"x":dict(treatment_arm_observation_id="b",control_arm_observation_id="a",contrast="strict")}
        result=decide(dict(checks=[c],sources=[],complete=True,paper_result="positive"),
                      dict(checks=[a],reverse=[],coverage=[]),dict(census=[],reverse=[]),obs,bad,set(),[])
        self.assertEqual(result["status"],"fail")


if __name__=="__main__":unittest.main()
