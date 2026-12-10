import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from field_extract_scoped.estimands import annotate


class EstimandTests(unittest.TestCase):
    def test_rotation_does_not_enter_tillage_and_conditional_means_remain_separate(self):
        comparison=dict(comparison_id="one",comparison_notes="Previous crop differs")
        pair=dict(comparison_id="one",treatment_arm_observation_id="a",control_arm_observation_id="b",
                  treatment_label="Rotation",control_label="Continuous",outcome_metric="grain",
                  crop_name="maize",season_label="year 1")
        cells=[dict(arm_observation_id=i,background="shared",value_raw="4",uncertainty_value=None) for i in ("a","b")]
        tables=dict(arm_observations=cells,comparisons=[comparison],pair_candidates=[pair],
                    meta_review_queue=[dict(pair)],review=[])
        verdict=dict(decisions=[dict(key="one",evidence="Page 3, prior crops explicitly differed",
            intervention="rotation",tillage_alone="excluded",alternative="conditional",design="randomized")])
        with tempfile.TemporaryDirectory() as tmp,patch("field_extract_scoped.estimands.visual_request",return_value=verdict),patch("field_extract_scoped.estimands.source_inputs",return_value=[]):
            annotate({"id":"sample"},{},{},tables,10,Path(tmp))
            row=tables["meta_inputs"][0]
            self.assertEqual((row["analysis_set"],row["analysis_role"]),("rotation","conditional_sensitivity"))
            self.assertFalse(row["has_arm_error_and_n"])
            cells[0]["value_raw"]="4 | Paired use held: unresolved source unit"
            annotate({"id":"sample"},{},{},tables,10,Path(tmp))
            self.assertEqual(tables["meta_inputs"],[])
            self.assertEqual(len(tables["pair_candidates"]),1)
