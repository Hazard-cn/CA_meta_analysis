"""Regression guards for the frozen plan and the owner's A1 amendment."""
import copy,json,math,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from .checks import standardized,check_cell,token_sequence
from .assembly import assemble,pair_rows,link_duplicates
from .canonical import parse_depth,normalize_row,canonical_key
from .comparisons import generate_comparisons
from .legacy.gate import independent_n
from .ocr_interpreter import parse_cell,structural_gate,resolve_arm
from .figure_ingest import iter_points
from .identity_sources import IdentitySources
from .replay_ingest import ingest
from .offline import network_denied
from .test_v6 import packet,row
from .fixtures import inventory
from .util import PAIRING_RUNS,PAIRING_REPORT,read,sha256,write

class PairingOCRTests(unittest.TestCase):
    def setUp(self):
        root=PAIRING_RUNS/'test_scratch';root.mkdir(parents=True,exist_ok=True)
        self.tmp=tempfile.TemporaryDirectory(dir=root);self.folder=Path(self.tmp.name);self.addCleanup(self.tmp.cleanup)
    def rows(self):
        inv=inventory(packet());src=inv['source_registry'][0]
        return inv,[row(g,src) for g in src['grid']]
    def test_strict_cell_grammar(self):
        for text in ('1-2','1/2','<3','CV 4','1.2 (0.3)'):
            self.assertIsNone(parse_cell(text))
        self.assertEqual(parse_cell('13.6a A c')['mean_value'],13.6)
        self.assertEqual(parse_cell('1.2 (0.3)','SD')['uncertainty_value'],.3)
        self.assertEqual(parse_cell('1.2 ± 0.3')['uncertainty_type'],'unclear')
    def test_second_stub_dispersion_not_a_mean(self):
        from .ocr_reuse import expand_html,dispersion_kind
        t=expand_html('<table><tr><th>Arm</th><th>Statistic</th><th>SOC (%)</th></tr><tr><td rowspan="2">NT</td><td>Mean</td><td>0.8</td></tr><tr><td>St. Dv.</td><td>0.05</td></tr></table>')
        self.assertEqual([r['role'] for r in t['rows']],['data','dispersion'])
        self.assertEqual(dispersion_kind(t['rows'][1]['cells']),'SD')
    def test_nonsoil_co2_and_baseline_excluded(self):
        from .assembly import exclusion
        inv,rs=self.rows();r=rs[0];a=inv['treatment_arms'][0]
        r.update(outcome_domain='CE/SCE/CO2',outcome_metric='total ecosystem respiration (Reco)')
        self.assertEqual(exclusion(r,a,inv),'out_outcome_ecosystem_CO2')
        r['timepoint_within_year']='baseline';self.assertEqual(exclusion(r,a,inv),'out_pretreatment')
    def test_generic_review_flag_does_not_block(self):
        write(self.folder/'diagnostics.json',{'validation':{'review_required':True,'geometry':{'geometry_reliable':True,'body_alignment_fraction':1},'output_shape_alerts':[],'numeric_merge_scope_alerts':[]},'retry':False})
        gate=structural_gate('<table><tr><td>NT</td><td>2</td></tr></table>','',self.folder)
        self.assertTrue(gate['old_a1_blocked']);self.assertFalse(gate['new_a1_blocked']);self.assertEqual(gate['warnings'],['W_OCR_REVIEW_FLAG'])
    def test_real_structure_failure_still_blocks(self):
        for diagnostic in ({'geometry_reliable':False},{'body_alignment_fraction':.5},{'output_shape_alerts':['shift']},{'numeric_merge_scope_alerts':['merge']},{'retry':True},{'pixel_confirmed_error':True}):
            write(self.folder/'diagnostics.json',{'validation':diagnostic})
            self.assertTrue(structural_gate('<table><tr><td>NT</td><td>2</td></tr></table>','',self.folder)['new_a1_blocked'])
    def test_arm_ambiguity_not_guessed(self):
        inv,_=self.rows();inv['treatment_arms'].append(copy.deepcopy(inv['treatment_arms'][0]))
        inv['treatment_arms'][-1]['arm_id']='other'
        self.assertIsNone(resolve_arm('MOCK NT',inv))
    def test_single_date_preserves_scalars(self):
        inv,rs=self.rows()
        for r in rs:r.update(timepoint_scope='date',timepoint_within_year='June 1')
        _,pairs=assemble('SYNTH',inv,rs,self.folder)
        self.assertEqual(len(pairs),1);p=pairs[0];self.assertTrue(p['scalar_effect_available']);self.assertEqual(p['treatment_mean_standard'],6000);self.assertEqual(p['treatment_sd_standard'],500)
        self.assertEqual(p['timepoint_scope'],'single_date_in_season');self.assertNotIn('H01',p['flag_codes'])
    def test_repeated_dates_are_one_aligned_block(self):
        inv,base=self.rows();rs=[]
        for side,r in enumerate(base):
            for d in (('1','2','3') if side==0 else ('1','2','4')):
                rs.append(dict(r,timepoint_scope='date',timepoint_within_year=d,arm_observation_id=r['arm_observation_id']+d))
        _,pairs=assemble('SYNTH',inv,rs,self.folder);self.assertEqual(len(pairs),1);p=pairs[0]
        self.assertEqual(len(p['aligned_timepoints']),2);self.assertEqual(p['unmatched_dates'],{'treatment':['3'],'control':['4']})
        self.assertFalse(p['scalar_effect_available']);self.assertIsNone(p['treatment_mean_raw']);self.assertFalse({'H01','H02'}&set(p['flag_codes']))
    def test_n_scope_decoupled_from_se_scope(self):
        inv,rs=self.rows();rs[0]['uncertainty_n_scope']='subsamples_or_repeated'
        self.assertEqual(independent_n(rs[0],inv['treatment_arms'][0],inv['experiments'][0])[0],3)
        rs[0]['uncertainty_type']='SE';self.assertIsNone(standardized(rs[0],rs[0],3)['sd_standard'])
    def test_n_experiment_fallback_subset_conflict(self):
        inv,rs=self.rows();r=rs[0];a=inv['treatment_arms'][0];e=inv['experiments'][0]
        r['independent_n']=None;a['independent_n']=None;self.assertEqual(independent_n(r,a,e),(3,None))
        r.update(independent_n=3,independent_n_quote='Three of four blocks were sampled');a['independent_n']=4
        self.assertEqual(independent_n(r,a,e),(3,None));self.assertEqual(r['n_resolution_rule'],'R06_subset_sampled_blocks')
        r['independent_n']=5;self.assertEqual(independent_n(r,a,e),(None,'W03'));self.assertEqual(r['n_conflict_detail']['arm_n'],4)
    def test_split_plot_fallback_blocked(self):
        inv,rs=self.rows();a=inv['treatment_arms'][0];e=inv['experiments'][0]
        rs[0]['independent_n']=None;a['independent_n']=None;e['design_type']='split_plot'
        self.assertEqual(independent_n(rs[0],a,e),(None,'W03'))
    def test_scoped_sampling_event_and_replication_sentence(self):
        inv,rs=self.rows();r=rs[0];a=inv['treatment_arms'][0];e=inv['experiments'][0]
        r.update(independent_n=3,outcome_domain='SOC',measurement_year='2015',independent_n_quote=None,uncertainty_n_quote=None,provenance=[])
        for record in (a,e):record['independent_n_quote']=None;record['uncertainty_n_quote']=None
        e['provenance']=[]
        a['independent_n']=4;e['sampling_events']=[{'event_type':'sampling','year':2015,'provenance':[{'quote':'Soil was sampled from three of the four field blocks.'}]}]
        self.assertEqual(independent_n(r,a,e),(3,None))
        r['measurement_year']='2016';self.assertEqual(independent_n(r,a,e),(None,'W03'))
        r['independent_n']=None;a['independent_n']=None;e['replicates_per_treatment']=3;e['independent_n_quote']=None;e['uncertainty_n_quote']=None
        e['provenance']=[{'quote':'Each treatment was replicated three times in a randomized complete block design.'}]
        self.assertEqual(independent_n(r,a,e),(3,None))
    def test_no_sd_from_comparison_statistics(self):
        _,rs=self.rows()
        for typ in ('LSD','HSD','SED'):
            rs[0]['uncertainty_type']=typ;self.assertIsNone(standardized(rs[0],rs[0],3)['sd_standard'])
    def test_squared_variance_for_extended_units(self):
        for domain,metric,unit,factor in [('SOC','soc_stock','g C/m2',.01),('MBC','mbc_stock','g C/m2',10),('SWC','volumetric','cm3/cm3',1),('CE/SCE/CO2','flux_rate','mg CO2/m2/h',12/44),('WUE','WUE_ET','kg grain ha-1 mm-1',1)]:
            r={'outcome_domain':domain,'outcome_metric':metric,'unit_reported':unit,'mean_value':10,'uncertainty_value':2,'uncertainty_type':'SD'}
            s=standardized(r,r);self.assertAlmostEqual(s['unit_conversion_factor'],factor);self.assertAlmostEqual(s['variance_standard'],4*factor**2)
    def test_depth_intervals_points_and_esm_separate(self):
        self.assertEqual(parse_depth('2.5-5 cm')['soil_depth_top_cm'],2.5)
        self.assertEqual(parse_depth('0.1-0.3 m')['soil_depth_bottom_cm'],30)
        self.assertEqual(parse_depth('5 cm')['depth_kind'],'point_cm')
        inv,rs=self.rows();a=rs[0];b=copy.deepcopy(a);b['measurement_basis']='equivalent soil mass'
        self.assertNotEqual(canonical_key(a),canonical_key(b))
    def test_ct_direction_generated_without_legacy_list(self):
        inv,rs=self.rows();inv['comparisons']=[];cs,_=generate_comparisons(inv)
        self.assertEqual(len(cs),1);self.assertEqual(cs[0]['control_arm_id'],'b')
        self.assertEqual(rs[0]['mean_value'],6)
    def test_confounded_background_and_same_tillage_excluded(self):
        inv,_=self.rows()
        inv['treatment_arms'][0]['management']['n_fertilizer_kg_ha']=100;inv['treatment_arms'][1]['management']['n_fertilizer_kg_ha']=200
        cs,excluded=generate_comparisons(inv);self.assertFalse(cs);self.assertEqual(excluded[0]['rule_code'],'out_confounded_management')
        inv['treatment_arms'][1]['metadata']['tillage_category']='NT';inv['treatment_arms'][1]['arm_label_reported']='MOCK NT'
        self.assertEqual(generate_comparisons(inv)[1][0]['rule_code'],'out_same_tillage')
    def test_pool_guard_no_cross_pool_pairs(self):
        inv,rs=self.rows()
        for r in rs:r.update(outcome_domain='SOC',outcome_metric='soc_concentration',carbon_pool='bulk_soil',unit_reported='g/kg')
        rs[1]['carbon_pool']='aggregate_fraction'
        self.assertFalse(assemble('SYNTH',inv,rs,self.folder)[1])
    def test_table_figure_duplicate_retained_and_linked(self):
        inv,rs=self.rows();r=rs[0];f=copy.deepcopy(r);f.update(data_location_type='figure',arm_observation_id='figure')
        for x in (r,f):normalize_row(x,inv['treatment_arms'][0])
        link_duplicates([r,f]);self.assertEqual(f['duplicate_of'],r['arm_observation_id']);self.assertIn('I02',r['flag_codes'])
    def test_two_subgroups_never_accept_cross_group(self):
        inv,base=self.rows();original=copy.deepcopy(inv['treatment_arms']);rs=[];inv['treatment_arms']=[]
        for group in ('continuous cereal','cereal-fallow'):
            for a,r in zip(original,base):
                a=copy.deepcopy(a);a['arm_id']+=group;inv['treatment_arms'].append(a)
                rs.append(dict(r,arm_id=a['arm_id'],arm_observation_id=r['arm_observation_id']+group,stratum_dimensions={'cropping_system':group}))
        # Positive common management evidence is attached to each within-group contrast.
        inv['comparisons']=[{'comparison_id':str(i),'experiment_id':'mock_exp','treatment_arm_id':inv['treatment_arms'][i]['arm_id'],
                            'control_arm_id':inv['treatment_arms'][i+1]['arm_id'],'metadata':{'cointerventions_balanced':'yes'}} for i in (0,2)]
        _,pairs=assemble('SYNTH',inv,rs,self.folder)
        self.assertEqual(len(pairs),2);self.assertTrue(all(p['mean_tier_pass'] for p in pairs));self.assertTrue(all(not p['cross_stratum'] for p in pairs))
    def test_real_cross_cropping_system_pair_not_accepted(self):
        from .ocr_interpreter import interpret
        from .replay_ingest import inventory_at,select_replay
        identities=IdentitySources();p=identities.resolve('Sc5eb304a94180de2');bundle=identities.bundle(p)
        inv,_=inventory_at(select_replay(p));inv,rows,_=interpret(p,bundle,inv)
        _,pairs=assemble(p['paper_id'],inv,rows,self.folder)
        self.assertTrue(any(p['treatment_mean_raw']==13.6 and p['control_mean_raw']==9.0 for p in pairs))
        self.assertFalse(any(p['treatment_mean_raw']==13.6 and p['control_mean_raw']==8.0 and p['mean_tier_pass'] for p in pairs))
    def test_three_figure_schemas_have_exact_locators(self):
        panel={'series':[{'points':[{'value':1}]}]}
        self.assertEqual(list(iter_points({'panels':[panel]}))[0][-1],'/panels/0/series/0/points/0')
        self.assertEqual(list(iter_points({'data':{'panels':[panel]}}))[0][-1],'/data/panels/0/series/0/points/0')
    def test_offline_cli_defaults_no_key_or_tty(self):
        from .launch import main
        with patch('extraction_v6.offline_run.execute',return_value=0) as execute,patch('extraction_v6.launch.getpass.getpass',side_effect=AssertionError('key prompt')):
            self.assertEqual(main(['--manifest','x','--run-dir','y']),0)
            self.assertEqual(execute.call_args.args[0].execution_mode,'offline')
    def test_real_replay_raw_means_not_replaced(self):
        with network_denied() as attempts:
            identities=IdentitySources();p=identities.resolve({'paper_id':'S090ab73603784e97','replay_folder':'reports/v6_dev30_pilot_20261130/papers/S090ab73603784e97'})
            source=Path(p['replay_folder'])/'core_tables.json';before=sha256(source)
            _,rows,_=ingest(p,identities.bundle(p))
            self.assertTrue(rows)
            for r in rows:
                for field in ('mean_value','uncertainty_value','independent_n'):
                    self.assertEqual(r[field],r['replay_original_record'].get(field))
            self.assertEqual(before,sha256(source));self.assertFalse(attempts)

if __name__=='__main__':unittest.main()
