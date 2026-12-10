import copy, json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from table_context import particle_size_definitions, font_micro_unit_corrections,current_study_row_indices,expand_html
from evidence_rules import apply_subgroups
from inventory_rules import repair_figure_routes, ensure_marginal_comparisons, validate_result_groups,bind_figure_region_coverage,descriptive_strata
from vision_batch import freeze_slots, resolve_depth_position, arguments, sampling_depth_context
from vision_standard import plan_with_fallback
from json_instance import decode_instance


class Closure(unittest.TestCase):
    def job(self):
        return dict(arms=[dict(arm_id='a',experiment_id='e',arm_label_reported='treatment one',management={})],
                    experiments=[dict(experiment_id='e',site_name='',sampling_events=[])],
                    metric_registry=[dict(metric_id='m',outcome_domain='SOC',outcome_metric='soc_concentration',measurement_basis='soil_mass',unit_reported='g/kg')],
                    site_registry=[],stratum_registry=[],measurement_basis_rules=[],
                    table_figure_id='Figure 1',caption='SOC depth profile',error_definition_evidence=[],sampling_depth_context=[])

    def plan(self,coords):
        p=dict(panel_id='p',metric_id='m',site_id='',stratum_id='',crop_name='',depth_top_cm=0,depth_bottom_cm=60,unit='g/kg',is_change_score=False,is_baseline_zero=False,is_marginal_mean=False,panel_locator='SOC soil depth profile',basis_rule_id='',measurement_basis='soil_mass',subgroup_context='',sieving_method='not_applicable',coordinate_axis='soil_depth')
        return dict(panels=[p],points=[dict(panel_id='p',arm_id='a',year='2015',season='',timepoint='',x_label='',locator='filled squares',**c) for c in coords],unresolved=[],excluded_series=[])

    def test_depth_does_not_inherit_panel_total(self):
        plan=self.plan([dict(depth_top_cm=None,depth_bottom_cm=None)])
        with self.assertRaisesRegex(ValueError,'local interval'):freeze_slots(self.job(),plan)

    def test_depth_collision_ignores_descriptive_locator_and_time(self):
        plan=self.plan([dict(depth_top_cm=0,depth_bottom_cm=60),dict(depth_top_cm=0,depth_bottom_cm=60)])
        plan['points'][1]['locator']='second visible marker';plan['points'][1]['timepoint']='lower point'
        with self.assertRaisesRegex(ValueError,'coordinate collision'):freeze_slots(self.job(),plan)

    def test_depth_midpoint_inherits_only_unique_source_interval(self):
        j=self.job();j['sampling_depth_context']=[dict(depth_top_cm=6,depth_bottom_cm=12,quote='sampled 6-12 cm')]
        point=dict(depth_top_cm=None,depth_bottom_cm=None,x_label='9 cm',timepoint='depth 9 cm')
        r=resolve_depth_position(point,j);self.assertEqual((r['soil_depth_top_cm'],r['soil_depth_bottom_cm']),(6,12))
        j['experiments'].append(dict(experiment_id='other'))
        self.assertIsNone(resolve_depth_position(point,j)['soil_depth_top_cm'])

    def test_depth_axis_only_coordinate_stays_explicit_not_total(self):
        p=self.plan([dict(depth_top_cm=None,depth_bottom_cm=None)])
        p['points'][0]['x_label']='9 cm'
        row=freeze_slots(self.job(),p)[0]
        self.assertEqual(row['depth_coordinate_cm'],9);self.assertIsNone(row['soil_depth_bottom_cm'])

    def test_depth_interval_mismatch_rejected(self):
        with self.assertRaisesRegex(ValueError,'conflict'):resolve_depth_position(dict(depth_top_cm=0,depth_bottom_cm=60,x_label='6-12 cm'),self.job())

    def test_depth_sampling_list_hints_keep_original_evidence(self):
        b={'sources':[dict(source_id='s',kind='native_pdf_text',physical_page=2,text='Soils were sampled at depths 0–3, 3–6, 6–12 cm.')]}
        hints=sampling_depth_context(b);self.assertEqual([(h['depth_top_cm'],h['depth_bottom_cm']) for h in hints],[(0,3),(3,6),(6,12)])

    def test_depth_read_payload_contains_coordinate_and_time(self):
        j=self.job()
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/'crop.png';f.write_bytes(b'image');j['crop_path']=str(f)
            row=dict(item_id='i',arm_id='a',site_id='',timepoint_within_year='sampling month',depth_coordinate_cm=9,x_label='9 cm')
            args,_=arguments(j,'read',[row]);payload=json.loads(args['input'][0]['content'][0]['text'])
            self.assertEqual(payload['target_items'][0]['timepoint_within_year'],'sampling month')
            self.assertEqual(payload['target_items'][0]['depth_coordinate_cm'],9)

    def test_depth_legacy_time_coordinate_detected_and_sampling_beats_total(self):
        p=self.plan([dict(depth_top_cm=None,depth_bottom_cm=None)])
        p['panels'][0].pop('coordinate_axis');p['panels'][0]['panel_locator']='left SOC panel';p['points'][0]['timepoint']='depth approximately 9 cm'
        j=self.job();j['sampling_depth_context']=[dict(depth_top_cm=0,depth_bottom_cm=18,evidence_priority=1),dict(depth_top_cm=6,depth_bottom_cm=12,evidence_priority=2)]
        row=freeze_slots(j,p)[0];self.assertEqual((row['soil_depth_top_cm'],row['soil_depth_bottom_cm']),(6,12))

    def test_depth_hints_exclude_results_profile_ranges(self):
        b={'sources':[dict(source_id='s',kind='native_pdf_text',physical_page=1,text='Stocks were calculated at 0-30 cm depth. Soil samples were collected in first layer (0-3 cm), second layer (3-6 cm), and other layers (6-12 and 12-18 cm).')]}
        hints=sampling_depth_context(b)
        self.assertNotIn((0,30),[(d['depth_top_cm'],d['depth_bottom_cm']) for d in hints]);self.assertEqual(len(hints),4)

    def test_depth_plan_validation_retries_once_then_stops(self):
        calls=[];bad=self.plan([dict(depth_top_cm=None,depth_bottom_cm=None)])
        def request(client,job,phase,index=0):calls.append(index);return dict(status='complete',data=bad)
        result=plan_with_fallback(None,self.job(),[],request_fn=request)
        self.assertEqual(len(calls),2);self.assertEqual(result['status'],'error')

    def asset(self):
        return dict(kind='figure',action='unresolved',region_id='r',target_outcomes=['SOC'],experiment_ids=['e'],duplicate_source_id='',figure_mean_evidence=dict(own_experiment_treatment_means=True,blocking_identity_or_scope_reasons=[],provenance=[]))

    def test_route_unknown_errors_and_related_citation_do_not_drop_mean(self):
        a=self.asset();a['reason']='Error type and n undefined; redrawn from companion publication.'
        inv={'assets':[a]};repair_figure_routes(inv);self.assertEqual(a['action'],'read_figure')

    def test_route_keeps_true_scope_and_duplicate_exclusions(self):
        for change in [dict(figure_mean_evidence=dict(own_experiment_treatment_means=False)),dict(action='duplicate_in_text_or_table',duplicate_source_id='table'),dict(figure_mean_evidence=dict(own_experiment_treatment_means=True,blocking_identity_or_scope_reasons=['unassignable series']))]:
            a={**self.asset(),**change};before=a['action'];repair_figure_routes({'assets':[a]});self.assertEqual(a['action'],before)

    def test_route_missing_split_region_binds_same_printed_figure_only(self):
        a={**self.asset(),'region_id':'r1','physical_page':2,'table_figure_id':'Fig. 7','reported_arm_groups':[]}
        b=dict(assets=[dict(region_id='r1',kind='figure',physical_page=2),dict(region_id='r2',kind='figure',physical_page=2)],sources=[dict(source_id='s',physical_page=2,kind='native_pdf_text')])
        hits=[dict(asset=x,figure_number=7,caption_text='Fig. 7. Target means.') for x in b['assets']]
        inv={'assets':[a]}
        with patch('figure_binding.nearby_bindings',return_value=hits):bind_figure_region_coverage(inv,b)
        self.assertEqual({x['region_id'] for x in inv['assets']},{'r1','r2'})
        self.assertTrue(inv['assets'][1]['inventory_geometry_binding']['added_missing_region'])
        hits[1]['figure_number']=8;inv={'assets':[a]}
        with patch('figure_binding.nearby_bindings',return_value=hits):bind_figure_region_coverage(inv,b)
        self.assertEqual(len(inv['assets']),1)

    def marginal_inv(self):
        arms=[dict(arm_id=ident,experiment_id='e',tillage_category=cat,arm_estimand_type='marginal_mean',marginal_over_factors=['water regime'],management={},provenance=[dict(source_id='table',quote=ident)]) for ident,cat in [('arm_a','conventional_inversion'),('arm_b','no_till')]]
        return dict(paper={'study_design_class':'field_experiment'},experiments=[dict(experiment_id='e',design_type='randomized_complete_block')],treatment_arms=arms,comparisons=[],assets=[dict(reported_arm_groups=[dict(arm_id=a['arm_id']) for a in arms])])

    def test_inventory_marginal_comparison_created_once(self):
        inv=self.marginal_inv();ensure_marginal_comparisons(inv);ensure_marginal_comparisons(inv)
        self.assertEqual(len(inv['comparisons']),1);self.assertFalse(inv['comparisons'][0]['paired_design'])

    def test_inventory_no_natural_or_cross_factor_comparison(self):
        for field,value in [('tillage_category','unknown'),('arm_estimand_type','natural_reference'),('marginal_over_factors',['unrelated management'])]:
            inv=self.marginal_inv();inv['treatment_arms'][0][field]=value;ensure_marginal_comparisons(inv);self.assertEqual(inv['comparisons'],[])

    def test_inventory_unregistered_group_rejected(self):
        inv=self.marginal_inv();inv['assets']=[dict(action='extract_table',region_id='r',experiment_ids=['e'],reported_arm_groups=[dict(arm_id='absent')])]
        with self.assertRaisesRegex(ValueError,'no registered arm'):validate_result_groups(inv,{'sources':[]})

    def test_inventory_dangling_id_rebound_only_unique_full_group_identity(self):
        inv=self.marginal_inv();arm=inv['treatment_arms'][0];arm['arm_label_reported']='Disc marginal'
        group=dict(reported_label='Disc marginal',arm_id='mistyped',arm_estimand_type='marginal_mean',marginal_over_factors=['water regime'],provenance=[dict(source_id='s',quote='Disc marginal')])
        inv['assets']=[dict(action='extract_table',region_id='r',experiment_ids=['e'],reported_arm_groups=[group])]
        validate_result_groups(inv,{'sources':[dict(source_id='s',text='Disc marginal 5.2')]})
        self.assertEqual(group['arm_id'],arm['arm_id']);self.assertEqual(group['model_arm_id'],'mistyped')
        group['arm_id']='missing';group['marginal_over_factors']=['different factor']
        with self.assertRaises(ValueError):validate_result_groups(inv,{'sources':[]})

    def test_inventory_missing_target_coverage_rejected(self):
        inv=self.marginal_inv();inv['assets']=[dict(action='extract_table',region_id='r',experiment_ids=['e'],reported_arm_groups=[])]
        with self.assertRaisesRegex(ValueError,'coverage'):validate_result_groups(inv,{'sources':[]})

    def test_inventory_real_factor_description_survives_redundant_code(self):
        inv=dict(treatment_arms=[dict(arm_label_reported='LV2')],stratum_registry=[dict(stratum_label='LV2 supplemental irrigation'),dict(stratum_label='LV2')])
        descriptive_strata(inv)
        self.assertEqual(inv['stratum_registry'][0]['stratum_label'],'supplemental irrigation')
        self.assertEqual(inv['stratum_registry'][1]['stratum_label'],'LV2')  # invalid code-only registry remains rejected downstream

    def test_inventory_mixed_literature_table_selects_only_current_study(self):
        t=expand_html('<table><tr><th>Group</th><th>Mean</th><th>References</th></tr><tr><td>Crop</td><td>52.3</td><td>This study</td></tr><tr><td>Crop</td><td>91.2</td><td>Another author (2002)</td></tr></table>')
        self.assertEqual(current_study_row_indices(t),[2])
        t['column_header_paths'][2]='management description'
        self.assertIsNone(current_study_row_indices(t))

    def test_particle_mapping_units_components_and_depth_preserved(self):
        table=dict(caption='Aggregate carbon',physical_page=3,table_figure_id='Table 3',context_notes=['Large, coarse fraction (0.3–2 mm); Tiny, small aggregate (25–300 µm).'])
        mapping=particle_size_definitions(table);self.assertEqual(len(mapping),2)
        row=apply_subgroups(dict(row_context='arm one | Tiny',subgroup_context='Tiny',stratum_label_reported='6-12 cm',table_particle_size_map=mapping))
        self.assertEqual(row['stratum_dimensions']['aggregate_size_um'],'25-300');self.assertEqual(row['stratum_dimensions']['particle_size_original_unit'],'µm')
        self.assertIn('6-12 cm',row['stratum_label_reported']);self.assertIn('Tiny',row['stratum_label_reported'])
        self.assertEqual(apply_subgroups(copy.deepcopy(row)),row)
        larger=apply_subgroups(dict(row_context='Large',table_particle_size_map=mapping))
        self.assertEqual(larger['stratum_dimensions']['aggregate_size_mm'],'0.3-2')

    def test_particle_match_no_substring_or_cross_table(self):
        mapping=particle_size_definitions(dict(caption='Aggregate carbon',context_notes=['Ab, aggregate (20-60 µm)']))
        self.assertNotIn('stratum_dimensions',apply_subgroups(dict(row_context='Abc',table_particle_size_map=mapping)))
        self.assertNotIn('stratum_dimensions',apply_subgroups(dict(row_context='Ab')))

    def test_particle_raw_millimetres_not_converted_by_magnitude(self):
        mapping=particle_size_definitions(dict(caption='Aggregate',context_notes=['Block, aggregate (100-500 mm)']))
        self.assertEqual(mapping[0]['unit_reported'],'mm')
        import fitz
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'font.pdf';doc=fitz.open();page=doc.new_page();page.insert_text((50,50),'Block, aggregate (100-500 mm)');doc.save(p);doc.close()
            with fitz.open(p) as doc:self.assertEqual(font_micro_unit_corrections(doc,doc[0]),[])

    def test_syntax_missing_array_close_preserves_data(self):
        from contracts import obj,arr,S,N
        schema=obj({'groups':arr(obj({'label':S,'value':N})),'next':S})
        raw='{"groups":[{"label":"fraction + one","value":-2.35},"next":"unchanged"}'
        value,repair=decode_instance(raw,schema)
        self.assertEqual(value['groups'][0]['value'],-2.35);self.assertFalse(repair['data_tokens_changed'])
        self.assertEqual(value['next'],'unchanged')

    def test_syntax_wrong_number_or_quote_not_repaired(self):
        from contracts import obj,N
        for raw in ('{"number":2..5}','{"number":"2.5"}','{"number":2.5,,}'):
            with self.assertRaises(Exception):decode_instance(raw,obj({'number':N}))


if __name__=='__main__':unittest.main()
