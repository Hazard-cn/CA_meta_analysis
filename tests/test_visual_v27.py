import unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import test_visual_v26 as fixtures

class ScopedCompletenessTests(unittest.TestCase):
    def setUp(self):
        self.base=fixtures.VisualV26Tests()
        self.base.setUp()
        self.fx=self.base.fx
        self.excluded=self.base.excluded
        self.validate_visual=self.base.validate_visual
    def tearDown(self):
        self.base.tearDown()
    def test_false_old_global_flag_with_verified_only_excluded_panels(self):
        self.excluded()
        self.fx.review(visual_positions_complete=False)
        errors, blockers, _ = self.validate_visual()
        self.assertEqual(errors,[])
        self.assertEqual(blockers,[])

    def test_false_flag_does_not_waive_target_panel(self):
        self.fx.review(visual_positions_complete=False)
        self.assertTrue(any('visual_positions_complete' in x for x in self.validate_visual()[1]))

    def test_false_flag_does_not_waive_missing_page_review(self):
        self.excluded()
        self.fx.review(visual_positions_complete=False)
        self.fx.edit('visual_page_review','review_status','pending')
        self.assertTrue(any('visual_positions_complete' in x for x in self.validate_visual()[1]))

if __name__=='__main__': unittest.main()
