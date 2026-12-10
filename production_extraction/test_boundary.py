import copy,json,tempfile,unittest
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from provenance import quote_match,bind_provenance
from gate import norm,deduplicate,independent_n
from inventory_rules import enforce_independent_replication,enforce_target_registry,outside_target_reason
from production_budget import Budget,BudgetStop,deepseek_paper_cap
from text_pipeline import inventory_with_recovery,validate_obs

class Boundary(unittest.TestCase):
    def test_ellipsis_edges_and_empty_parts(self):
        src='The treatments were compared under the same design. Soil carbon was measured in both plots.'
        for q in ('...The treatments were compared under the same design....','…The treatments were compared ... Soil carbon was measured in both plots.…','[...] The treatments were compared ... ... Soil carbon was measured in both plots. [...]'):
            self.assertTrue(quote_match(q,src)[0],q)
        self.assertFalse(quote_match(' ... … [...] ','Anything')[0])
    def test_ellipsis_does_not_relax_numbers_or_fragment_order(self):
        self.assertFalse(quote_match('Treatment carbon 20 ... soil carbon was measured','Treatment carbon 201; soil carbon was measured')[0])
        self.assertFalse(quote_match('soil carbon was measured ... Treatment carbon 20','Treatment carbon 20; soil carbon was measured')[0])
    def bundle(self):
        return dict(pdf_sha256='test',sources=[dict(source_id='s',text='The two tillage treatments were compared. SD three replicates.',kind='native_pdf_text',physical_page=1)])
    def test_comparison_one_core_anchor_survives_ancillary_mismatch(self):
        r=dict(comparison_id='c',provenance=[dict(source_id='s',quote='The two tillage treatments were compared.'),dict(source_id='s',quote='A mismatched background description')])
        bind_provenance(r,self.bundle());self.assertTrue(r['core_evidence_located']);self.assertFalse(r['source_evidence_located']);self.assertTrue(r['ancillary_citation_mismatch_preserved'])
    def test_comparison_no_anchor_not_released_by_arms_alone(self):
        r=dict(comparison_id='c',treatment_arm_id='a',control_arm_id='b',provenance=[dict(source_id='s',quote='Something unrelated')])
        bind_provenance(r,self.bundle(),{'a':{'core_evidence_located':True},'b':{'core_evidence_located':True}});self.assertFalse(r['core_evidence_located'])
    def test_comparative_mean_sentence_is_comparison_evidence(self):
        b=self.bundle();b['sources'][0]['text']='Carbon stocks in system Alpha were higher than in system Beta.'
        r=dict(comparison_id='c',provenance=[dict(source_id='s',quote=b['sources'][0]['text']),dict(source_id='s',quote='Extra table footnote not exactly transcribed')])
        bind_provenance(r,b);self.assertTrue(r['core_evidence_located']);self.assertTrue(r['ancillary_citation_mismatch_preserved'])
    def test_samepage_table_cell_anchor_with_both_bound_arms(self):
        b=self.bundle();b['sources'].append(dict(source_id='table',text='<table><tr><td>Group A</td><td>Group B</td></tr></table>',kind='archived_v190_table',physical_page=1))
        r=dict(comparison_id='c',treatment_arm_id='a',control_arm_id='b',provenance=[dict(source_id='table',quote='Group A'),dict(source_id='s',quote='Unmatched ancillary sentence')])
        bind_provenance(r,b,{'a':{'core_evidence_located':True},'b':{'core_evidence_located':True}});self.assertTrue(r['core_evidence_located'])
    def test_dash_normalization_preserves_numeric_sign(self):
        self.assertEqual(norm('Maize–soybean'),norm('Maize-soybean'));self.assertEqual(norm('0−5'),norm('0-5'))
        self.assertNotEqual(norm('-3'),norm('3'));self.assertNotEqual(norm('3.5'),norm('35'))
    def test_cross_source_duplicate_dashes(self):
        r=dict(arm_observation_id='text',experiment_id='e',arm_id='a',outcome_domain='SOC',outcome_metric='soc',measurement_year='2012',measurement_basis='soil_mass',unit_reported='g/kg',mean_value=23.4,uncertainty_value=None,is_marginal_mean=False,crop_name='maize–soybean',timepoint_within_year='April',soil_depth_top_cm=0,soil_depth_bottom_cm=5,stratum_label_reported='bulk–soil',data_location_type='text',value_raw='23.4',provenance=[])
        t={**r,'arm_observation_id':'table','data_location_type':'table','crop_name':'maize-soybean','stratum_label_reported':'bulk-soil','timepoint_within_year':'average'}
        kept,dups=deduplicate([r,t]);self.assertEqual(len(kept),1);self.assertEqual(kept[0]['arm_observation_id'],'table');self.assertEqual(kept[0]['duplicate_observation_ids'],['text'])
    def inv(self,quote):
        return dict(experiments=[dict(experiment_id='e',n_scope='independent_units_per_arm',replicates_per_treatment=3,provenance=[dict(quote=quote)])],treatment_arms=[dict(arm_id='a',experiment_id='e',independent_n=3,n_unit='plots',provenance=[])])
    def test_pits_cannot_supply_independent_n(self):
        inv=self.inv('Three pits were excavated per treatment; soil profiles were sampled.');enforce_independent_replication(inv)
        self.assertEqual(inv['experiments'][0]['n_scope'],'subsamples_only');self.assertIsNone(inv['treatment_arms'][0]['independent_n'])
        self.assertIsNone(independent_n(dict(independent_n=3,n_unit='plots'),inv['treatment_arms'][0],inv['experiments'][0])[0])
    def test_subsamples_with_independent_plots_do_not_destroy_valid_n(self):
        inv=self.inv('A randomized complete block design with three blocks was used. Five cores were taken within each plot.');enforce_independent_replication(inv)
        self.assertEqual(inv['experiments'][0]['n_scope'],'independent_units_per_arm')
    def test_no_replicated_plots_is_not_affirmative(self):
        inv=self.inv('Three soil profiles per treatment. No replicated plots were present.');enforce_independent_replication(inv);self.assertEqual(inv['experiments'][0]['n_scope'],'subsamples_only')
    def test_TN_registration_removed_and_NUE_retained(self):
        inv=dict(metric_registry=[dict(metric_id='n',outcome_domain='SOC',outcome_metric='total_nitrogen_stock'),dict(metric_id='c',outcome_domain='SOC',outcome_metric='soil_organic_carbon_stock'),dict(metric_id='eff',outcome_domain='NUE',outcome_metric='nitrogen_use_efficiency')],measurement_basis_rules=[dict(metric_ids=['c','n'])],source_limitations=[])
        enforce_target_registry(inv);self.assertEqual([m['metric_id'] for m in inv['metric_registry']],['c','eff']);self.assertEqual(inv['measurement_basis_rules'][0]['metric_ids'],['c'])
        self.assertEqual(len(inv['excluded_non_target_metrics']),1)
    def test_TN_observation_filtered_before_numeric_binding(self):
        inv=dict(treatment_arms=[],metric_registry=[],site_registry=[]);d=dict(observations=[dict(outcome_domain='SOC',outcome_name_reported='Soil N stock',mean_value=12)])
        validate_obs(d,inv,[]);self.assertEqual(d['observations'],[]);self.assertEqual(len(d['excluded_non_target_observations']),1)
        self.assertIsNone(outside_target_reason(dict(outcome_domain='SOC',outcome_name_reported='SOC',caption='SOC and total nitrogen stock')))
    def test_TN_only_asset_excluded_mixed_asset_retained(self):
        inv=dict(metric_registry=[],assets=[dict(caption='Total nitrogen stock by depth',action='read_figure',target_outcomes=['SOC']),dict(caption='SOC and TN stocks',action='extract_table',target_outcomes=['SOC'])])
        enforce_target_registry(inv);self.assertEqual(inv['assets'][0]['action'],'exclude_non_target');self.assertEqual(inv['assets'][1]['action'],'extract_table')
    def test_inventory_first_call_low_thinking_enabled(self):
        with patch('text_pipeline.call',return_value={}) as c:inventory_with_recovery(None,'synthetic',{},'prompt',{})
        self.assertEqual(c.call_args.args[-1]['thinking'],{'type':'enabled'})
    def test_tariff_caps_and_combined_cap(self):
        p=dict(wave_id='test',allowed_paper_ids=['paper'],wave_openai_cap_usd=.35,combined_cap_cny=3.5,usd_cny_budget_rate=8,deepseek_per_paper_max_calls=20,deepseek_per_paper_cap_cny=1.2,deepseek_per_paper_offpeak_cap_cny=1.2,deepseek_per_paper_peak_cap_cny=2.4)
        self.assertEqual(deepseek_paper_cap(p,datetime(2026,11,26,2,tzinfo=timezone.utc)),2.4)
        self.assertEqual(deepseek_paper_cap(p,datetime(2026,11,26,5,tzinfo=timezone.utc)),1.2)
        with tempfile.TemporaryDirectory() as tmp:
            b=Budget(tmp,policy=p)
            with patch('production_budget.deepseek_paper_cap',return_value=2.4):b.reserve_many([dict(key='one',paper='paper',phase='inventory',provider='deepseek',reserved=2.3)])
            with self.assertRaises(BudgetStop):b.reserve_many([dict(key='two',paper='paper',phase='read',provider='openai',reserved=.2)])
            self.assertEqual(len(b.records()),1)

if __name__=='__main__':unittest.main()
