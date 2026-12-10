import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from semantics import normalize_unit,metric_key,strip_arm_background,validate_locations,normalize_row
from inventory_rules import repair_figure_routes
from inventory_integrity import metric_coverage,management_table_join
from table_context import expand_html
from text_pipeline import inventory_with_recovery,InvalidOutput,OutputTruncated,INV,values
from gate import deduplicate

class Integrity(unittest.TestCase):
    def inv(self):
        return dict(experiments=[dict(experiment_id='e',start_year=2000,n_scope='independent_units_per_arm',sampling_events=[])],treatment_arms=[dict(arm_id='own',experiment_id='e',arm_label_reported='LEVEL_B',management={'residue_action':'removed','n_fertilizer_kg_ha':80,'crop_sequence':['crop one','crop two']}),dict(arm_id='other',experiment_id='e',arm_label_reported='LEVEL_A',management={'residue_action':'retained_surface'})],site_registry=[],stratum_registry=[],metric_registry=[],measurement_basis_rules=[],comparisons=[])
    def test_own_arm_description_removed_without_erasing_depth(self):
        row=dict(arm_id='own',experiment_id='e',measurement_year='2011',subgroup_context='0-5 cm; LEVEL_B corrective fertilizer; 11 years')
        strip_arm_background(row,self.inv());self.assertEqual(row['subgroup_context'],'0-5 cm');self.assertEqual(len(row['arm_description_auxiliary']),2)
        validate_locations([{'site_name_reported':'','stratum_label_reported':row['subgroup_context']}],self.inv())
    def test_true_site_or_crossarm_label_remains_invalid(self):
        row=dict(arm_id='own',experiment_id='e',subgroup_context='LEVEL_B field location')
        strip_arm_background(row,self.inv());self.assertIn('LEVEL_B',row['subgroup_context'])
        with self.assertRaises(ValueError):validate_locations([{'site_name_reported':'LEVEL_B','stratum_label_reported':''}],self.inv())
        row['subgroup_context']='LEVEL_B versus LEVEL_A';strip_arm_background(row,self.inv());self.assertIn('LEVEL_A',row['subgroup_context'])
    def test_encoded_factor_removed_extra_level_retained(self):
        row=dict(arm_id='own',experiment_id='e',subgroup_context='',interaction_factors=[dict(factor='residue_management',level='removed'),dict(factor='n_rate',level='120 kg/ha')])
        strip_arm_background(row,self.inv());self.assertEqual(row['interaction_factors'],[dict(factor='n_rate',level='120 kg/ha')]);self.assertEqual(len(row['arm_encoded_interaction_factors']),1)
    def test_duration_only_when_supported_by_start_and_sampling_year(self):
        r=dict(arm_id='own',experiment_id='e',measurement_year='2011',subgroup_context='8 years; 11 years',timepoint_within_year='after 11 years')
        strip_arm_background(r,self.inv());self.assertEqual(r['subgroup_context'],'8 years');self.assertEqual(r['timepoint_within_year'],'average')
    def test_calendar_label_cannot_create_extra_sampling_stratum(self):
        r=dict(arm_id='own',experiment_id='e',measurement_year='2011',season_label='spring',timepoint_within_year='April 2011',provenance=[dict(quote='Sampled in April 2011')])
        strip_arm_background(r,self.inv());self.assertEqual(r['season_label'],'')
        r['season_label']='April';strip_arm_background(r,self.inv());self.assertEqual(r['season_label'],'')
        r['season_label']='summer';r['provenance']=[dict(quote='The summer treatment was sampled.')];strip_arm_background(r,self.inv());self.assertEqual(r['season_label'],'summer')
    def test_SOC_units_and_aggregate_denominator(self):
        for text in ('Mg SOC ha-1','Mg C ha−1','t C ha-1','Mg organic carbon ha-1'):self.assertEqual(normalize_unit(text),'Mg/ha')
        self.assertEqual(normalize_unit('mg SOC g-1 soil'),'g/kg')
        self.assertEqual(normalize_unit('mg C g-1 aggregate'),'g/kg aggregate')
        self.assertEqual(metric_key(dict(outcome_domain='SOC',outcome_metric='carbon',unit_reported='Mg SOC ha-1'))[0],'soil_organic_carbon_stock')
        self.assertEqual(metric_key(dict(outcome_domain='SOC',outcome_metric='carbon',unit_reported='mg C g-1 aggregate'))[1],'aggregate_mass')
        self.assertNotEqual(normalize_unit('mg CO2 g-1 soil'),'g/kg')
    def test_cross_source_same_value_after_cleanup_keeps_table(self):
        inv=self.inv();inv['metric_registry']=[dict(metric_id='m',outcome_domain='SOC',outcome_metric='SOC stock',measurement_basis='soil_area',unit_reported='Mg/ha')]
        base=dict(arm_id='own',experiment_id='e',metric_id='m',outcome_domain='SOC',outcome_metric='SOC stock',measurement_basis='soil_area',measurement_year='2011',soil_depth_top_cm=0,soil_depth_bottom_cm=5,is_marginal_mean=False,mean_value=25,uncertainty_value=None,source_evidence_located=True,value_raw='25',provenance=[],crop_name='crop one/crop two rotation',stratum_label_reported='whole soil 0-5 cm',quality_flags=[])
        a={**base,'arm_observation_id':'body','data_location_type':'text','unit_reported':'Mg SOC ha-1','timepoint_within_year':'April','subgroup_context':'whole soil; 11 years','interaction_factors':[dict(factor='residue_management',level='removed')]}
        b={**base,'arm_observation_id':'table','data_location_type':'table','unit_reported':'Mg C ha-1','timepoint_within_year':'average','subgroup_context':'whole soil 0-5 cm','interaction_factors':[]}
        kept,dups=deduplicate([normalize_row(a,inv),normalize_row(b,inv)]);self.assertEqual(len(kept),1);self.assertEqual(kept[0]['arm_observation_id'],'table');self.assertEqual(kept[0]['duplicate_observation_ids'],['body'])
    def test_nontruncation_recovery_keeps_thinking(self):
        calls=[]
        def fake(c,p,phase,prompt,payload,schema,check=None,request_options=None):
            calls.append(request_options)
            if len(calls)==1:raise InvalidOutput('missing metric component')
            return {k:[] for k in schema['properties']}
        with patch('text_pipeline.call',fake),patch('text_pipeline.save'),patch('text_pipeline.inv_check'),patch('text_pipeline.jsonschema.validate'):inventory_with_recovery(None,'synthetic',{},'prompt',{})
        self.assertTrue(all(x['thinking']=={'type':'enabled'} for x in calls))
    def test_length_recovery_disables_thinking(self):
        calls=[]
        def fake(c,p,phase,prompt,payload,schema,check=None,request_options=None):
            calls.append(request_options)
            if len(calls)==1:raise OutputTruncated('length')
            return {k:[] for k in schema['properties']}
        with patch('text_pipeline.call',fake),patch('text_pipeline.save'),patch('text_pipeline.inv_check'),patch('text_pipeline.jsonschema.validate'):inventory_with_recovery(None,'synthetic',{},'prompt',{})
        self.assertEqual(calls[0]['thinking'],{'type':'enabled'});self.assertTrue(all(x['thinking']=={'type':'disabled'} for x in calls[1:]))
    def test_component_registry_requires_both_denominators_and_sum(self):
        table=expand_html('<table><thead><tr><th>System</th><th>Aggregate class</th><th>mg C g-1 aggregate</th><th>mg C g-1 soil</th></tr></thead><tr><td>label</td><td>coarse</td><td>20</td><td>2</td></tr><tr><td>label</td><td>Sum</td><td></td><td>2</td></tr><tr><td>label</td><td>Whole soil</td><td></td><td>3</td></tr></table>')
        inv=dict(assets=[dict(region_id='r',kind='table',action='extract_table',target_outcomes=['SOC'])],metric_registry=[dict(outcome_domain='SOC',outcome_metric='SOC',unit_reported='g/kg',material_scope='whole_soil',component_labels_reported=['Whole soil'])]);b=dict(assets=[dict(region_id='r')])
        with patch('inventory_integrity.prepare_table',return_value=table):
            with self.assertRaisesRegex(ValueError,'Metric registry incomplete'):metric_coverage(inv,b)
            inv['metric_registry']=[dict(outcome_domain='SOC',outcome_metric='SOC',unit_reported='g/kg',material_scope='both_whole_and_fractions',component_labels_reported=['coarse','Sum','Whole soil']),dict(outcome_domain='SOC',outcome_metric='SOC',unit_reported='g/kg aggregate',material_scope='aggregate_or_fraction',component_labels_reported=['coarse'])]
            metric_coverage(inv,b);self.assertTrue(inv['assets'][0]['component_metric_coverage']['verified_against_expanded_headers'])
    def test_management_join_uses_actual_level_not_matching_other_row(self):
        definition=expand_html('<table><thead><tr><th>Management system</th><th>Fertilization</th><th>Symbols</th></tr></thead><tr><td>Perennial system</td><td>Level B</td><td>GROUP_Z</td></tr></table>')
        inputs=expand_html('<table><thead><tr><th>Management system</th><th>N (kg ha-1)</th></tr></thead><tr><td colspan="2">Level A</td></tr><tr><td>Perennial system</td><td>40</td></tr><tr><td colspan="2">Level B</td></tr><tr><td>Perennial system</td><td>80</td></tr></table>')
        inputs['column_header_paths'][1]='N | kg ha-1'
        for n,t in [('definition',definition),('inputs',inputs)]:t.update(source_id=n,caption='Inputs during 2001-2010')
        b={'assets':[dict(region_id='definition',kind='table',physical_page=1),dict(region_id='inputs',kind='table',physical_page=2)]}
        inv={'experiments':[{'experiment_id':'e'}],'assets':[],'treatment_arms':[dict(arm_id='a',arm_label_reported='GROUP_Z',experiment_id='e',arm_estimand_type='factorial_cell',management={'n_fertilizer_kg_ha':40,'n_fertilizer_period':'unknown'})]}
        with patch('inventory_integrity.prepare_table',side_effect=lambda b,a,m:{'definition':definition,'inputs':inputs}[a['region_id']]):management_table_join(inv,b)
        a=inv['treatment_arms'][0];self.assertEqual(a['management']['n_fertilizer_kg_ha'],80);self.assertEqual(a['n_fertilizer_model_reported'],40);self.assertEqual(a['management_parameter_evidence'][0]['definition_level'],'Level B')
        a['arm_estimand_type']='marginal_mean';a['management']['n_fertilizer_kg_ha']=None
        with patch('inventory_integrity.prepare_table',side_effect=lambda b,a,m:{'definition':definition,'inputs':inputs}[a['region_id']]):management_table_join(inv,b)
        self.assertEqual(a['management']['n_fertilizer_kg_ha'],80)
    def test_companion_figure_same_systems_routes_without_numbers_or_n(self):
        arms=[dict(arm_id=str(i),experiment_id='e',arm_label_reported=label,arm_estimand_type='factorial_cell',marginal_over_factors=[]) for i,label in enumerate(('SYSTEM_ALPHA','SYSTEM_BETA'))]
        asset=dict(kind='figure',region_id='r',physical_page=2,action='unresolved',table_figure_id='figure_12',caption='Carbon content; adapted from companion paper',reason='No numeric labels or n; identity unconfirmed',target_outcomes=['SOC'],experiment_ids=['e'],reported_arm_groups=[],figure_mean_evidence=dict(own_experiment_treatment_means=None,blocking_identity_or_scope_reasons=['companion source unclear']))
        bundle=dict(sources=[dict(source_id='s',kind='native_pdf_text',physical_page=2,text='For the studied systems SYSTEM_ALPHA and SYSTEM_BETA, carbon fractions differ (Fig. 12; adapted from a companion publication).')])
        inv=dict(treatment_arms=arms,assets=[asset]);repair_figure_routes(inv,bundle)
        self.assertEqual(asset['action'],'read_figure');self.assertTrue(asset['companion_source_modified']);self.assertEqual(len(asset['reported_arm_groups']),2)
    def test_companion_foreign_study_not_forced_into_route(self):
        asset=dict(kind='figure',physical_page=2,action='unresolved',table_figure_id='Fig. 12',caption='adapted',target_outcomes=['SOC'],experiment_ids=['e'],figure_mean_evidence={})
        inv=dict(treatment_arms=[],assets=[asset]);b=dict(sources=[dict(source_id='s',kind='native_pdf_text',physical_page=2,text='The studied systems of a different experiment are shown (Fig. 12).')])
        repair_figure_routes(inv,b);self.assertEqual(asset['action'],'unresolved')
    def test_hydrate_error_retries_source_and_continues_next_table(self):
        inv=self.inv();inv['metric_registry']=[dict(metric_id='m',outcome_domain='SOC')]
        inv['assets']=[dict(region_id=x,action='extract_table') for x in ('bad','good')]
        b=dict(sources=[],assets=[dict(region_id=x) for x in ('bad','good')])
        def table(b,a,*args):return dict(source_id=a['region_id'],physical_page=1,rows=[dict(row_index=1,role='data',cells=['value','2'],group_titles=[],cell_origins=[{},{}],group_tail_rows=[])])
        def packet(t,indices=None):return dict(data_rows=t['rows'],group_tail_rows=[])
        calls=[]
        def call(*args,**kwargs):
            name=args[2];calls.append(name);return dict(observations=[] if name=='values_body' else [dict(mean_value=2)],coverage_note='',unresolved_items=[])
        def hydrate(r,inv,b,region,kind,i):
            if region=='bad':raise ValueError('Synthetic own-arm context failure')
            return r
        with tempfile.TemporaryDirectory() as tmp,patch('text_pipeline.OUT',Path(tmp)),patch('text_pipeline.prepare_table',table),patch('text_pipeline.render_packet',packet),patch('text_pipeline.call',call),patch('text_pipeline.hydrate',hydrate):
            rows,errors,splits=values(None,'synthetic',inv,b)
            self.assertEqual(len(rows),1);self.assertIn('values_bad_validation_retry',calls);self.assertIn('values_good',calls);self.assertTrue(errors)

    def test_aggregate_metric_uses_normalized_exponent_unit(self):
        from semantics import metric_key
        for unit in ('mg C g^-1 aggregate', 'mg SOC g−1 aggregate', 'mg C/g aggregate', 'g/kg aggregate', 'mg C g$^{-1}$ aggregate'):
            row=dict(outcome_domain='SOC',outcome_metric='organic carbon concentration',measurement_basis='per g aggregate',unit_reported=unit)
            self.assertEqual(metric_key(row),('soil_organic_carbon_concentration','aggregate_mass'))

    def test_methods_inputs_are_not_outcome_marginal_means(self):
        from inventory_rules import validate_result_groups
        inv={'treatment_arms':[],'assets':[{'region_id':'methods','kind':'table','action':'extract_table','target_outcomes':[],'reason':'inputs','reported_arm_groups':[{'arm_id':'unknown','arm_estimand_type':'marginal_mean'}]}]}
        validate_result_groups(inv,{'sources':[]})
        self.assertEqual(inv['assets'][0]['action'],'exclude_non_target')
        from contracts import ASSET
        self.assertIn(inv['assets'][0]['action'],ASSET['properties']['action']['enum'])
        self.assertEqual(inv['assets'][0]['result_group_registry_check'],'management_context_not_outcome_estimand')

    def test_two_stage_inventory_has_one_bounded_cross_registry_repair(self):
        from text_pipeline import validate_recovered_inventory
        d={'treatment_arms':[],'comparisons':[],'assets':[{'region_id':'target','reported_arm_groups':[]}],'source_limitations':[]}
        patch_result={'additional_treatment_arms':[{'arm_id':'new_marginal'}],'additional_comparisons':[],'asset_group_replacements':[{'region_id':'target','reported_arm_groups':[{'arm_id':'new_marginal'}]}],'source_limitations':[]}
        with patch('text_pipeline.inv_check',side_effect=[ValueError('missing marginal'),None]),patch('text_pipeline.save'),patch('text_pipeline.call',return_value=patch_result) as request:
            result=validate_recovered_inventory(None,'synthetic',{},'prompt',{},d,{'thinking':{'type':'disabled'}})
            self.assertEqual(request.call_count,1)
            self.assertEqual(result['assets'][0]['reported_arm_groups'][0]['arm_id'],'new_marginal')
            self.assertEqual(request.call_args.kwargs['request_options']['thinking'],{'type':'disabled'})
        d={'treatment_arms':[],'comparisons':[],'assets':[{'region_id':'target','reported_arm_groups':[]}],'source_limitations':[]}
        with patch('text_pipeline.inv_check',side_effect=ValueError('still invalid')),patch('text_pipeline.save'),patch('text_pipeline.call',return_value=patch_result) as request:
            with self.assertRaises(ValueError):validate_recovered_inventory(None,'synthetic',{},'prompt',{},d,{'thinking':{'type':'enabled'}})
            self.assertEqual(request.call_count,1)

    def test_new_marginal_arm_joins_only_single_documented_site(self):
        from inventory_integrity import complete_single_site_membership
        d={'experiments':[{'experiment_id':'e'}],'treatment_arms':[{'arm_id':x,'experiment_id':'e'} for x in ('a','m')],'site_registry':[{'site_id':'s','arm_ids':['a'],'provenance':[{'quote':'one experiment at site'}]}]}
        complete_single_site_membership(d)
        self.assertEqual(d['site_registry'][0]['arm_ids'],['a','m'])
        d['site_registry']=[{'site_id':'s1','arm_ids':['a'],'provenance':[{}]},{'site_id':'s2','arm_ids':[],'provenance':[{}]}]
        complete_single_site_membership(d);self.assertEqual(d['site_registry'][0]['arm_ids'],['a'])

    def test_peak_cost_carryover_never_exceeds_original_peak_cap(self):
        from production_budget import deepseek_paper_cap
        from datetime import datetime,timezone
        p={'deepseek_per_paper_offpeak_cap_cny':1.2,'deepseek_per_paper_peak_cap_cny':2.4,'deepseek_per_paper_peak_cost_carryover_cap_cny':2.4}
        self.assertEqual(deepseek_paper_cap(p,datetime(2026,11,25,18,tzinfo=timezone.utc)),2.4)
        p['deepseek_per_paper_peak_cost_carryover_cap_cny']=10
        self.assertEqual(deepseek_paper_cap(p,datetime(2026,11,25,18,tzinfo=timezone.utc)),2.4)

    def test_arm_definition_anchor_survives_unlocated_header_value(self):
        from provenance import bind_provenance
        b={'pdf_sha256':'synthetic','sources':[{'source_id':'p','kind':'native_pdf_text','physical_page':1,'text':'Q_A reduced tillage; Q_B conventional tillage.'}]}
        row={'arm_id':'a','arm_label_reported':'Q_A','tillage_category':'reduced_noninversion','provenance':[{'source_id':'p','quote':'Q_A 7.3','location':'header cell'},{'source_id':'p','quote':'Q_A reduced tillage; Q_B conventional tillage.','location':'definition'}]}
        bind_provenance(row,b);self.assertTrue(row['core_evidence_located']);self.assertFalse(row['source_evidence_located'])
        row['arm_label_reported']='Q_C';bind_provenance(row,b);self.assertFalse(row['core_evidence_located'])

    def test_impossible_carbon_mass_fraction_is_preserved_and_blocked(self):
        from gate import mean_issues
        r={'outcome_domain':'SOC','mean_value':17.9,'unit_reported':'g/g','is_change_score':False}
        self.assertIn('source_carbon_concentration_exceeds_mass_fraction_limit',mean_issues(r))
        self.assertEqual(r['mean_value'],17.9)
        r['unit_reported']='g/kg';self.assertNotIn('source_carbon_concentration_exceeds_mass_fraction_limit',mean_issues(r))
        r['mean_value']=100000;r['unit_reported']='Mg/ha';self.assertNotIn('source_carbon_concentration_exceeds_mass_fraction_limit',mean_issues(r))

    def test_cache_uses_source_alias_and_preserves_estimand_scope(self):
        from vision_cache import map_arms
        old=[{'arm_id':'old','arm_label_reported':'Reference land','tillage_category':'unknown','arm_estimand_type':'natural_reference','marginal_over_factors':[],'management':{}}]
        new=[{'arm_id':'new','arm_label_reported':'Reference','tillage_category':'unknown','arm_estimand_type':'natural_reference','marginal_over_factors':[],'management':{}}]
        assets=[{'reported_arm_groups':[{'arm_id':'old','reported_label':'Reference'}]}]
        self.assertEqual(map_arms(old,new,assets,[]),{'old':'new'})
        new[0]['arm_estimand_type']='marginal_mean'
        with self.assertRaises(ValueError):map_arms(old,new,assets,[])

    def test_cache_metric_signature_ignores_redundant_carbon_tokens(self):
        from vision_cache import metric_signature
        a={'outcome_domain':'SOC','outcome_metric':'SOC stock','measurement_basis':'equivalent soil mass','unit_reported':'Mg SOC ha-1'}
        b={'outcome_domain':'SOC','outcome_metric':'soil organic carbon stock','measurement_basis':'equivalent_soil_mass','unit_reported':'Mg C/ha'}
        self.assertEqual(metric_signature(a),metric_signature(b))
        b['measurement_basis']='fixed_depth';self.assertNotEqual(metric_signature(a),metric_signature(b))

    def test_cross_source_basis_and_marginal_descriptions_are_not_extra_strata(self):
        from gate import cross_source_context
        common=dict(experiment_id='e',arm_id='a',outcome_domain='SOC',outcome_metric='soil_organic_carbon_stock',measurement_year='2020',measurement_basis='equivalent_soil_mass_corrected_stock',unit_reported='Mg/ha',is_marginal_mean=True,soil_depth_top_cm=0,soil_depth_bottom_cm=30)
        a={**common,'timepoint_within_year':'November 2020','season_label':'November 2020','crop_name':'continuous crop','source_stratum_label_reported':'continuous crop (label)','stratum_dimensions':{'reported_stratum':'continuous crop (label)','reported_subgroup':'continuous crop; management-system marginal over tillage and fertilization'}}
        b={**common,'timepoint_within_year':'November','season_label':'','crop_name':'','source_stratum_label_reported':'continuous crop (label)','stratum_dimensions':{'reported_stratum':'continuous crop (label)','reported_subgroup':'equivalent soil mass'}}
        self.assertTrue(cross_source_context(a,b))
        b['stratum_dimensions']['aggregate_size_um']='20-200'
        self.assertFalse(cross_source_context(a,b))

    def test_area_stock_and_mass_fraction_units_preserve_raw_scale(self):
        from semantics import normalize_unit,metric_key
        from gate import unit_info
        for u in ('kg C m−2','kg SOC m^-2','kg/m2'):
            self.assertEqual(normalize_unit(u),'kg/m2')
            self.assertEqual(metric_key({'outcome_domain':'SOC','unit_reported':u,'outcome_metric':'stock','measurement_basis':'fixed depth'})[0],'soil_organic_carbon_stock')
        self.assertEqual(unit_info('kg/m2'),('Mg/ha',10))
        self.assertEqual(unit_info('g/g'),('g/kg',1000))

if __name__=='__main__':unittest.main()
