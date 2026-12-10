import unittest,tempfile,copy
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from table_context import expand_html,render_packet,split_indices
from evidence_rules import error_definitions,inherit_metadata,apply_subgroups,completeness_warnings,planning_identity_warnings
from semantics import normalize_row
from gate import sd_value,identity
from production_budget import Budget,BudgetStop

class Repairs(unittest.TestCase):
    def test_native_caption_panel_chain_does_not_cross_caption(self):
        import fitz
        from figure_binding import nearby_bindings
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'panels.pdf';doc=fitz.open();page=doc.new_page(width=600,height=800)
            page.insert_text((50,235),'Fig. 1. Two aligned panels of one figure.',fontsize=10)
            page.insert_text((50,415),'Fig. 2. A separate figure.',fontsize=10);doc.save(path);doc.close()
            assets=[dict(region_id='top',kind='figure',physical_page=1,source_bbox_points=[50,50,500,120]),dict(region_id='bottom',kind='figure',physical_page=1,source_bbox_points=[50,140,500,210]),dict(region_id='other',kind='figure',physical_page=1,source_bbox_points=[50,300,500,390])]
            hits={x['asset']['region_id']:x['figure_number'] for x in nearby_bindings({'pdf_path':str(path),'assets':assets},1)}
            self.assertEqual(hits,{'top':1,'bottom':1,'other':2})
    def test_physical_spans_multilevel_headers(self):
        t=expand_html('<table><caption>Short-term trial</caption><thead><tr><th rowspan="3">Arm</th><th colspan="4">MBC</th></tr><tr><th colspan="2">Rhizosphere</th><th colspan="2">Bulk soil</th></tr><tr><th>2004</th><th>2006</th><th>2004</th><th>2006</th></tr></thead><tr><td rowspan="2">ST</td><td>9</td><td>8</td><td>7</td><td>6</td></tr><tr><td>5</td><td>4</td><td>3</td><td>2</td></tr><tfoot><tr><td colspan="5">SEM, n=3</td></tr></tfoot></table>');t['source_id']='table'
        self.assertEqual(t['header_row_count'],3);self.assertEqual(t['rows'][1]['cells'][0],'ST')
        for indices in split_indices(t,[4,5]):
            p=render_packet(t,indices);self.assertEqual(len(p['complete_headers']),3);self.assertIn('Short-term trial',p['expanded_html']);self.assertIn('SEM, n=3',p['expanded_html']);self.assertIn('MBC | Bulk soil | 2006',p['column_header_paths'])
    def test_sem_stays_with_group(self):
        t=expand_html('<table><tr><td>Arm</td><td>MBC</td></tr><tr><td colspan="2">Rhizosphere</td></tr><tr><td>CT</td><td>8</td></tr><tr><td>NT</td><td>9</td></tr><tr><td>SEM</td><td>2</td></tr><tr><td colspan="2">Bulk soil</td></tr><tr><td>CT</td><td>4</td></tr><tr><td>NT</td><td>5</td></tr><tr><td>SEM</td><td>1</td></tr></table>');t['source_id']='t'
        for ix,value,title in [([3],2,'Rhizosphere'),([4],2,'Rhizosphere'),([7],1,'Bulk soil')]:
            p=render_packet(t,ix);self.assertEqual(p['group_tail_rows'][0]['cells'][1],str(value));self.assertIn(title,p['expanded_html'])
    def test_row_header_and_nested_groups(self):
        t=expand_html('<table><tr><th>Arm</th><th>MBC</th></tr><tr><td colspan="2">Short-term trial</td></tr><tr><td colspan="2">Rhizosphere</td></tr><tr><th scope="row">CT</th><td>5</td></tr><tr><td>SEM</td><td>1</td></tr></table>');t['source_id']='t'
        self.assertEqual(t['header_row_count'],1);p=render_packet(t,[4]);self.assertEqual(p['data_rows'][0]['group_titles'],['Short-term trial','Rhizosphere']);self.assertEqual(p['group_tail_rows'][0]['cells'][1],'1')
    def test_yield_semantics(self):
        inv={'treatment_arms':[],'comparisons':[]};base={'outcome_domain':'Yield','unit_reported':'t/ha','quality_flags':[],'mean_value':4.9}
        for phrase,basis in [('grain yield adjusted to 14% moisture','raw_grain_moisture_adjusted'),('moisture-adjusted grain yield','raw_grain_moisture_adjusted'),('price equivalent yield','economic_adjusted'),('economic adjusted yield','economic_adjusted')]:
            r=normalize_row({**base,'outcome_name_reported':phrase},inv);self.assertEqual(r['yield_basis'],basis)
        r=normalize_row({**base,'outcome_name_reported':'yield increase (%)','unit_reported':'%'},inv);self.assertEqual(r['yield_basis'],'relative_change_percent');self.assertTrue(r['quality_flags'])
    def test_basis_per_site_and_metric(self):
        common=dict(outcome_domain='SOC',basis_type='equivalent_soil_mass',metric_ids=['stock'],reference_soil_mass_Mg_ha=4000,reference_depth_top_cm=0,reference_depth_bottom_cm=30,provenance=[])
        inv={'measurement_basis_rules':[dict(common,basis_rule_id='a',experiment_id='one',site_id='a'),dict(common,basis_rule_id='b',experiment_id='two',site_id='b',basis_type='fixed_depth')],'experiments':[]}
        r=inherit_metadata(dict(experiment_id='one',site_id='a',outcome_domain='SOC',metric_id='stock',soil_depth_top_cm=0,soil_depth_bottom_cm=10,equivalent_soil_mass_Mg_ha=4000),inv)
        self.assertIsNone(r['equivalent_soil_mass_Mg_ha']);self.assertEqual(r['reference_profile_soil_mass_Mg_ha'],4000)
        r=inherit_metadata(dict(experiment_id='two',site_id='b',outcome_domain='SOC',metric_id='stock',outcome_metric='soil_organic_carbon_stock'),inv);self.assertEqual(r['measurement_basis'],'fixed_depth_stock')
        r=inherit_metadata(dict(experiment_id='one',site_id='a',outcome_domain='SOC',metric_id='concentration'),inv);self.assertNotIn('basis_rule',r)
    def test_sampling_and_error_context(self):
        inv={'experiments':[{'experiment_id':'e','sampling_events':[dict(site_id='a',event_type='sampling',year=2014,provenance=[{'quote':'May 2014'}])]}]}
        r=inherit_metadata(dict(experiment_id='e',site_id='a',measurement_year=''),inv);self.assertEqual(r['measurement_year'],'2014')
        r=inherit_metadata(dict(experiment_id='e',site_id='b',measurement_year=''),inv);self.assertEqual(r['measurement_year'],'')
        self.assertEqual(error_definitions('SEM and standard error, n=3'),['SE']);self.assertEqual(error_definitions('LSD 0.05'),[])
        self.assertTrue(completeness_warnings({},[dict(uncertainty_value=2,uncertainty_type='unknown',declared_error_types=['SE'])],{'sources':[]}))
        r=inherit_metadata(dict(experiment_id='e',site_id='a',outcome_domain='Yield',measurement_year=''),inv);self.assertEqual(r['measurement_year'],'')
    def test_aggregate_and_sieving_keys(self):
        ids=set()
        for soil in ['0-10 cm','10-20 cm']:
            for sieve in ['dry','wet']:
                for size in ['>2','0.25–2','0.053–0.25','<0.053']:
                    r=apply_subgroups(dict(x_label=size,panel_locator='aggregate SOC size mm '+soil,sieving_method=sieve,stratum_label_reported='wheat rotation',stratum_id='rotation'))
                    self.assertIn('aggregate_size_mm',r['stratum_dimensions']);self.assertIn('sieving_method',r['stratum_dimensions']);ids.add((soil,r['stratum_id']))
        self.assertEqual(len(ids),16)
        r=apply_subgroups({'x_label':'0–10 cm'});self.assertNotIn('aggregate_size_mm',r['stratum_dimensions'])
        r=apply_subgroups({'column_context':'MBC | Bulk soil | 2006'});self.assertEqual(r['stratum_dimensions']['soil_compartment'],'bulk')
        r=apply_subgroups({'subgroup_context':'marginal across rhizosphere and bulk soil'});self.assertEqual(r['stratum_dimensions']['soil_compartment'],'pooled_rhizosphere_and_bulk')
    def test_marginal_sem_not_naive_sd(self):
        self.assertEqual(sd_value({'uncertainty_scope':'model_marginal_mean_SEM','uncertainty_value':.2,'uncertainty_type':'SEM','error_status':'read'},3)[1],'W02')
    def test_gas_sampling_dates_do_not_date_soil_measurements(self):
        inv={'experiments':[dict(experiment_id='e',sampling_events=[dict(year=2018,event_type='sampling',provenance=[{'quote':'Gas samples were collected from December 2018 to March 2019.'}])])]}
        r=inherit_metadata(dict(experiment_id='e',outcome_domain='SOC',measurement_year=''),inv);self.assertEqual(r['measurement_year'],'')
        r=inherit_metadata(dict(experiment_id='e',outcome_domain='CE/SCE/CO2',measurement_year=''),inv);self.assertEqual(r['measurement_year'],'')
    def test_ambiguous_series_is_not_silently_weighted(self):
        arms={'a':dict(arm_id='a',arm_label_reported='RT'),'b':dict(arm_id='b',arm_label_reported='CT')};job={'planning_unresolved':['In the wet panel bars were assigned to RT by position.']}
        self.assertTrue(planning_identity_warnings({'arm_id':'a','sieving_method':'wet'},job,arms))
        self.assertFalse(planning_identity_warnings({'arm_id':'a','sieving_method':'dry'},job,arms))
        self.assertFalse(planning_identity_warnings({'arm_id':'b','sieving_method':'wet'},job,arms))
    def test_atomic_combined_budget_and_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy=dict(wave_id='test',allowed_paper_ids=['paper'],wave_openai_cap_usd=.5,combined_cap_cny=5,usd_cny_budget_rate=8,deepseek_per_paper_max_calls=20,deepseek_per_paper_cap_cny=1.2)
            b=Budget(tmp,policy=policy)
            b.reserve_many([dict(key='d',provider='deepseek',paper='paper',phase='x',reserved=1.1)])
            def attempt(k):
                try:b.reserve_many([dict(key=k,provider='openai',paper='paper',phase='x',reserved=.3)]);return True
                except BudgetStop:return False
            with ThreadPoolExecutor(2) as pool:self.assertEqual(sum(pool.map(attempt,['a','b'])),1)
            self.assertLessEqual(b.totals()['combined_cny_maximum'],5)
            b.settle('d',None,{});self.assertEqual(b.totals()['deepseek_cny_maximum'],1.1)
            with self.assertRaises(BudgetStop):b.reserve_many([dict(key='z',provider='openai',paper='unauthorized',phase='x',reserved=.001)])

if __name__=='__main__':unittest.main()
