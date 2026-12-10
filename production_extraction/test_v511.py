"""Rule fixtures for v5.11. No provider requests or human source judgments."""
import copy, csv, json, tempfile, unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from review_decisions import (apply_decisions, fingerprint, review_queue, grouped_review_queue,
                              expand_queue_decisions, write_decision_rows, QUEUE_COLUMNS, RECORD_QUEUE_COLUMNS)
from gate import compute_tiers

class Decisions(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.folder=Path(self.temp.name)/'decisions'
        self.obs=dict(paper_id='p',arm_observation_id='o',mean_value=4,unit_reported='g/kg',flag_codes=['H01'],table_figure_id='Fig1')
        self.pair=dict(paper_id='p',pair_id='pair',comparison_id='c',treatment_observation_id='o',control_observation_id='z',flag_codes=['H01','R01'],own_flag_codes=['R01'])
        self.inv={'p':dict(experiments=[],comparisons=[],treatment_arms=[],site_registry=[])}
    def tearDown(self): self.temp.cleanup()
    def row(self,decision='verified',**kw):
        return dict(paper_id='p',record_id='o',fingerprint=fingerprint(self.obs,'observation'),flag_codes='H01',decision=decision,**kw)
    def apply(self,reviews): return apply_decisions(self.inv,[self.obs],[self.pair],self.folder,eligibility=[],reviews=reviews)
    def test_verified_resolves_inheritance_and_queue_counts(self):
        self.apply([self.row()]); self.assertEqual(self.obs['resolved_flags'],['H01']); self.assertEqual(self.pair['flag_codes'],['R01'])
        self.assertTrue(compute_tiers(self.pair['flag_codes'])['mean_tier_pass'])
        q=review_queue([self.obs,self.pair]); self.assertEqual(len(q),1); g=grouped_review_queue(q)[0]
        self.assertEqual((g['n_open'],g['n_decided']),(0,1))
    def test_unit_value_source_changes_stale_decision(self):
        for field,value in [('unit_reported','mg/kg'),('mean_value',5),('source_row_index',3),('measurement_year',2024),('soil_depth_top_cm',10)]:
            original=copy.deepcopy(self.obs); decision=self.row(); self.obs[field]=value
            self.apply([decision]); self.assertIn('H01',self.obs['flag_codes']); self.assertIn('R18',self.obs['flag_codes']); self.assertIn('H01',self.pair['flag_codes'])
            self.obs=original
    def test_changed_id_matches_fingerprint(self):
        decision=self.row(); decision['record_id']='old'; self.apply([decision]); self.assertEqual(self.obs['resolved_flags'],['H01'])
    def test_confirm_exclude_require_fingerprint(self):
        for action in ('confirmed','excluded'):
            decision=self.row(action);decision['fingerprint']='old';self.apply([decision]);self.assertIn('R18',self.obs['flag_codes']);self.assertNotEqual(self.obs.get('review_decision'),action)
    def test_corrected_flag_persists_without_tier_change(self):
        self.apply([self.row('corrected')]);self.assertIn('corrected_flag_persists',self.obs['flag_reasons']['H01']);self.assertIn('H01',self.pair['flag_codes'])
    def queue(self,code='H01',action='verify_all'):
        self.obs['flag_codes']=[code];q=review_queue([self.obs]);g=grouped_review_queue(q);g[0]['decision']=action
        delivery=Path(self.temp.name)/'delivery';delivery.mkdir(exist_ok=True)
        write_decision_rows(delivery/'review_queue.csv',g,QUEUE_COLUMNS);write_decision_rows(delivery/'review_queue_records.csv',q,RECORD_QUEUE_COLUMNS)
        return delivery,g[0]['group_id']
    def test_group_expansion_and_nonverifiable_refusal(self):
        for action,expected in [('verify_all','verified'),('confirm_all','confirmed'),('exclude_all','excluded')]:
            delivery,_=self.queue(action=action);expand_queue_decisions(delivery,self.folder)
            with (self.folder/'record_decisions.csv').open(encoding='utf-8-sig') as stream:rows=list(csv.DictReader(stream))
            self.assertEqual(rows[0]['decision'],expected);self.assertEqual(rows[0]['fingerprint'],fingerprint(self.obs,'observation'))
        delivery,gid=self.queue('W02')
        with self.assertRaisesRegex(ValueError,gid): expand_queue_decisions(delivery,self.folder)
    def test_owner_queue_includes_entities_not_inherited_pairs(self):
        self.inv['p']['treatment_arms']=[dict(arm_id='a',flag_codes=['R14'])]
        self.inv['p']['site_registry']=[dict(site_id='s',flag_codes=['R10'])]
        self.inv['p']['comparisons']=[dict(comparison_id='c',flag_codes=['H06'])]
        self.apply([])
        entities=[r for v in self.inv['p'].values() for r in v]
        codes=[r['flag_codes'] for r in review_queue([self.obs,self.pair]+entities)]
        self.assertEqual(sorted(codes),['H01','H06','R10','R14']);self.assertIn('H06',self.pair['flag_codes'])
    def test_r13_groups_all_scoped_actions(self):
        from review_decisions import read_csv
        for action in ('include','exclude','secondary'):
            row=dict(paper_id='p',record_id='e',scope='experiment',source_id='e',fingerprint='f',flag_codes=['R13'])
            q=review_queue([row]);g=grouped_review_queue(q);g[0]['decision']=action
            delivery=Path(self.temp.name)/'r13';delivery.mkdir(exist_ok=True)
            write_decision_rows(delivery/'review_queue.csv',g,QUEUE_COLUMNS);write_decision_rows(delivery/'review_queue_records.csv',q,RECORD_QUEUE_COLUMNS)
            expand_queue_decisions(delivery,self.folder)
            actual=read_csv(self.folder/'eligibility_decisions.csv')[0]
            self.assertEqual((actual['scope'],actual['target_id'],actual['decision']),('experiment','e',action))
    def test_pair_own_flags_survive_observation_verification(self):
        self.pair['own_flag_codes'].append('H01');self.apply([self.row()]);self.assertIn('H01',self.pair['flag_codes'])
    def test_site_and_arm_fingerprints_track_semantics(self):
        for scope,record,field,new in [('site',dict(coordinates_printed='1N',lat_deg=1,country='A'),'lat_deg',2),('arm',dict(arm_label_reported='A',metadata={'tillage_category':'NT'}),'metadata',{'tillage_category':'CT'})]:
            old=fingerprint(record,scope);record[field]=new;self.assertNotEqual(old,fingerprint(record,scope))

class Metadata(unittest.TestCase):
    def fixture(self):
        from metadata_bd import GROUPS
        inv=dict(experiments=[dict(experiment_id='e')],site_registry=[dict(site_id='s',arm_ids=['a','b'])],
                 treatment_arms=[dict(arm_id='a',experiment_id='e',arm_label_reported='A',tillage_category='no_till',management={'residue_action':'removed','cover_crop_present':False}),dict(arm_id='b',experiment_id='e',arm_label_reported='B',tillage_category='conventional_inversion',management={})],
                 comparisons=[dict(comparison_id='c',experiment_id='e',treatment_arm_id='a',control_arm_id='b',contrast_type='tillage_only')],
                 metric_registry=[dict(metric_id='m',outcome_domain='SOC')])
        bundle=dict(paper_id='p',pdf_sha256='hash',assets=[],sources=[dict(source_id='p1',physical_page=1,kind='body',text='The plots were no tillage and residues were retained.')])
        data={group:[{idkey:e[idkey],**{k:None for k in fields},'provenance':[dict(source_id='p1',quote='The plots were no tillage',location='Methods')]} for e in inv[registry]] for group,(idkey,registry,fields) in GROUPS.items()}
        data['experiments']=[]
        return inv,bundle,data
    def test_unknown_ids_rejected_missing_null_quotes_preserved(self):
        from metadata_bd import validate_metadata, integrate_metadata
        inv,b,data=self.fixture();data['arms'][0]['arm_id']='unknown';data['arms'][1]['provenance'][0]['quote']='Invented quote'
        valid,errors=validate_metadata(data,inv,b,'p')
        self.assertEqual([r['arm_id'] for r in valid['arms']],['b']);self.assertIn('R02',valid['arms'][0]['flag_codes'])
        self.assertTrue({'invalid_entity_id','metadata_entity_missing'}<={e['exception_type'] for e in errors})
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'metadata_raw.json').write_text(json.dumps(dict(status='partial',data=valid,errors=errors)),encoding='utf8')
            integrate_metadata(inv,b,'p',d)
        self.assertIsNone(inv['treatment_arms'][0]['metadata']['tillage_category']);self.assertEqual(inv['treatment_arms'][0]['metadata_status'],'metadata_entity_missing')
    def test_known_inventory_disagreements_r14_r09_and_soc_r05(self):
        from metadata_bd import validate_metadata,integrate_metadata,annotate_soc
        inv,b,data=self.fixture();data['arms'][0].update(tillage_category='RT',residue_management='retained_surface',cover_crop_present='yes')
        data['arms'][1].update(tillage_category='unclear');data['soc_metrics'][0].update(soc_metric_type='stock',carbon_form='organic_c')
        valid,errors=validate_metadata(data,inv,b,'p')
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/'metadata_raw.json').write_text(json.dumps(dict(status='complete',data=valid,errors=errors)),encoding='utf8');integrate_metadata(inv,b,'p',d)
        self.assertEqual(len(inv['treatment_arms'][0]['metadata_crosscheck']),3);self.assertIn('R14',inv['treatment_arms'][0]['flag_codes']);self.assertIn('R09',inv['treatment_arms'][1]['flag_codes'])
        row=annotate_soc(dict(outcome_domain='SOC',metric_id='m'),inv);self.assertEqual(row['soc_metric_type'],'stock');self.assertNotIn('R05',row.get('flag_codes',[]))
        self.assertIn('R05',annotate_soc(dict(outcome_domain='SOC',metric_id='absent'),inv)['flag_codes'])
    def test_no_metadata_fallback_and_unqueued_missing(self):
        from metadata_bd import integrate_metadata
        from derived_fields import contrast_route
        inv,b,_=self.fixture()
        with tempfile.TemporaryDirectory() as d:integrate_metadata(inv,b,'p',d)
        route,trace=contrast_route(*inv['treatment_arms'],inv['comparisons'][0]);self.assertEqual(route,'unclear');self.assertTrue(trace['metadata_missing'])
        self.assertFalse(review_queue([dict(flag_codes=['R17'],flag_reasons={'R17':['metadata_missing']})]))
        self.assertTrue(review_queue([dict(flag_codes=['R17'],flag_reasons={'R17':['metadata_missing','aggregation unclear']})]))
    def test_truncation_retry_split_and_cache_no_resend(self):
        from metadata_bd import run_call
        inv,b,data=self.fixture();calls=[]
        def caller(client,pid,phase,system,payload,**kw):
            calls.append((phase,copy.deepcopy(payload),kw['request_options']))
            return dict(status='complete',content=json.dumps(data) if len(calls)==3 else '{',audit={'finish_reason':'length' if len(calls)==1 else 'stop'})
        with tempfile.TemporaryDirectory() as d:
            result=run_call(None,'p','metadata',inv,b,d,caller);again=run_call(None,'p','metadata',inv,b,d,caller)
        self.assertEqual(len(calls),3);self.assertEqual(calls[1][2]['thinking'],{'type':'disabled'});self.assertIn('prior_validation_error',calls[1][1]);self.assertEqual(calls[2][1]['split_experiment_id'],'e');self.assertEqual(result,again)
        self.assertEqual(len({a['signature'] for a in result['attempts']}),3)
    def test_transport_failure_does_not_retry(self):
        from metadata_bd import run_call
        inv,b,data=self.fixture();calls=[]
        def caller(*a,**k):calls.append(1);return dict(status='error',audit={},content=None)
        with tempfile.TemporaryDirectory() as d:result=run_call(None,'p','metadata',inv,b,d,caller)
        self.assertEqual(len(calls),1);self.assertEqual(result['status'],'failed');self.assertIn('transport_failure',{e['exception_type'] for e in result['errors']})
    def test_malformed_entity_keeps_valid_siblings(self):
        from metadata_bd import validate_metadata
        inv,b,data=self.fixture();data['arms'][0]['tillage_category']='made_up'
        valid,errors=validate_metadata(data,inv,b,'p');self.assertEqual([r['arm_id'] for r in valid['arms']],['b']);self.assertIn('invalid_entity_record',{e['exception_type'] for e in errors})
    def test_every_component_and_annual_n_unknown(self):
        from derived_fields import components_changed,annual_n
        a=dict(metadata=dict(tillage_category='CT',residue_management='removed',rotation_temporal='no',cover_crop_present='no',intercrop_present='no',weed_control_method='none',crop_establishment_method='direct',n_by_crop=[dict(crop='one',kg_n_ha=50)],cycle_length_years=1,mineral_pk_applied='no',organic_amendment_type='none',organic_amendment_mg_ha=0),management={'irrigation_regime':'rainfed'})
        changes={'tillage_category':'NT','residue_management':'retained_surface','rotation_temporal':'yes','weed_control_method':'herbicide','crop_establishment_method':'transplant','mineral_pk_applied':'yes'}
        tokens={'tillage_category':'tillage','residue_management':'residue','rotation_temporal':'diversification','weed_control_method':'weed_control','crop_establishment_method':'establishment','mineral_pk_applied':'fertilizer'}
        for k,v in changes.items():
            b=copy.deepcopy(a);b['metadata'][k]=v
            self.assertEqual(components_changed(a,b,{})[0],[tokens[k]])
        b=copy.deepcopy(a);b['management']['irrigation_regime']='irrigated';self.assertIn('irrigation',components_changed(a,b,{})[0])
        extra=['cultivar','sowing_date','density','crop','other'];self.assertEqual(components_changed(a,a,{'metadata':{'other_differences':extra}})[0],sorted(extra))
        self.assertEqual(annual_n(dict(n_by_crop=[dict(kg_n_ha=120),dict(kg_n_ha=150)],cycle_length_years=2)),135)
        for m in ({},{'n_by_crop':[{'kg_n_ha':None}],'cycle_length_years':1},{'n_by_crop':[{'kg_n_ha':50}],'cycle_length_years':None}):self.assertIsNone(annual_n(m))
        b=copy.deepcopy(a);b['metadata']['weed_control_method']=None;changed,unknown=components_changed(a,b,{});self.assertNotIn('weed_control',changed);self.assertIn('weed_control',unknown)
    def test_bd_validation_limits_survive_and_never_pair(self):
        from metadata_bd import validate_bd,BD_FIELDS
        from gate import build_pairs,deduplicate,mean_issues
        import test_registry_refactor
        inv,rows=test_registry_refactor.RegistryRefactor().fixture();inv['treatment_arms'][0]['arm_label_reported']='A';inv['treatment_arms'][1]['arm_label_reported']='B'
        b=dict(pdf_sha256='hash',sources=[dict(source_id='s',physical_page=1,kind='body',text='Bulk density was 2.7 Mg m-3')])
        original={k:None for k in BD_FIELDS};original.update(arm_id='a',experiment_id='e',source_region_id='missing',mean_value=2.7,unit_reported='Mg m-3',provenance=[dict(source_id='s',quote='Bulk density was 2.7 Mg m-3',location='Table')])
        valid,errors=validate_bd({'observations':[original],'bd_in_figure_not_read':True},inv,b,'p',{})
        bd=valid['observations'][0];self.assertIn('H12',bd['flag_codes']);mean_issues(bd);self.assertTrue({'H04','R04'}<=set(bd['flag_codes']))
        kept,_=deduplicate(rows+[bd]);pairs=build_pairs('p',inv,kept);self.assertEqual(len(pairs),1);self.assertFalse(bd['target_outcome_eligible']);self.assertTrue(any(r.get('supporting_variable')=='bulk_density' for r in kept))
        bd['unit_reported']='kg/m3';bd['mean_value']=1500;mean_issues(bd);self.assertEqual(bd['mean_standard'],1.5);self.assertNotIn('H04',bd['flag_codes'])
    def test_supporting_row_survives_assembly_and_sqlite_without_normalization(self):
        import assemble,test_registry_refactor
        inv,target=test_registry_refactor.RegistryRefactor().fixture()
        inv.update(admission_confirmed=True,admission_reason='',assets=[],site_registry=[],stratum_registry=[],metric_registry=[],measurement_basis_rules=[])
        inv['paper']['title']='Fixture';bd={**copy.deepcopy(target[0]),'arm_observation_id':'bd','outcome_domain':'supporting','outcome_metric':'bulk_density','supporting_variable':'bulk_density','target_outcome_eligible':False,'mean_value':1.3,'unit_reported':'Mg m-3'}
        paper=dict(paper_id='p',production_id='FIXTURE',title='Fixture',sample_design='field_experiment')
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);folder=root/'papers/p';(folder/'text_parts').mkdir(parents=True)
            for name,value in [('source_bundle',dict(pdf_sha256='hash',assets=[],sources=[])),('text_done',dict(status='complete',seconds=0,errors=[])),('inventory',inv),('bd_raw',{'data':{'observations':[bd]}})]:
                (folder/(name+'.json')).write_text(json.dumps(value),encoding='utf8')
            (folder/'text_parts/table.json').write_text(json.dumps({'observations':target}),encoding='utf8')
            def normalizer(row,inventory):
                self.assertNotEqual(row.get('supporting_variable'),'bulk_density');return row
            with patch.object(assemble,'OUT',root),patch.object(assemble,'PRODUCTION',root/'store'),patch.object(assemble,'Budget') as budget,patch.object(assemble,'bind_provenance'),patch.object(assemble,'integrate_metadata'),patch.object(assemble,'completeness_warnings',return_value=[]),patch.object(assemble,'safe_normalize',side_effect=normalizer):
                budget.return_value.records.return_value=[];assemble.assemble_one(paper)
            core=json.loads((folder/'core_tables.json').read_text('utf8'));pairs=json.loads((folder/'pairs.json').read_text('utf8'))
            supporting=next(r for r in core['observations'] if r.get('supporting_variable')=='bulk_density')
            self.assertEqual(supporting['mean_value'],1.3);self.assertFalse(supporting['target_outcome_eligible']);self.assertTrue((root/'store/five_core_tables.sqlite').exists())
            self.assertTrue(all('bd' not in (p['treatment_observation_id'],p['control_observation_id']) for p in pairs))

class PilotBudget(unittest.TestCase):
    def setUp(self):
        from pilot_v511 import policy_for
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.policy=policy_for({'papers':[{'paper':{'paper_id':str(i)}} for i in range(20)]})
        self.policy['prefer_offpeak']=False
    def tearDown(self):self.temp.cleanup()
    def ledger(self):
        from production_budget import Budget
        return Budget(self.root,policy=self.policy)
    def at(self,h,m=0,s=0,day=30):return datetime(2026,11,day,h,m,s,tzinfo=timezone(timedelta(hours=8)))
    def item(self,key,cost,paper=None):return dict(key=key,paper=paper or key,phase='metadata',provider='deepseek',reserved=cost)
    def prefill(self,budget,total):
        for i in range(5):
            key=str(i);budget.reserve_many([self.item(key,total/5)],self.at(10));budget.settle(key,total/5,{})
    def test_exact_request_start_tariff_boundaries_no_extra_gate(self):
        from production_budget import BudgetStop
        from common import peak
        for at,allowed in [(self.at(8,59,59),False),(self.at(9),True),(self.at(11,59,59),True),(self.at(12),False),(self.at(13,59,59),False),(self.at(14),True),(self.at(17,59,59),True),(self.at(18),False),(self.at(10,day=29),False)]:
            with tempfile.TemporaryDirectory() as d:
                from production_budget import Budget
                b=Budget(d,policy=self.policy);self.prefill(b,4.8)
                if allowed:b.reserve_many([self.item('6',.3)],at)
                else:
                    with self.assertRaises(BudgetStop):b.reserve_many([self.item('6',.3)],at)
                self.assertEqual(peak(at),allowed)
    def test_delayed_dispatch_rechecks_and_retains_reservation(self):
        from production_budget import BudgetStop
        b=self.ledger();self.prefill(b,4.8);b.reserve_many([self.item('6',.3)],self.at(11,59,59))
        with self.assertRaises(BudgetStop):b.authorize_dispatch('6',self.at(12))
        self.assertAlmostEqual(b.totals()['deepseek_cny_maximum'],5.1);self.assertEqual(b.records()[-1]['state'],'reserved')
    def test_atomic_concurrency_unknown_cost_and_reopen(self):
        from production_budget import BudgetStop,Budget
        b=self.ledger()
        def reserve(i):
            try:b.reserve_many([self.item(str(i),.8)],self.at(8));return True
            except BudgetStop:return False
        with ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(reserve,range(10)))
        self.assertEqual(sum(results),6);self.assertAlmostEqual(b.totals()['deepseek_cny_maximum'],4.8)
        key=b.records()[0]['key'];b.settle(key,None,{'request_may_have_completed':True})
        reopened=Budget(self.root,policy=self.policy);self.assertAlmostEqual(reopened.totals()['deepseek_cny_maximum'],4.8)
        with self.assertRaises(BudgetStop):reopened.reserve_many([self.item(key,.1)],self.at(8))
        with self.assertRaises(BudgetStop):reopened.reserve_many([self.item('11',.3)],self.at(8))
    def test_perpaper_caps_and_openai_zero_even_zero_reservation(self):
        from production_budget import BudgetStop
        b=self.ledger()
        with self.assertRaises(BudgetStop):b.reserve_many([self.item('0',1.21)],self.at(8))
        b.reserve_many([self.item('0',2.4)],self.at(10))
        self.policy['deepseek_per_paper_peak_cost_carryover_cap_cny']=2.4
        with self.assertRaises(BudgetStop):b.reserve_many([self.item('x',.01,'0')],self.at(18))
        with self.assertRaises(BudgetStop):b.reserve_many([{**self.item('1',0),'provider':'openai'}],self.at(10))
    def test_ds_call_cache_receipts_finish_and_no_shrinking(self):
        from common import ds_call
        from production_budget import BudgetStop
        (self.root/'run_policy.json').write_text(json.dumps(self.policy),encoding='utf8');b=self.ledger();calls=[]
        class Client:
            def complete(self,system,payload,request_options,receipt_callback):
                calls.append(request_options);receipt_callback({'original':'receipt'})
                return '{}',{'finish_reason':'stop'}
        with patch('common.OUT',self.root),patch('common.Budget',return_value=b):
            one=ds_call(Client(),'0','metadata','system',{},max_tokens=32768)
            two=ds_call(Client(),'0','metadata','system',{},max_tokens=32768)
        self.assertEqual(len(calls),1);self.assertEqual(one,two);self.assertEqual(one['finish_reason'],'stop');self.assertEqual(b.records()[0]['state'],'unknown')
        self.assertTrue(list((self.root/'requests').rglob('provider_receipt.json')))
        b.reserve_many([self.item('occupied',1.1,'1')],self.at(8))
        with patch('common.OUT',self.root),patch('common.Budget',return_value=b):
            with self.assertRaises(BudgetStop):ds_call(Client(),'1','metadata','system',{},max_tokens=32768)
        self.assertEqual(len(calls),1);self.assertEqual(calls[0]['max_tokens'],32768)
    def test_blank_checker_generation_and_all_table_assets(self):
        from pilot_v511 import write_blank_sheets
        inv,b,data=Metadata().fixture();b['assets']=[dict(kind='table',region_id='excluded_table',physical_page=3),dict(kind='figure',region_id='figure',physical_page=4)]
        paths=write_blank_sheets(self.root/'check',{'production_id':'fixture'},inv,b,{'data':data},{})
        allrows=[]
        for path in paths:
            with Path(path).open(encoding='utf-8-sig') as stream:allrows.extend(csv.DictReader(stream))
        self.assertTrue(allrows);self.assertTrue(all(all(row[k]=='' for k in ('status','correct_value','note')) for row in allrows))
        self.assertTrue(any(row.get('source_region_id')=='excluded_table' and row['bd_present_but_not_extracted']=='' for row in allrows))

if __name__=='__main__':unittest.main()
