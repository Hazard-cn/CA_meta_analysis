import tempfile
import unittest
from pathlib import Path

import fitz

from .figure_ingest import figure_arm_index, point_arm
from .replay_ingest import refresh_evidence
from .rescope_article import label_states
from .util import sha256


class RegionEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pdf = Path(tmp.name)/'source.pdf'
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((35, 45), 'Elsewhere on the page 82.6')
            page.insert_text((35, 155), 'Local value 37.4')
            doc.save(pdf)
        self.asset = dict(kind='table', region_id='grid_a', physical_page=1,
                          source_bbox_points=[20, 120, 300, 180], native_region_text='\ufffd' * 10)
        self.bundle = dict(pdf_path=str(pdf), pdf_sha256=sha256(pdf), assets=[self.asset],
                           sources=[dict(kind='native_pdf_text', physical_page=1, text='82.6 37.4')])

    def check(self, value):
        row = dict(data_location_type='table', source_region_id='grid_a_b_a',
                   physical_page=1, mean_value=value, flag_codes=['H01'])
        return refresh_evidence(row, self.bundle)

    def test_repair_stays_in_original_region_and_uses_closest_parent(self):
        self.assertNotIn('H01', self.check(37.4)['flag_codes'])
        self.assertIn('H01', self.check(82.6)['flag_codes'])
        self.assertEqual(self.asset['original_native_region_text'], '\ufffd' * 10)
        self.assertEqual(self.asset['region_text_check'], 'pdf_clip')

    def test_real_missing_digit_is_not_rescued_by_page(self):
        self.asset['native_region_text'] = 'Reported value 13.7'
        self.assertIn('H01', self.check(37.4)['flag_codes'])
        self.assertNotIn('region_text_check', self.asset)

    def test_unusable_coordinates_or_foreign_pdf(self):
        self.bundle['pdf_sha256'] = 'wrong'
        with self.assertRaises(ValueError):
            self.check(37.4)
        self.asset['source_bbox_points'] = None
        self.assertIn('H01', self.check(37.4)['flag_codes'])


class FigureArmTests(unittest.TestCase):
    def setUp(self):
        self.inv = dict(treatment_arms=[], assets=[])

    def add(self, label, experiment='local'):
        arm = dict(arm_id=str(len(self.inv['treatment_arms'])), arm_label_reported=label,
                   experiment_id=experiment, arm_estimand_type='factorial_cell')
        self.inv['treatment_arms'].append(arm)
        return arm

    def bind(self, legend, panel='', **point):
        lookup = figure_arm_index(self.inv, 'F42')
        return point_arm(self.inv, lookup, legend, panel, point, 'Yield')[0]

    def test_signed_factor_and_reordered_axes(self):
        positive = self.add('Spring-X+-Q2')
        negative = self.add('Spring-X−-Q2')
        self.assertIs(self.bind('Spring-X⁺', 'Q²'), positive)
        self.assertIs(self.bind('Q²', category='Spring-X⁻'), negative)
        self.assertIsNone(self.bind('Spring-X⁺', 'Q³'))
        self.assertIsNone(label_states('Plant-R+-L8')['residue'])

    def test_conflict_is_not_an_alias(self):
        self.add('alpha-beta')
        self.assertIsNone(self.bind('alpha', 'beta', treatment='other'))
        self.add('gamma')
        self.assertIsNone(self.bind('alpha', 'beta', treatment='gamma'))
        self.assertIsNone(self.bind('alpha', 'beta', category='gamma'))
        self.add('beta-alpha')
        self.assertIsNone(self.bind('alpha', 'beta'))

    def test_category_treatment_and_local_experiment_scope(self):
        self.add('north', 'foreign')
        self.inv['assets'] = [dict(kind='figure', table_figure_id='Fig. 42', experiment_ids=['local'])]
        self.assertIsNone(self.bind('north'))
        local = self.add('north')
        self.assertIs(self.bind('Yield', category='north'), local)
        self.assertIs(self.bind('2003', year=2003, category='north'), local)
        self.assertIsNone(self.bind('unknown group', category='north'))
        self.add('north')
        self.assertIsNone(self.bind('Yield', category='north'))

    def test_reported_group_only_in_corresponding_figure(self):
        arm = self.add('A plot with cover')
        self.inv['assets'] = [dict(kind='figure', table_figure_id='Fig. 42',
                                   reported_arm_groups=[dict(arm_id=arm['arm_id'],
                                       arm_estimand_type='factorial_cell', reported_label='Plot7 Low')])]
        self.assertIs(self.bind('Low', category='Plot7'), arm)
        self.inv['assets'][0]['table_figure_id'] = 'Fig. 8'
        self.assertIsNone(self.bind('Low', category='Plot7'))

    def test_duplicate_category_keeps_unique_panel_context(self):
        left = self.add('System')
        right = self.add('System')
        left['provenance'] = [{'quote': 'Series AA in the first site'}]
        right['provenance'] = [{'quote': 'Series BB in the second site'}]
        self.assertIs(self.bind('System', 'BB', category='System'), right)
        self.assertIsNone(self.bind('System', category='System'))
