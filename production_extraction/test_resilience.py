import copy,json,unittest
from unittest.mock import patch
import jsonschema
from schema_sanitize import sanitize
from json_instance import decode_instance
from contracts import obj,arr,N,I,B,S
from registry_scope import validate_metric_depth_coverage,validate_marginal_semantics
from inventory_rules import validate_result_groups
from inventory_policy import structural_check,FatalInventoryStructure,semantic_check,attach_warnings,warning
from text_pipeline import inventory_stage,InvalidOutput,OutputTruncated,call,validate_obs_isolated
from gate import mean_issues
from semantics import metric_key

class Resilience(unittest.TestCase):
    def test_recursive_nullable_placeholders_and_booleans(self):
        schema=obj({'items':arr(obj({'n':N,'i':I,'b':B,'label':S}))})
        raw={'items':[{'n':v,'i':' 200 ','b':'false','label':'unknown'} for v in ('',' ','NA','N/A','None','null','not reported','unknown')]}
        result,notes=sanitize(raw,schema);jsonschema.validate(result,schema)
        self.assertEqual(len(notes),24);self.assertEqual(raw['items'][0]['n'],'')
        for r in result['items']:self.assertIsNone(r['n']);self.assertEqual(r['i'],200);self.assertIs(r['b'],False);self.assertEqual(r['label'],'unknown')
    def test_numeric_sign_exponent_and_integral_decimal(self):
        result,_=sanitize({'n':'-2.5e-3','i':'2.0'},obj({'n':N,'i':I}))
        self.assertEqual(result,{'n':-.0025,'i':2})
    def test_no_coercion_of_units_ranges_dates_percent_or_nan(self):
        for token in ('2 kg','1-2','2014-05','20%','1,200','NaN','Infinity'):
            result,notes=sanitize(token,N);self.assertEqual(result,token);self.assertFalse(notes)
    def test_integer_fraction_and_boolean_one_not_coerced(self):
        self.assertEqual(sanitize('1.5',I)[0],'1.5');self.assertEqual(sanitize('1',B)[0],'1')
    def test_nonnullable_placeholder_not_invented(self):
        self.assertEqual(sanitize('',{'type':'number'})[0],'')
        with self.assertRaises(jsonschema.ValidationError):decode_instance('{"n":""}',obj({'n':{'type':'number'}}),sanitize_input=True)
    def test_decoder_preserves_legacy_strict_mode_and_production_cleanup(self):
        with self.assertRaises(jsonschema.ValidationError):decode_instance('{"n":"200"}',obj({'n':N}))
        data,note=decode_instance('{"n":"200"}',obj({'n':N}),sanitize_input=True)
        self.assertEqual(data['n'],200);self.assertEqual(note['sanitized_fields'][0]['path'],['n'])
    def test_all_text_calls_sanitize_and_keep_raw_receipt(self):
        response={'status':'complete','content':'{"warming_delta_c":""}'}
        with patch('text_pipeline.ds_call',return_value=response),patch('text_pipeline.save') as saved:
            data=call(None,'synthetic','inventory_design_recovery','prompt',{},obj({'warming_delta_c':N}))
        self.assertIsNone(data['warming_delta_c']);self.assertEqual(response['content'],'{"warming_delta_c":""}');self.assertTrue(saved.called)
    def test_method_background_depth_does_not_abort_or_set_local_depth(self):
        m={'metric_id':'stock','outcome_domain':'SOC','unit_reported':'Mg/ha','outcome_metric':'soil carbon stock','measurement_basis':'equivalent soil mass; corrected thickness within 60-90 cm','depth_scope':'depth_independent','depth_intervals_cm':[]}
        inv={'metric_registry':[m],'assets':[]};validate_metric_depth_coverage(inv,{'assets':[]},strict=False)
        self.assertEqual(inv['inventory_warnings'][0]['downstream_level'],'audit');self.assertNotIn('soil_depth_top_cm',m)
    def test_marginal_warning_scoped_to_affected_arm(self):
        inv={'treatment_arms':[{'arm_id':'a','arm_estimand_type':'marginal_mean','fixed_factor_dimensions':['tillage'],'marginal_over_factors':['tillage'],'single_level_no_averaging':False}]}
        validate_marginal_semantics(inv,strict=False)
        bad=attach_warnings({'arm_id':'a'},inv);good=attach_warnings({'arm_id':'b'},inv)
        self.assertIn('marginal_averages_defining_factor',mean_issues(bad));self.assertFalse(good['inventory_mean_blockers'])
    def groups(self):
        arms=[dict(arm_id='a',experiment_id='e1',arm_label_reported='Control',arm_estimand_type='factorial_cell',marginal_over_factors=[]),dict(arm_id='b',experiment_id='e2',arm_label_reported='Control',arm_estimand_type='factorial_cell',marginal_over_factors=[])]
        groups=[dict(arm_id=a['arm_id'],reported_label='Control',arm_estimand_type='factorial_cell',marginal_over_factors=[],provenance=[dict(source_id='s',quote='Control',location='site panel')]) for a in arms]
        return dict(treatment_arms=arms,assets=[dict(region_id='r',kind='figure',action='read_figure',target_outcomes=['SWC'],experiment_ids=['e1','e2'],reported_arm_groups=groups)]),{'sources':[dict(source_id='s',text='Control at North station, 2008. Control at South station, 2009.')]}
    def test_same_label_different_experiments_allowed(self):
        inv,b=self.groups();validate_result_groups(inv,b,strict=False)
        self.assertFalse(inv.get('inventory_warnings'));self.assertEqual(inv['assets'][0]['action'],'read_figure')
    def test_same_experiment_different_panels_allowed(self):
        inv,b=self.groups();inv['treatment_arms'][1]['experiment_id']='e1'
        inv['assets'][0]['reported_arm_groups'][0]['provenance'][0]['location']='2008 panel'
        inv['assets'][0]['reported_arm_groups'][1]['provenance'][0]['location']='2009 panel'
        validate_result_groups(inv,b,strict=False);self.assertFalse(inv.get('inventory_warnings'))
    def test_composite_label_components_match_independently(self):
        inv,b=self.groups();inv['assets'][0]['reported_arm_groups'][0]['reported_label']='Control (North station)'
        validate_result_groups(inv,b,strict=False)
        self.assertEqual(inv['assets'][0]['reported_arm_groups'][0]['label_validation_rule'],'core_label_and_context_located_separately')
    def test_unlocated_context_warns_but_retains_figure(self):
        inv,b=self.groups();inv['assets'][0]['reported_arm_groups'][0]['reported_label']='Control (unreported valley)'
        validate_result_groups(inv,b,strict=False)
        self.assertTrue(inv['inventory_warnings']);self.assertEqual(inv['assets'][0]['action'],'read_figure')
    def test_unknown_arm_still_fatal(self):
        inv,b=self.groups();inv['assets'][0]['reported_arm_groups'][0]['arm_id']='undefined'
        with self.assertRaises(FatalInventoryStructure):validate_result_groups(inv,b,strict=False)
    def test_duplicate_arm_id_still_fatal(self):
        inv={k:[] for k in ('experiments','treatment_arms','metric_registry','comparisons','site_registry','stratum_registry','assets')}
        inv['experiments']=[{'experiment_id':'e'}];inv['treatment_arms']=[{'arm_id':'a','experiment_id':'e'},{'arm_id':'a','experiment_id':'e'}]
        with self.assertRaisesRegex(FatalInventoryStructure,'primary key'):structural_check(inv,{'assets':[]})
    def test_semantic_exception_collects_warning_not_abort(self):
        inv={}
        def bad(d):raise ValueError('method annotation needs review')
        semantic_check(inv,bad);self.assertEqual(inv['inventory_warnings'][0]['downstream_level'],'audit')
    def test_structure_exception_is_never_swallowed(self):
        def bad(d):raise FatalInventoryStructure('missing arm')
        with self.assertRaises(FatalInventoryStructure):semantic_check({},bad)
    def test_design_and_registry_each_have_one_bounded_retry(self):
        for stage in ('inventory_design_recovery','inventory_registry_recovery'):
            with patch('text_pipeline.call',side_effect=[InvalidOutput('bad scalar'),{'ok':True}]) as request,patch('text_pipeline.save'):
                result=inventory_stage(None,'synthetic',stage,'prompt',{},obj({'ok':B}),{'thinking':{'type':'disabled'}})
                self.assertTrue(result['ok']);self.assertEqual(request.call_count,2)
                self.assertEqual(request.call_args.args[4]['prior_validation_error'],'bad scalar')
    def test_split_stage_length_disables_thinking_and_does_not_repeat_same_phase(self):
        with patch('text_pipeline.call',side_effect=[OutputTruncated('length'),{}]) as request,patch('text_pipeline.save'):
            inventory_stage(None,'synthetic','inventory_design_recovery','prompt',{},obj({}),{'thinking':{'type':'enabled'}})
            self.assertEqual(request.call_args.kwargs['request_options']['thinking']['type'],'disabled')
            self.assertIn('bounded_retry',request.call_args.args[2])
    def test_split_stage_stops_after_two_failed_calls(self):
        with patch('text_pipeline.call',side_effect=InvalidOutput('invalid')) as request,patch('text_pipeline.save'):
            with self.assertRaises(InvalidOutput):inventory_stage(None,'synthetic','inventory_registry_recovery','prompt',{},obj({}),{})
            self.assertEqual(request.call_count,2)
    def test_bad_observation_isolated_from_clean_sibling(self):
        d={'observations':[{'mark':'bad'},{'mark':'good'}]}
        def checker(one,*args):
            if one['observations'][0]['mark']=='bad':raise ValueError('wrong local source')
        with patch('text_pipeline.validate_obs',checker):validate_obs_isolated(d,{},[])
        self.assertEqual(len(d['observations']),2);self.assertTrue(d['observations'][0]['local_validation_errors']);self.assertNotIn('local_validation_errors',d['observations'][1])
    def test_method_warning_does_not_block_clean_mean(self):
        inv={};warning(inv,'method_depth','ESM correction layer','metric','m')
        row=attach_warnings({'metric_id':'m'},inv)
        self.assertNotIn('method_depth',mean_issues(row))
    def test_irrigation_denominators_not_mapped_to_ET(self):
        for basis,expected in [('grain / irrigation','water_productivity_irrigation'),('grain / (irrigation + rainfall)','water_productivity_irrigation_plus_rainfall'),('grain / evapotranspiration','wue_et_grain')]:
            self.assertEqual(metric_key({'outcome_domain':'WUE','outcome_metric':'grain water productivity','measurement_basis':basis,'unit_reported':'g/kg'})[0],expected)
    def test_grain_numerator_alone_not_proof_of_ET(self):
        self.assertEqual(metric_key({'outcome_domain':'WUE','outcome_metric':'grain water productivity','measurement_basis':'unknown','unit_reported':'g/kg'})[0],'grain water productivity')
    def test_irrigated_context_does_not_override_explicit_ET(self):
        self.assertEqual(metric_key({'outcome_domain':'WUE','outcome_metric':'grain water productivity in irrigated plots','measurement_basis':'grain / evapotranspiration under irrigation','unit_reported':'g/kg'})[0],'wue_et_grain')
    def test_SWC_reference_and_absorption_are_preserved_but_not_mean_admitted(self):
        from assemble import scope_guard
        for context in ('Soil moisture | Saturated | group','Water absorbed (0-20 cm)'):
            r=scope_guard({'outcome_domain':'SWC','column_context':context})
            self.assertTrue(r['measurement_scope']);self.assertIn('unresolved_value_quality_flag',mean_issues(r))

if __name__=='__main__':unittest.main()
