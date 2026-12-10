import copy
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from .checks import grid_coverage, units, standardized, locked_rework, diff_cells, check_cell
from .assembly import assemble, pair_rows
from .budget import Budget, BudgetStop, PaperStop, HardStop, classify_error, maximum_cost
from .fixtures import inventory, value, responder
from .schema import validate_inventory
from .util import RUN, write, sha256, PLAN_SHA256, MODEL
from .score_dev30 import score_pairs, compatible

def packet():return {'paper_id':'SYNTH','regions':[]}

def row(g,s):
    v=value(g,s)
    return {**g,**v,**standardized(g,v),'arm_observation_id':g['cell_id'],'mean_status':'read','error_status':'read',
        'paper_id':'SYNTH','data_location_type':'table','source_pdf_sha256':'mock','quality_flags':[],
        'provenance':[{'source_id':s['source_id'],'quote':'6.0 5.0 0.5','location':'row','quote_match':True}],
        'cell_binding_checked':True,'core_evidence_located':True,'source_id':s['source_id']}

def policy():return {'wave_id':'test','allowed_paper_ids':['A','B','C','D'],'wave_openai_cap_usd':25,
        'combined_cap_cny':200,'usd_cny_budget_rate':8,'deepseek_per_paper_max_calls':0,
        'deepseek_per_paper_cap_cny':0,'per_paper_cap_usd':1.5,'allowed_providers':['openai']}

def startup_packets(folder,ids):
    from .packet import INPUT_MODE,PAGE_DPI
    files=[]
    for pid in ids:
        path=folder/'packets'/pid/'packet.json'
        write(path,{'paper_id':pid,'input_mode':INPUT_MODE,'source_registry_origin':'P1_model_answer_only','pages':[{'dpi':PAGE_DPI}]})
        files.append({'path':str(path.resolve()),'sha256':sha256(path),'bytes':path.stat().st_size})
    return files

class V6Tests(unittest.TestCase):
    def setUp(self):
        (RUN/'tests').mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=RUN/'tests');self.folder=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()
    def test_inventory_contract(self):validate_inventory(inventory(packet()))
    def test_provider_schema_has_explicit_enum_types(self):
        from .schema import api_schema, INV
        def walk(node):
            if isinstance(node,dict):
                if 'enum' in node:self.assertIn('type',node)
                for v in node.values():walk(v)
            elif isinstance(node,list):
                for v in node:walk(v)
        walk(api_schema(INV))
    def test_scorer_canonical_water_and_carbon_pool(self):
        base={'treatment_label':'NT','control_label':'CT','year_or_season':'2000','aggregation_basis':'cell','depth':'','crop':'wheat'}
        self.assertTrue(compatible({**base,'outcome_domain':'SWC','outcome_metric':'volumetric','measurement_basis':'volumetric'},
                                   {**base,'outcome':'soil water content','measurement_basis':'volumetric'}))
        self.assertFalse(compatible({**base,'outcome_domain':'SOC','outcome_metric':'soc_concentration','carbon_pool':'aggregate_fraction'},
                                    {**base,'outcome':'SOC concentration'}))
    def test_grid_coverage(self):
        g=[{'cell_id':'a'},{'cell_id':'b'}]
        self.assertTrue(grid_coverage(g,g)['complete'])
        for cells in ([{'cell_id':'a'}],[{'cell_id':'a'},{'cell_id':'a'}],[*g,{'cell_id':'x'}]):
            self.assertFalse(grid_coverage(g,cells)['complete'])
    def test_no_per_date_pairs(self):
        inv=inventory(packet());s=inv['source_registry'][0];rows=[]
        for g in s['grid']:
            for date in ('day 1','day 2','day 3'):
                r=row(g,s);r.update(timepoint_scope='repeated_measures',timepoint_within_year=date,cell_id=g['cell_id']+date,
                    arm_observation_id=g['cell_id']+date);rows.append(r)
        _,pairs=assemble('SYNTH',inv,rows,self.folder)
        self.assertEqual(len(pairs),1)
        self.assertEqual(pairs[0]['timepoint_scope'],'repeated_measures')
        self.assertIsNone(pairs[0]['treatment_mean_standard'])
        self.assertEqual(len(pairs[0]['treatment_repeated_measurements']),3)
    def test_seasonal_aggregate_preferred_without_pooling(self):
        inv=inventory(packet());s=inv['source_registry'][0];r=row(s['grid'][0],s)
        dated=copy.deepcopy(r);dated.update(timepoint_scope='date',timepoint_within_year='day1',mean_value=100)
        got=pair_rows([r,dated]);self.assertEqual(len(got),1);self.assertEqual(got[0]['mean_value'],6)
    def test_carbon_pool_separation(self):
        inv=inventory(packet());s=inv['source_registry'][1]
        rows=[row(g,s) for g in s['grid']];rows[1]['carbon_pool']='labile_fraction'
        _,pairs=assemble('SYNTH',inv,rows,self.folder);self.assertEqual(pairs,[])
    def test_fraction_label_separation(self):
        inv=inventory(packet());s=inv['source_registry'][1]
        rows=[row(g,s) for g in s['grid']]
        for r in rows:r['carbon_pool']='aggregate_fraction'
        rows[0]['carbon_pool_label']='250-2000 um';rows[1]['carbon_pool_label']='<250 um'
        _,pairs=assemble('SYNTH',inv,rows,self.folder);self.assertEqual(pairs,[])
    def test_crop_phase_separation(self):
        inv=inventory(packet());s=inv['source_registry'][0];rows=[row(g,s) for g in s['grid']]
        rows[1]['crop_phase']='vegetative';_,pairs=assemble('SYNTH',inv,rows,self.folder);self.assertEqual(pairs,[])
    def test_yield_and_squared_variance_units(self):
        inv=inventory(packet());s=inv['source_registry'][0];rows=[row(g,s) for g in s['grid']]
        _,pairs=assemble('SYNTH',inv,rows,self.folder)
        p=pairs[0];self.assertEqual(p['unit_standard'],'kg/ha');self.assertEqual(p['treatment_mean_standard'],6000)
        self.assertEqual(p['treatment_sd_standard'],500);self.assertEqual(p['treatment_variance_standard'],250000)
    def test_swc_percent_fraction(self):
        g={'outcome_domain':'SWC','outcome_metric':'volumetric'}
        v={'unit_reported':'%','mean_value':25,'uncertainty_value':3,'uncertainty_type':'SD'}
        s=standardized(g,v);self.assertEqual(s['mean_standard'],.25);self.assertAlmostEqual(s['variance_standard'],.0009)
    def test_unknown_unit_never_assumed(self):self.assertEqual(units('Yield','grain_dry','mg/ha'),(None,None))
    def test_se_needs_independent_n_evidence(self):
        g={'outcome_domain':'Yield','outcome_metric':'grain_dry'}
        v={'unit_reported':'Mg/ha','mean_value':5,'uncertainty_value':.1,'uncertainty_type':'SE','independent_n':4,'uncertainty_n_scope':'unresolved'}
        self.assertIsNone(standardized(g,v)['sd_standard'])
        v['uncertainty_n_scope']='independent_units_per_arm'
        self.assertIsNone(standardized(g,v)['sd_standard'])
        self.assertEqual(standardized(g,v,validated_n=4)['sd_standard'],200)
    def test_locked_source_binding(self):
        old=[{'cell_id':'x','mean_value':1,'quote':'1','location':'A'}];new=copy.deepcopy(old)
        new[0]['mean_value']=2
        findings=[{'cell_id':'x','fields':['mean_value']}]
        self.assertEqual(locked_rework(old,new,findings)[0]['mean_value'],2)
        new[0]['location']='B'
        with self.assertRaises(ValueError):locked_rework(old,new,findings)
    def test_locked_passed_cell(self):
        old=[{'cell_id':'x','mean_value':1},{'cell_id':'y','mean_value':2}];new=copy.deepcopy(old);new[1]['mean_value']=3
        with self.assertRaises(ValueError):locked_rework(old,new,[{'cell_id':'x','fields':['mean_value']}])
    def test_figure_interval_overlap(self):
        inv=inventory(packet());s=inv['source_registry'][1];a=value(s['grid'][0],s);b=copy.deepcopy(a)
        b['mean_value']+=.1;b['reading_interval_low']+=.1;b['reading_interval_high']+=.1
        self.assertEqual(diff_cells([a],[b],True),[])
        b['mean_value']+=2;b['reading_interval_low']+=2;b['reading_interval_high']+=2
        self.assertTrue(diff_cells([a],[b],True))
    def test_absent_native_value_and_quote_are_flags(self):
        inv=inventory(packet());s=inv['source_registry'][0];g=s['grid'][0];v=value(g,s)
        errors,_=check_cell(g,v,s,'unrelated 1 2','unrelated 1 2')
        self.assertIn('H01',{x['code'] for x in errors});self.assertIn('R02',{x['code'] for x in errors})
    def test_hard_stop_http_boundaries(self):
        for status in (400,401,402,403,404,422):
            exc=Exception();exc.status_code=status;self.assertEqual(classify_error(exc),'hard_stop')
        self.assertEqual(classify_error(PaperStop()),'paper_failure')
        self.assertEqual(classify_error(BudgetStop()),'hard_stop')
    def test_maximum_cost(self):self.assertAlmostEqual(maximum_cost(1000,1000),.00689)
    def test_paper_reservation_cap(self):
        budget=Budget(self.folder,policy=policy())
        budget.reserve_many([{'key':'1','provider':'openai','paper':'A','phase':'x','reserved':1}])
        with self.assertRaises(PaperStop):budget.reserve_many([{'key':'2','provider':'openai','paper':'A','phase':'x','reserved':.6}])
        self.assertEqual(len(budget.records()),1)
    def test_total_cap_is_hard_stop(self):
        p=policy();p['wave_openai_cap_usd']=1
        budget=Budget(self.folder,policy=p)
        with self.assertRaises(BudgetStop):budget.reserve_many([{'key':'1','provider':'openai','paper':'A','phase':'x','reserved':1.1}])
    def test_unknown_usage_keeps_reservation(self):
        budget=Budget(self.folder,policy=policy());budget.reserve_many([{'key':'1','provider':'openai','paper':'A','phase':'x','reserved':1.2}])
        budget.settle('1',None,{});self.assertEqual(budget.totals()['openai_usd_maximum'],1.2)
        with self.assertRaises(PaperStop):budget.reserve_many([{'key':'2','provider':'openai','paper':'A','phase':'x','reserved':.4}])
    def test_concurrent_reservations_are_atomic(self):
        p=policy();p['wave_openai_cap_usd']=2
        budget=Budget(self.folder,policy=p)
        def reserve(i):
            try:budget.reserve_many([{'key':str(i),'provider':'openai','paper':'ABCD'[i],'phase':'x','reserved':1}]);return True
            except BudgetStop:return False
        with ThreadPoolExecutor(4) as pool:results=list(pool.map(reserve,range(4)))
        self.assertEqual(sum(results),2);self.assertEqual(budget.totals()['openai_usd_maximum'],2)
    def test_duplicate_dispatch_refused(self):
        b=Budget(self.folder,policy=policy());item={'key':'1','provider':'openai','paper':'A','phase':'x','reserved':1}
        b.reserve_many([item])
        with self.assertRaises(BudgetStop):b.reserve_many([item])
    def test_scorer_precision_recall_values(self):
        p={'paper_id':'SYNTH','pair_id':'p','outcome_domain':'Yield','outcome_metric':'grain_dry','crop':'wheat',
           'treatment_arm_label':'NT','control_arm_label':'CT','year':'2000','season':'','measurement_basis':'dry grain',
           'aggregation_level':'cell','treatment_mean_standard':6000,'control_mean_standard':5000,
           'treatment_n':3,'control_n':3,'treatment_sd_standard':500,'control_sd_standard':500}
        comparison={'outcome':'grain yield','treatment_label':'NT','control_label':'CT','crop':'wheat','year_or_season':'2000',
                    'depth':'','measurement_basis':'dry grain','aggregation_basis':'cell'}
        ref={'id':'r','paper_id':'SYNTH','included':True,'invalid':False,'comparison':comparison,
             'values':{'treatment_mean':6,'control_mean':5,'treatment_n':3,'control_n':3,'treatment_sd':.5,'control_sd':.5,'unit':'Mg/ha'},
             'values_status':'resolved','values_label':'model_2of2_unverified','basis':'dual_checker_enumeration','item':{}}
        unknown=copy.deepcopy(p);unknown.update(pair_id='u',year='2001')
        scored=score_pairs([p,unknown],[ref])
        self.assertEqual(scored['precision']['counts'],{'valid':1,'unknown':1})
        self.assertEqual(scored['precision']['lower'],.5);self.assertEqual(scored['precision']['upper'],1)
        self.assertEqual(scored['recall']['dual_checker_enumeration']['captured']['numerator'],1)
        self.assertEqual(scored['core_values']['numerator'],6)
        p['treatment_mean_standard']=7000
        self.assertEqual(score_pairs([p],[ref])['core_values']['numerator'],5)
        invalid=copy.deepcopy(ref);invalid.update(id='bad',included=False,invalid=True)
        self.assertEqual(score_pairs([p],[invalid])['precision']['counts'],{'invalid':1})
    def test_non_cropped_reference_excluded(self):
        inv=inventory(packet());inv['treatment_arms'][1]['reference_plot']=True
        s=inv['source_registry'][0];_,pairs=assemble('SYNTH',inv,[row(g,s) for g in s['grid']],self.folder)
        self.assertEqual(pairs,[])
    def test_surveys_deferred(self):
        inv=inventory(packet());inv['paper']['study_design_class']='observational_survey'
        s=inv['source_registry'][0];_,pairs=assemble('SYNTH',inv,[row(g,s) for g in s['grid']],self.folder)
        self.assertEqual(pairs,[])
    def test_wfps_and_depletion_excluded(self):
        from .assembly import exclusion
        inv=inventory(packet());g=inv['source_registry'][0]['grid'][0];arm=inv['treatment_arms'][0]
        for metric_name in ('WFPS','signed_water_depletion'):
            g.update(outcome_domain='SWC',outcome_metric=metric_name)
            self.assertTrue(exclusion(g,arm,inv))
    def test_unbound_cell_does_not_cascade_H12_to_H01(self):
        inv=inventory(packet());s=inv['source_registry'][0];rows=[row(g,s) for g in s['grid']]
        rows[0]['cell_binding_checked']=False
        _,pairs=assemble('SYNTH',inv,rows,self.folder)
        self.assertNotIn('H01',pairs[0]['flag_codes'])
        self.assertNotIn('H12',pairs[0]['flag_codes'])
    def test_frozen_inventory_rejects_count_or_identity_change(self):
        inv=inventory(packet());inv['source_registry'][0]['expected_cell_count']=4
        with self.assertRaises(ValueError):validate_inventory(inv)
        inv=inventory(packet());inv['source_registry'][0]['grid'][0]['arm_id']='missing'
        with self.assertRaises(ValueError):validate_inventory(inv)
    def test_hard_stops_integrity_and_database(self):
        import sqlite3
        for exc in (sqlite3.DatabaseError('x'),FileNotFoundError('x'),ValueError('integrity mismatch'),ValueError('invalid or excess settlement')):
            self.assertEqual(classify_error(exc),'hard_stop')
    def test_startup_policy_and_inputs_before_prompt(self):
        from .launch import self_check, main
        ids=[f'P{i}' for i in range(30)]
        f=self.folder/'input.txt';f.write_text('frozen','utf8')
        write(self.folder/'input_manifest.json',{'selected_paper_ids':ids,'files':[
            {'path':str(f),'sha256':sha256(f),'bytes':f.stat().st_size},*startup_packets(self.folder,ids)]})
        from .util import read
        pol=read(RUN/'run_policy.json')
        pol.update(allowed_paper_ids=ids,input_manifest_sha256=sha256(self.folder/'input_manifest.json'))
        write(self.folder/'run_policy.json',pol);h=sha256(self.folder/'run_policy.json')
        self.assertEqual(self_check(self.folder,h),pol)
        with self.assertRaises(HardStop):self_check(self.folder,'0'*64)
        f.write_text('changed','utf8')
        with self.assertRaises(HardStop):self_check(self.folder,h)
        with patch('extraction_v6.launch.self_check',side_effect=HardStop('test mismatch')),patch('extraction_v6.launch.getpass.getpass') as prompt:
            self.assertEqual(main(['--execution-mode','live','--policy-sha256',h,'--execute']),2);prompt.assert_not_called()
    def test_dense_grid_slices_blindness_and_bounded_rework(self):
        import fitz
        from .pipeline import paper_pipeline
        from .transport import MockTerra
        from .fixtures import blind_inventory
        from .offline import network_denied
        doc=fitz.open();page=doc.new_page();page.insert_text((30,30),'MOCK a MOCK b MOCK mean 6.0 5.0 0.5')
        pdf=self.folder/'paper.pdf';doc.save(pdf)
        doc.close()
        from .packet import build_packet
        p,_=build_packet({'paper_id':'SYNTH','pdf_path':str(pdf),'pdf_sha256':sha256(pdf)},self.folder/'packet')
        inv=inventory(p);source=inv['source_registry'][0];original=copy.deepcopy(source['grid']);source['grid']=[]
        for i in range(31):
            for g in original:
                cell=copy.deepcopy(g);cell.update(cell_id='table'+str(i)+'_'+g['arm_id'],measurement_year=str(1980+i));source['grid'].append(cell)
        source['expected_cell_count']=62
        def answers(phase,messages):
            if phase in ('inventory','inventory_reconcile'):return copy.deepcopy(inv)
            if phase=='inventory_blind':return blind_inventory(inv)
            payload=json.loads(messages[0]['content'][0]['text'])
            return {'cells':[value(g,payload['source']) for g in payload['grid']]}
        transport=MockTerra(answers)
        with network_denied() as attempts:result=paper_pipeline(p,transport,self.folder/'run')
        self.assertEqual(attempts,[]);self.assertEqual(result['observations'],64)
        extract=[r for r in transport.messages if r['phase'].startswith('extract_')]
        self.assertEqual(len(extract),3)
        for call in extract:
            self.assertLessEqual(len(json.loads(call['messages'][0]['content'][0]['text'])['grid']),60)
        for call in transport.messages:
            if call['phase'].startswith('verify_'):
                self.assertEqual(len(call['messages']),1);self.assertEqual(call['messages'][0]['role'],'user')
        repair=[r['phase'] for r in transport.messages if r['phase'].startswith('rework_')]
        self.assertEqual(len(repair),len(set(repair)))
    def test_paid_transport_refuses_cap_before_generation(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from .transport import PaidTerra
        from .budget import StopController
        from .schema import EXTRACT
        b=Budget(self.folder,policy=policy());controller=StopController(self.folder)
        client=PaidTerra.__new__(PaidTerra)
        count=Mock(return_value=SimpleNamespace(input_tokens=100000))
        create=Mock()
        client.client=SimpleNamespace(responses=SimpleNamespace(input_tokens=SimpleNamespace(count=count),create=create))
        client.budget=b;client.controller=controller;client.pid='A';client.folder=self.folder/'paper';client.calls=[]
        b.reserve_many([{'key':'previous','provider':'openai','paper':'A','phase':'x','reserved':1.4}])
        with self.assertRaises(PaperStop):client.call('extract','test',[],EXTRACT,16384)
        count.assert_called_once();create.assert_not_called();self.assertFalse(controller.event.is_set())
    def test_paid_transport_http_failure_stops_and_retains_reservation(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from .transport import PaidTerra
        from .budget import StopController
        from .schema import EXTRACT
        b=Budget(self.folder,policy=policy());controller=StopController(self.folder)
        failure=Exception('do not log provider payload');failure.status_code=401
        client=PaidTerra.__new__(PaidTerra)
        create=Mock(side_effect=failure)
        client.client=SimpleNamespace(responses=SimpleNamespace(input_tokens=SimpleNamespace(count=Mock(return_value=SimpleNamespace(input_tokens=1000))),create=create))
        client.budget=b;client.controller=controller;client.pid='A';client.folder=self.folder/'paper';client.calls=[]
        with self.assertRaises(Exception):client.call('extract','test',[],EXTRACT,1000)
        self.assertTrue(controller.event.is_set());self.assertEqual(b.records()[0]['state'],'unknown');create.assert_called_once()
        with self.assertRaises(HardStop):client.call('extract2','test',[],EXTRACT,1000)
        self.assertEqual(create.call_count,1)

if __name__=='__main__':unittest.main(verbosity=2)
