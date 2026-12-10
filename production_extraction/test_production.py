"""Offline safety regressions; these never call a provider."""
import tempfile,unittest,concurrent.futures,copy
from pathlib import Path
from unittest.mock import patch
import common
from common import Budget,BudgetStop,openai_cost
from full_budget_guard import FullDeepSeekBudget,FullBatchBudget
from semantics import normalize_unit,validate_locations,metric_key
from provenance import quote_match
from gate import sd_value,independent_n,mean_issues

class Safety(unittest.TestCase):
    def test_atomic_trial_cap(self):
        with tempfile.TemporaryDirectory() as td,patch.object(common,'OUT',Path(tempfile.mkdtemp())):
            p={'deepseek_cap_cny':8,'openai_cap_usd':.8,'trial_cap_cny':15,'deepseek_per_paper_max_calls':12,'deepseek_per_paper_cap_cny':1}
            b=Budget(Path(td)/'trial.sqlite',p)
            def reserve(i):
                try:b.reserve_many([dict(key=str(i),provider='openai',paper='p',phase='read',reserved=.1)]);return True
                except BudgetStop:return False
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as e:passed=list(e.map(reserve,range(20)))
            self.assertEqual(sum(passed),8)
            b2=Budget(b.path,p);self.assertAlmostEqual(b2.totals()['openai_maximum_usd'],.8)
    def test_per_paper_caps(self):
        with tempfile.TemporaryDirectory() as td,patch.object(common,'OUT',Path(td)):
            p={'deepseek_cap_cny':8,'openai_cap_usd':.8,'trial_cap_cny':15,'deepseek_per_paper_max_calls':2,'deepseek_per_paper_cap_cny':1}
            b=Budget(Path(td)/'trial.sqlite',p)
            for i in range(2):b.reserve_many([dict(key=str(i),provider='deepseek',paper='p',phase='body',reserved=.2)])
            with self.assertRaises(BudgetStop):b.reserve_many([dict(key='3',provider='deepseek',paper='p',phase='body',reserved=.01)])
            with self.assertRaises(BudgetStop):b.reserve_many([dict(key='4',provider='deepseek',paper='q',phase='body',reserved=1.01)])
    def test_full_independent_breakers(self):
        with tempfile.TemporaryDirectory() as td:
            for cls,soft,hard in ((FullDeepSeekBudget,800,1000),(FullBatchBudget,90,100)):
                b=cls(Path(td)/(str(soft)+'.sqlite'))
                with self.assertRaises(BudgetStop):b.reserve('frozen',.01)
                b.authorized=True;b.reserve('first',soft)
                with self.assertRaises(BudgetStop):b.reserve('regular',.01)
                b.reserve('recovery',hard-soft,recovery=True)
                with self.assertRaises(BudgetStop):b.reserve('overflow',.01,recovery=True)
    def test_units_not_casefold_mass(self):
        self.assertEqual(normalize_unit('Mg ha−1'),'Mg/ha');self.assertEqual(normalize_unit('mg ha−1'),'mg/ha')
        self.assertEqual(normalize_unit('g C kg−1'),'g/kg')
        for unit in ('Mg/ha','g/kg'):
            self.assertNotEqual(metric_key(dict(outcome_domain='SOC',unit_reported=unit)),('',''))
        self.assertNotEqual(metric_key(dict(outcome_domain='SWC',unit_reported='mm',is_change_score=True)),metric_key(dict(outcome_domain='SWC',unit_reported='mm',is_change_score=False)))
    def test_location_arm_alias_rejected(self):
        inv={'treatment_arms':[dict(arm_id='a',arm_label_reported='RT_H')]}
        with self.assertRaises(ValueError):validate_locations([dict(site_name_reported='RT H')],inv)
        with self.assertRaises(ValueError):validate_locations([dict(site_name_reported='North (RT_H)')],inv)
        validate_locations([dict(site_name_reported='North district')],inv)
    def test_accepted_gate_regressions(self):
        self.assertTrue(quote_match('no–till 2 × 3','no-till 2 x 3')[0])
        self.assertFalse(quote_match('12.1','12.9')[0])
        self.assertEqual(sd_value(dict(uncertainty_value=2,uncertainty_type='SE',error_status='read',unit_reported='g/kg'),4),(4,None))
        self.assertEqual(independent_n(dict(independent_n=4,n_unit='plots'),{},dict(experimental_unit='subplot',n_scope='independent_units_per_arm')),(4,None))
        self.assertNotIn('explicit_baseline_zero_no_logRR',mean_issues(dict(mean_value=1,mean_status='read',is_baseline_zero=None)))
    def test_batch_half_price(self):
        u=dict(input_tokens=10000,output_tokens=1000,input_tokens_details={'cached_tokens':2000})
        self.assertAlmostEqual(openai_cost(u,True)*2,openai_cost(u,False))

if __name__=='__main__':unittest.main()
