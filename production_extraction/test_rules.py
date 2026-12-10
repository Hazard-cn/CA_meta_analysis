import unittest,tempfile,concurrent.futures,copy
from pathlib import Path
from production_budget import Budget,BudgetStop
from gate import deduplicate
from gate import independent_n
from provenance import bind_provenance
from semantics import normalize_row

POLICY=dict(wave_id='wave01',authorized_wave_ids=['wave01'],require_manifest=False,wave_deepseek_cap_cny=60,wave_openai_cap_usd=8,deepseek_per_paper_max_calls=20,deepseek_per_paper_cap_cny=1.2)
class Rules(unittest.TestCase):
    def test_replication_fallback_uses_core_not_ancillary_quotes(self):
        arm=dict(independent_n=4,n_unit='plots',core_evidence_located=True,source_evidence_located=False)
        exp=dict(experimental_unit='plot',n_scope='independent_units_per_arm')
        self.assertEqual(independent_n({'independent_n':None},arm,exp),(4,None))
        arm['core_evidence_located']=False
        self.assertIsNone(independent_n({'independent_n':None},arm,exp)[0])
    def test_noncore_quote_does_not_override_core_mismatch(self):
        b={'pdf_sha256':'hash','sources':[dict(source_id='p',physical_page=1,kind='native',text='Treatments were randomized and replicated three times.')]}
        r={'design_type':'randomized_complete_block','provenance':[dict(source_id='p',quote='Treatments were randomized and replicated three times.'),dict(source_id='p',quote='Surface soil samples were collected from another description.')]}
        bind_provenance(r,b);self.assertTrue(r['core_evidence_located']);self.assertFalse(r['source_evidence_located'])
        r['provenance'][0]['quote']='Treatments were randomized and replicated four times.'
        bind_provenance(r,b);self.assertFalse(r['core_evidence_located'])
    def test_rounding_and_economic_yield_separation(self):
        base=dict(experiment_id='e',arm_id='a',outcome_domain='Yield',outcome_metric='grain_yield',measurement_basis='harvest_area',data_location_type='table',source_evidence_located=True,uncertainty_value=None,uncertainty_type='not_reported')
        a={**base,'arm_observation_id':'coarse','mean_value':4.9,'unit_reported':'Mg/ha','provenance':[dict(quote='4.9',quote_match=True)]}
        b={**base,'arm_observation_id':'precise','mean_value':4904,'unit_reported':'kg/ha','provenance':[dict(quote='4904',quote_match=True)]}
        kept,removed=deduplicate([a,b]);self.assertEqual(kept[0]['mean_value'],4904);self.assertEqual(len(kept),1)
        c={**b,'mean_value':5104,'arm_observation_id':'conflicting','provenance':[dict(quote='5104',quote_match=True)]}
        self.assertEqual(len(deduplicate([a,c])[0]),2)
        inv={'treatment_arms':[],'metric_registry':[],'comparisons':[]}
        adjusted=normalize_row({**b,'column_context':'Adjusted grain yield'},inv)
        raw=normalize_row({**b,'column_context':'Grain yield'},inv)
        self.assertNotEqual(adjusted['measurement_basis'],raw['measurement_basis'])
    def test_row_mass_not_summary_mass_list(self):
        inv={'treatment_arms':[],'metric_registry':[],'comparisons':[]}
        base=dict(outcome_domain='SOC',outcome_metric='SOC stock',unit_reported='Mg/ha',measurement_basis='equivalent soil mass basis (100, 200 Mg ha-1)')
        a=normalize_row({**base,'row_context':'Equivalent soil mass = 100 Mg ha−1'},inv)
        b=normalize_row({**base,'row_context':'Equivalent soil mass = 200 Mg ha−1'},inv)
        self.assertNotEqual(a['stratum_label_reported'],b['stratum_label_reported'])
    def test_twenty_requests_and_per_paper_cost(self):
        with tempfile.TemporaryDirectory() as d:
            b=Budget(Path(d),Path(d)/'ledger',POLICY)
            for i in range(20):b.reserve_many([dict(key=str(i),provider='deepseek',paper='one',phase='text',reserved=.01)])
            with self.assertRaises(BudgetStop):b.reserve_many([dict(key='21',provider='deepseek',paper='one',phase='text',reserved=.01)])
            b.reserve_many([dict(key='price',provider='deepseek',paper='two',phase='text',reserved=1.2)])
            with self.assertRaises(BudgetStop):b.reserve_many([dict(key='price2',provider='deepseek',paper='two',phase='text',reserved=.001)])
    def test_parallel_wave_and_full_ledgers(self):
        with tempfile.TemporaryDirectory() as d:
            b=Budget(Path(d),Path(d)/'ledger',POLICY)
            def reserve(i):
                try:b.reserve_many([dict(key=str(i),provider='openai',paper=str(i),phase='read',reserved=1)]);return True
                except BudgetStop:return False
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:passed=list(ex.map(reserve,range(30)))
            self.assertEqual(sum(passed),8);self.assertEqual(b.totals()['openai_usd_maximum'],8)
            b.settle(b.records()[0]['key'],None,{'network_outcome_unknown':True});self.assertEqual(Budget(Path(d),Path(d)/'ledger',POLICY).totals()['openai_usd_maximum'],8)
    def test_global_soft_stop_across_waves(self):
        with tempfile.TemporaryDirectory() as d:
            policy={**POLICY,'wave_openai_cap_usd':100,'wave_id':'previous','authorized_wave_ids':['previous','wave01']}
            old=Budget(Path(d),Path(d)/'ledger',policy)
            old.reserve_many([dict(key='prior',provider='openai',paper='prior',phase='read',reserved=89.9)])
            old.settle('prior',89.9,{})
            new=Budget(Path(d),Path(d)/'ledger',{**policy,'wave_id':'wave01'})
            with self.assertRaises(BudgetStop):new.reserve_many([dict(key='new',provider='openai',paper='new',phase='read',reserved=.11)])
            self.assertAlmostEqual(new.totals()['full_openai_usd_maximum'],89.9)
    def test_standard_replays_saved_receipt_without_network(self):
        import vision_standard as v
        from unittest.mock import patch
        class NoNetwork:pass
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);policy={**POLICY,'wave_id':'wave01'}
            v.save(root/'run_policy.json',policy);budget=Budget(root,root/'ledger',policy)
            args=dict(model='gpt-6.1-terra',max_output_tokens=4096);job=dict(paper_id='paper',job_id='figure',crop_sha256='hash')
            finalargs={**args,'service_tier':'default','prompt_cache_key':'ca_production_standard_v4_read'}
            digest=v.hashtext(v.packed(finalargs));cid='read_figure_0_'+digest[:12];folder=root/'standard_requests/paper'/cid
            key='wave01/paper/'+cid;budget.reserve_many([dict(key=key,provider='openai',paper='paper',phase='read',reserved=.03)])
            v.save(folder/'provider_receipt.json',dict(id='response',status='completed',usage=dict(input_tokens=100,output_tokens=20),output=[dict(type='message',content=[dict(type='output_text',text='{"items":[],"unresolved":[]}')])]))
            with patch.object(v,'OUT',root),patch.object(v,'Budget',lambda:budget),patch.object(v,'arguments',lambda *a:(args,{'type':'object'})):
                result=v.request(NoNetwork(),job,'read',[])
                self.assertEqual(result['status'],'complete');self.assertLess(budget.totals()['openai_usd'],.03)
                self.assertEqual(v.request(NoNetwork(),job,'read',[])['response_id'],'response')
if __name__=='__main__':unittest.main()
