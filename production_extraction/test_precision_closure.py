import copy,json,unittest
import jsonschema
from contracts import obj,arr,N,S
from schema_sanitize import sanitize
from json_instance import decode_instance
from provenance import bind_provenance,treatment_definition_anchor
from tillage_timing import annotate_tillage_timing
from gate import mean_issues

class PrecisionClosure(unittest.TestCase):
    def test_strip_extra_root_preserves_raw_and_audit(self):
        raw={'n':'2','type':'json_object'};result,notes=sanitize(raw,obj({'n':N}))
        self.assertEqual(result,{'n':2});self.assertEqual(raw['type'],'json_object')
        self.assertEqual(notes[-1],dict(path=['type'],original='json_object',normalized=None,rule='strip_undeclared_extra_property'))
    def test_recursive_extra_in_array_and_empty_properties(self):
        result,notes=sanitize({'items':[{'x':'ok','junk':{'n':3}}],'extra':False},obj({'items':arr(obj({'x':S}))}))
        self.assertEqual(result,{'items':[{'x':'ok'}]});self.assertEqual(len(notes),2)
        self.assertEqual(sanitize({'x':3},obj({}))[0],{})
    def test_open_object_keeps_extensions(self):
        for schema in ({'type':'object','properties':{}},{'type':'object','additionalProperties':False}):
            self.assertEqual(sanitize({'x':3},schema),({'x':3},[]))
    def test_extra_removal_does_not_supply_missing_required(self):
        with self.assertRaises(jsonschema.ValidationError):decode_instance('{"type":"json_object"}',obj({'n':N}),sanitize_input=True)
    def test_extra_removal_does_not_mask_invalid_declared_values(self):
        with self.assertRaises(jsonschema.ValidationError):decode_instance('{"n":"three","extra":1}',obj({'n':N}),sanitize_input=True)
    def arm(self,category='conventional_inversion'):
        return dict(arm_id='synthetic_arm',arm_label_reported='ZZ',tillage_category=category,provenance=[])
    def test_category_alias_without_label(self):
        for category,q in [('conventional_inversion','Residues were buried during moldboard plowing.'),('no_till','The plots used direct drilling.'),('reduced_noninversion','Soil was managed with shallow surface tillage.')]:
            self.assertTrue(treatment_definition_anchor(self.arm(category),q))
    def test_wrong_category_and_negated_method_not_anchor(self):
        self.assertFalse(treatment_definition_anchor(self.arm('no_till'),'Fields received conventional tillage.'))
        self.assertFalse(treatment_definition_anchor(self.arm(),'Fields were managed without moldboard plowing.'))
    def test_full_definition_phrase(self):
        a=self.arm('unknown');a['tillage_name_reported']='animal drawn traditional plowing'
        self.assertTrue(treatment_definition_anchor(a,'Farmers used animal drawn traditional plowing each year.'))
    def test_binding_requires_actual_source_match(self):
        a=self.arm();a['provenance']=[dict(source_id='s',quote='Residues were buried during moldboard plowing.',location='methods'),dict(source_id='s',quote='An unmatched ancillary sentence.',location='background')]
        b=dict(pdf_sha256='synthetic',sources=[dict(source_id='s',kind='native_pdf_text',physical_page=1,text=a['provenance'][0]['quote'])])
        bind_provenance(a,b);self.assertTrue(a['core_evidence_located']);self.assertTrue(a['ancillary_citation_mismatch_preserved'])
        b['sources'][0]['text']='No definition present.';bind_provenance(a,b);self.assertFalse(a['core_evidence_located'])
    def timing_arm(self,quote,matched=True):
        a=self.arm();a['provenance']=[dict(quote=quote,quote_match=matched,source_id='s')];return a
    def row(self,stage):return dict(timepoint_within_year=stage,provenance=[],quality_flags=[])
    def test_fallow_then_tillage_blocks_start_of_event(self):
        a=self.timing_arm('Fields remained fallow until irrigation began, then plowed the following day.')
        r=annotate_tillage_timing(self.row('start_of_irrigation'),a)
        self.assertIs(r['intervention_applied_before_sampling'],False)
        self.assertIn('H07',mean_issues(r))
    def test_event_word_alone_does_not_block(self):
        a=self.timing_arm('Fields were plowed before irrigation began.')
        self.assertNotIn('pre_intervention_tillage_timing',annotate_tillage_timing(self.row('start_of_irrigation'),a))
    def test_unlocated_arm_quote_does_not_trigger(self):
        a=self.timing_arm('Fallow until irrigation began, then plowed.',False)
        self.assertNotIn('pre_intervention_tillage_timing',annotate_tillage_timing(self.row('start_of_irrigation'),a))
    def test_post_tillage_and_saturation_not_blocked(self):
        a=self.timing_arm('Fields kept fallow until irrigation began, then plowed.')
        for stage in ('after irrigation','saturated','baseline before warming'):
            self.assertNotIn('pre_intervention_tillage_timing',annotate_tillage_timing(self.row(stage),a))
    def test_other_arm_is_not_contaminated(self):
        a=self.timing_arm('Fields were shallow tilled before irrigation.');a['tillage_category']='reduced_noninversion'
        self.assertNotIn('pre_intervention_tillage_timing',annotate_tillage_timing(self.row('start_of_irrigation'),a))
    def test_explicit_pre_tillage_evidence(self):
        r=self.row('pre-tillage');r['provenance']=[dict(quote='Samples were collected pre-tillage.',quote_match=True)]
        self.assertTrue(annotate_tillage_timing(r,self.arm())['pre_intervention_tillage_timing'])
    def test_concrete_dates_need_both_located_and_clear_order(self):
        a=self.timing_arm('Plots were plowed on 2018-06-12.')
        for sample,expected in [('2018-06-10',True),('2018-06-13',False)]:
            r=self.row(sample);r['provenance']=[dict(quote='Sampled '+sample,quote_match=True)]
            self.assertEqual(annotate_tillage_timing(r,a).get('pre_intervention_tillage_timing',False),expected)
    def test_no_till_absence_is_not_an_unimplemented_operation(self):
        a=self.timing_arm('Fallow until irrigation began, then plowed.');a['tillage_category']='no_till'
        self.assertNotIn('pre_intervention_tillage_timing',annotate_tillage_timing(self.row('start_of_irrigation'),a))
    def test_explicit_timing_flag_blocks_mean_gate(self):
        self.assertIn('H07',mean_issues({'pre_intervention_tillage_timing':True}))

if __name__=='__main__':unittest.main()
