import importlib.util
import copy
from pathlib import Path
import sys
import unittest

SCRIPTS=Path(__file__).resolve().parents[1]/'scripts'
sys.path.insert(0,str(SCRIPTS))
from digitize_from_points import calibration, compute, read_one


def panel():
    return {'panel_id':'F1A','width':200,'height':150,'anchors':[{'x':10,'y':110,'value':0},{'x':190,'y':119,'value':0},{'x':10,'y':10,'value':100}],
            'axis_scale':'linear','pixel_error':1.5,'legend':[{'series_id':'A'}],'crop':'maize','outcome':'yield','unit':'kg/ha',
            'source_pdf_page':1,'table_figure_id':'Fig1A'}


def point(reader='reader1',mean=65,upper=45):
    return dict(panel_id='F1A',series_id='A',year='1991',reader_id=reader,x='110',mean_y=str(mean),upper_y=str(upper),lower_y='',mean_status='readable',error_status='readable',error_bar_type='SD',notes='')


class DigitizationTests(unittest.TestCase):
    def test_affine_corrects_scan_tilt(self):
        fn=calibration(panel())
        self.assertAlmostEqual(fn(110,65),50)
        self.assertAlmostEqual(fn(190,119),0)

    def test_sd_uses_graphical_top(self):
        value=read_one(point(),panel())
        self.assertAlmostEqual(value['mean'],50)
        self.assertAlmostEqual(value['sd'],20)

    def test_single_read_does_not_approve_values(self):
        rows=compute({'panels':[panel()]},{('F1A','A','1991'):point()})
        self.assertEqual(rows[0]['mean_value'],'')
        self.assertEqual(rows[0]['mean_status'],'single_read')

    def test_two_readers_agree_and_bounds_are_not_ci(self):
        cal={'panels':[panel()]};key=('F1A','A','1991')
        row=compute(cal,{key:point()},cal,{key:point('reader2',66,46)})[0]
        self.assertEqual(row['mean_status'],'cross_read_agree')
        self.assertAlmostEqual(float(row['sd_value']),20)
        self.assertLess(float(row['mean_lower_bound']),49)

    def test_disagreement_blocks_acceptance(self):
        cal={'panels':[panel()]};key=('F1A','A','1991')
        row=compute(cal,{key:point()},cal,{key:point('reader2',80,50)})[0]
        self.assertEqual(row['mean_value'],'')
        self.assertEqual(row['sd_value'],'')

    def test_unreadable_cap_is_not_zero(self):
        cal={'panels':[panel()]};key=('F1A','A','1991');other=point('reader2')
        other.update(upper_y='',error_status='unreadable')
        row=compute(cal,{key:point()},cal,{key:other})[0]
        self.assertEqual(row['sd_value'],'')
        self.assertEqual(row['sd_status'],'unreadable')
        self.assertNotEqual(row['mean_value'],'')

    def test_same_reader_is_not_independent(self):
        cal={'panels':[panel()]};key=('F1A','A','1991')
        with self.assertRaises(ValueError): compute(cal,{key:point()},cal,{key:point()})

    def test_missing_bar_not_filled_and_missing_reading_rejected(self):
        cal={'panels':[panel()]};key=('F1A','A','1991')
        cal['panels'][0]['expected_point_ids']=['F1A_A_1991','F1A_A_1992']
        with self.assertRaises(ValueError):compute(cal,{key:point()})

    def test_identical_cap_and_top_is_not_assumed_zero(self):
        with self.assertRaises(ValueError):read_one(point(upper=65),panel())

    def test_collinear_anchors_rejected(self):
        spec=panel();spec['anchors']=[{'x':10,'y':y,'value':110-y} for y in (10,50,110)]
        with self.assertRaises(ValueError):calibration(spec)

    def test_matching_numbers_do_not_hide_second_reader_unit_or_outcome_swap(self):
        key=('F1A','A','1991')
        for field, value in [('unit','percent'),('outcome','SOC_stock'),('crop','wheat'),('table_figure_id','Fig2A')]:
            with self.subTest(field=field):
                first={'panels':[panel()]}; second=copy.deepcopy(first)
                second['panels'][0][field]=value
                with self.assertRaisesRegex(ValueError,'identity differs'):
                    compute(first,{key:point()},second,{key:point('reader2')})

    def test_matching_numbers_do_not_hide_second_reader_legend_swap(self):
        key=('F1A','A','1991'); first={'panels':[panel()]}
        first['panels'][0]['legend']=[{'series_id':'A','treatment':'NT'}]
        second=copy.deepcopy(first); second['panels'][0]['legend'][0]['treatment']='CT'
        with self.assertRaisesRegex(ValueError,'legend mapping differs'):
            compute(first,{key:point()},second,{key:point('reader2')})

    def test_missing_or_duplicate_independent_panel_rejected(self):
        key=('F1A','A','1991'); first={'panels':[panel()]}
        for second in [{'panels':[]},{'panels':[panel(),panel()]}]:
            with self.assertRaisesRegex(ValueError,'same unique panels'):
                compute(first,{key:point()},second,{key:point('reader2')})

    def test_style_word_order_is_compatible_but_colour_swap_is_not(self):
        key=('F1A','A','1991'); first={'panels':[panel()]}
        first['panels'][0]['legend']=[{'series_id':'A','label':'NT','pattern':'white horizontal hatch'}]
        second=copy.deepcopy(first)
        second['panels'][0]['legend'][0]['pattern']='horizontal hatching white'
        self.assertEqual(compute(first,{key:point()},second,{key:point('reader2')})[0]['mean_status'],'cross_read_agree')
        second['panels'][0]['legend'][0]['pattern']='black horizontal hatch'
        with self.assertRaises(ValueError):compute(first,{key:point()},second,{key:point('reader2')})

    def test_relation_words_in_pattern_cannot_be_reordered(self):
        key=('F1A','A','1991'); first={'panels':[panel()]}
        first['panels'][0]['legend']=[{'series_id':'A','label':'NT','pattern':'black over white'}]
        second=copy.deepcopy(first); second['panels'][0]['legend'][0]['pattern']='white over black'
        with self.assertRaises(ValueError):compute(first,{key:point()},second,{key:point('reader2')})

    def test_python_api_cannot_relabel_se_as_sd(self):
        row=point();row['error_bar_type']='SE'
        with self.assertRaisesRegex(ValueError,'source-confirmed SD'):read_one(row,panel())
        key=('F1A','A','1991');other=point('reader2');other['error_bar_type']='SE'
        with self.assertRaisesRegex(ValueError,'source-confirmed SD'):
            compute({'panels':[panel()]},{key:row},{'panels':[panel()]},{key:other})


if __name__=='__main__':unittest.main()
