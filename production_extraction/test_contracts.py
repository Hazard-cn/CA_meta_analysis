"""Synthetic boundary tests; no development-paper inputs or paid requests."""
import concurrent.futures,copy,json,math,os,tempfile,unittest
from pathlib import Path
from common import Budget,BudgetStop
from gate import identity,mean_issues,independent_n,sd_value,management_class,unit_info

def reserve_worker(path,n):
    try:Budget(path,cap=1).reserve(str(n),.2,'test','budget','synthetic');return True
    except BudgetStop:return False

class BoundaryTests(unittest.TestCase):
    def test_cross_process_budget_reservation(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/'budget.sqlite');Budget(path,1)
            with concurrent.futures.ProcessPoolExecutor(4) as p:out=list(p.map(reserve_worker,[path]*24,range(24)))
            self.assertEqual(sum(out),5);self.assertEqual(Budget(path,1).totals()['reserved_cny'],1)
    def test_unknown_usage_stops_new_requests(self):
        with tempfile.TemporaryDirectory() as d:
            b=Budget(Path(d)/'b.sqlite',1);b.reserve('a',.1,'test','test','synthetic');b.settle('a',{})
            with self.assertRaises(BudgetStop):b.reserve('b',.1,'test','test','synthetic')
    def test_change_and_zero_protection(self):
        x={'mean_value':0,'mean_status':'read','is_change_score':True,'is_baseline_zero':True}
        reasons=mean_issues(x)
        self.assertIn('nonpositive_mean_no_logRR',reasons);self.assertIn('change_score_or_unknown_no_logRR',reasons);self.assertIn('baseline_zero_or_unknown_no_logRR',reasons)
    def test_independent_survey_n_and_se_conversion(self):
        r={'independent_n':12,'n_unit':'paired_fields','uncertainty_value':2,'uncertainty_type':'SE','error_status':'read','unit_reported':'kg/ha'}
        exp={'experimental_unit':'paired_fields','n_scope':'independent_pairs'}
        n,err=independent_n(r,{},exp);self.assertEqual(n,12);self.assertIsNone(err)
        sd,_=sd_value(r,n);self.assertAlmostEqual(sd**2,4*12*.001**2)
        self.assertIsNone(independent_n(r,{},dict(exp,n_scope='total_units_only'))[0])
        self.assertIsNone(independent_n({}, {},exp)[0])
    def test_pair_identity_retains_year_depth_and_zero(self):
        a={'experiment_id':'synthetic','arm_id':'x','soil_depth_top_cm':0,'soil_depth_bottom_cm':10,'measurement_year':'2001','unit_reported':'t/ha','is_marginal_mean':False}
        self.assertNotEqual(identity(a,False),identity(dict(a,soil_depth_top_cm=None),False))
        self.assertNotEqual(identity(a,False),identity(dict(a,measurement_year='2002'),False))
        self.assertEqual(identity(a,False),identity(dict(a,unit_reported='kg/ha'),False))
        self.assertNotEqual(identity(a),identity(dict(a,arm_id='y')))
    def test_unknown_management_not_equal_and_evidence_wording_ignored(self):
        a={'n_fertilizer_kg_ha':None,'irrigation_events':[]}
        self.assertEqual(management_class(a,a,{})[0],'unclear')
        a={'irrigation_events':[{'season':'winter','amount_mm':50,'frequency':'once','evidence':'short'}]};b=copy.deepcopy(a);b['irrigation_events'][0]['evidence']='much longer source text'
        self.assertEqual(management_class(a,b,{'cointerventions_balanced':True,'common_management_explicitly_reported':True})[0],'tillage_only')
        b['irrigation_events'][0]['amount_mm']=100
        self.assertEqual(management_class(a,b,{})[0],'joint_intervention')
    def test_percentage_not_assumed_mass_fraction(self):
        self.assertEqual(unit_info('%'),('%',1));self.assertEqual(unit_info('Mg ha−1'),('Mg/ha',1));self.assertNotEqual(unit_info('mg/ha'),unit_info('Mg/ha'))

if __name__=='__main__':unittest.main()
