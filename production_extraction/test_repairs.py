import unittest,math,copy,tempfile
from unittest.mock import patch
from pathlib import Path
from provenance import quote_match,bind_provenance
from gate import sd_value,independent_n,identity,mean_issues
from strata import infer_stratum
from common import Budget,BudgetStop
from vision_compact import escalate,prepare,chunk_items,routed_read,LUNA,TERRA
from text_retest import validate_references,validate_target_evidence,header_only
from full_budget_guard import FullBatchBudget

class Repairs(unittest.TestCase):
    def test_layout(self):
        for q,s in [('main–-plot','main-–plot'),('4 × 3 replications','4 \x04 3 replications'),('50 kg ha−1','50 kg ha\x021'),('three replications','three\n  replications')]:self.assertTrue(quote_match(q,s)[0])
        self.assertFalse(quote_match('value -3.4','value 3.4')[0]);self.assertFalse(quote_match('value -3.4','value \x023.4')[0])
        self.assertFalse(quote_match('years included in research','years include in research')[0])
        self.assertFalse(quote_match('value 3.4','value 3.5')[0])
    def test_fragments(self):
        a='The first treatment was ploughed';b='The second treatment was not tilled'
        self.assertTrue(quote_match(a+' ... '+b,a+' and some omitted text. '+b)[0])
        self.assertFalse(quote_match(b+' ... '+a,a+' then '+b)[0])
        self.assertTrue(quote_match('CT','CT | ZT',True)[0]);self.assertFalse(quote_match('CT','CCT | ZTT',True)[0])
    def test_se_and_n(self):
        r={'uncertainty_type':'SE','uncertainty_value':2,'error_status':'read','unit_reported':'kg/ha','independent_n':3,'n_unit':'plots'}
        self.assertAlmostEqual(sd_value(r,3)[0],2*math.sqrt(3)/1000)
        self.assertEqual(sd_value(r,None)[1],'SE_requires_independent_n')
        exp={'experimental_unit':'subplot','n_scope':'independent_units_per_arm'}
        self.assertEqual(independent_n(r,{},exp),(3,None))
        self.assertIsNone(independent_n(r,{},dict(exp,n_scope='total_units_only'))[0])
        self.assertIsNone(independent_n(dict(r,n_unit='cores'),{},exp)[0])
    def test_positive_baseline_null(self):
        r={'mean_value':3,'mean_status':'read','is_change_score':False,'is_baseline_zero':None}
        self.assertFalse(any('baseline' in x or 'nonpositive' in x for x in mean_issues(r)))
        self.assertIn('nonpositive_mean_no_logRR',mean_issues(dict(r,mean_value=0)))
        self.assertIn('explicit_baseline_zero_no_logRR',mean_issues(dict(r,is_baseline_zero=True)))
        self.assertIn('change_score_or_unknown_no_logRR',mean_issues(dict(r,is_change_score=True)))
    def test_sites_and_aggregate_rows(self):
        self.assertNotEqual(identity({'site_id':'a'},False),identity({'site_id':'b'},False))
        table='<table><tr><td>District</td><td>Yield</td></tr><tr><td></td><td>Rotation</td></tr><tr><td>Site A</td><td>RW</td></tr><tr><td>Mean</td><td></td></tr><tr><td>Mean</td><td></td></tr></table>'
        sources=[{'source_id':'t','kind':'archived_table','text':table}]+[{'source_id':str(i),'kind':'archived_table_row','parent_source_id':'t','row_number':i} for i in (3,4,5)]
        rows=[infer_stratum({'provenance':[{'source_id':str(i)}]},{'sources':sources}) for i in (3,4,5)]
        self.assertEqual(rows[0]['stratum_label_reported'],'RW');self.assertNotEqual(rows[1]['stratum_id'],rows[2]['stratum_id']);self.assertEqual(rows[1]['site_id'],'')
    def test_atomic_dual_budget(self):
        with tempfile.TemporaryDirectory() as d,patch('common.OUT',Path(d)):
            b=Budget(Path(d)/'b.db',cap=15,usd_cap=1)
            b.reserve('a',6,'openai','vision','test')
            with self.assertRaises(BudgetStop):b.reserve('b',2.1,'openai','vision','test')
            b.settle('a',{},None,None)
            b.reserve('c',2,'openai','vision','test')
            with self.assertRaises(BudgetStop):b.reserve('d',8,'deepseek','text','test')
            self.assertEqual(b.totals()['openai_usd_upper'],1)
    def test_arm_references(self):
        arms=[{'arm_id':'t','experiment_id':'e'}]
        validate_references({'observations':[{'arm_id':'t','experiment_id':'e'}]},arms,{'e'})
        for row in ({'arm_id':'x','experiment_id':'e'},{'arm_id':'t','experiment_id':'other'}):
            with self.assertRaises(ValueError):validate_references({'observations':[row]},arms,{'e'})
    def test_point_route(self):
        row={'status':'read','mean':10,'lo':9.8,'hi':10.2,'error_status':'type_undefined'}
        self.assertEqual(escalate(row),[])
        self.assertEqual(escalate(dict(row,error_status='not_reported')),[])
        self.assertEqual(escalate(dict(row,status='slot_not_in_figure',mean=None)),[])
        self.assertEqual(escalate(dict(row,status='point_overlap',mean=None)),['point_overlap'])
        self.assertEqual(escalate(dict(row,error_status='bar_unclear')),['bar_unclear'])
        self.assertEqual(escalate(dict(row,lo=8,hi=12)),['reading_interval_wider_than_10pct'])
    def test_frozen_slots_have_no_values(self):
        p=prepare();self.assertEqual(len(p['jobs']),12)
        self.assertEqual(len({j['paper_id'] for j in p['jobs']}),6)
        for job in p['jobs']:
            self.assertEqual(len(job['items']),len({x['item_id'] for x in job['items']}))
            for r in job['items']:
                self.assertFalse({'mean','mean_value','uncertainty_value','reading_interval_low','reading_interval_high','value_raw','visual_locator'}&set(r))
            self.assertTrue(all(len(c)<=16 for c in chunk_items(job)))
    def test_router_only_sends_flagged_item(self):
        sent=[];job={'items':[{'item_id':'a'},{'item_id':'b'}]}
        def fake(client,job,items,model,index):
            sent.append((model,[i['item_id'] for i in items]))
            return {'status':'complete','usd':0,'data':{'items':[{'item_id':i['item_id'],'status':'point_overlap' if model==LUNA and i['item_id']=='b' else 'read','mean':10,'lo':9.8,'hi':10.2,'error_status':'type_undefined'} for i in items]}}
        with patch('vision_compact.request',fake):result=routed_read(None,job)
        self.assertEqual(sent,[(LUNA,['a','b']),(TERRA,['b'])]);self.assertEqual(result['escalated_item_ids'],['b'])
    def test_target_row_scope(self):
        table='<table><tr><td>Treatment</td><td>Yield</td></tr><tr><td>NT</td><td>4.8</td></tr></table>'
        self.assertNotIn('4.8',header_only(table))
        row={'arm_id':'nt','mean_value':4.8,'provenance':[{'quote':'NT | 4.8'}]}
        validate_target_evidence({'observations':[row]},[{'kind':'table_row','text':'NT | 4.8'}])
        with self.assertRaises(ValueError):validate_target_evidence({'observations':[row]},[{'kind':'table_row','text':'Treatment | Yield'}])
        with self.assertRaises(ValueError):validate_target_evidence({'observations':[{**row,'mean_value':5.8}]},[{'kind':'table_row','text':'NT | 4.8'}])
    def test_frozen_full_pool_and_dollar_caps(self):
        with tempfile.TemporaryDirectory() as d,patch('common.OUT',Path(d)):
            path=Path(d)/'full.db'
            with self.assertRaises(BudgetStop):FullBatchBudget(path,{'full_batch_authorized':False})
            self.assertFalse(path.exists())
            b=FullBatchBudget(path,{'full_batch_authorized':True,'hard_cap_usd':100,'soft_stop_usd':90})
            b.reserve('normal',89*8,'openai','batch','synthetic')
            with self.assertRaises(BudgetStop):b.reserve('soft_fail',2*8,'openai','batch','synthetic')
            b.reserve('recovery',10*8,'openai','recovery','synthetic',is_recovery=True)
            with self.assertRaises(BudgetStop):b.reserve('hard_fail',2*8,'openai','recovery','synthetic',is_recovery=True)

if __name__=='__main__':unittest.main()
