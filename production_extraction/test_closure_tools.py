"""Synthetic T2 contracts. No provider requests, credentials, or real draws."""
import copy
import json
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import benchmark_tools as bench
import part_c_score as scorer
from part_c_common import read_json, sha256, write_csv, write_json
from part_c_workbook import build_workbook
from production_budget import Budget, BudgetStop


class Runner(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pdf = self.root/'fixture.pdf'
        self.pdf.write_bytes(b'synthetic PDF identity only')
        self.events = []
        self.papers = [dict(paper_id=p,production_id=p,title=p,sample_design='synthetic',pdf_sha256=sha256(self.pdf)) for p in ('p','q')]
        self.policy = dict(wave_id='fixture',allowed_paper_ids=['p','q'],expected_paper_count=2,
            remaining_waves_authorized=False,full_vision_transport='Standard',vision_transport='Standard',
            combined_cap_cny=10,wave_openai_cap_usd=10,usd_cny_budget_rate=8,
            deepseek_per_paper_max_calls=5,deepseek_per_paper_cap_cny=1,prefer_offpeak=False)
        write_json(self.root/'run_policy.json',self.policy)
        write_json(self.root/'wave_manifest.json',{'papers':self.papers})
        write_json(self.root/'offline_gate_passed.json',{'passed':True})
        for paper in self.papers:
            folder = self.root/'papers'/paper['paper_id']
            write_json(folder/'source_bundle.json',{'pdf_path':str(self.pdf)})
            write_json(folder/'vision_done.json',{'status':'complete','seconds':0,'synthetic_original':True})

    def run_fixture(self, refusal=None, swallowed=False, text_error=None, supplemental_error=None, client_error=None,
                    cached_receipt=None):
        import run
        from run_failures import collect_run_failures, COLUMNS
        outer = self
        class Client:
            def complete(self, event):
                outer.events.append(event)
                if client_error is not None and event=='p:text':
                    raise client_error  # raise-class: programming
                return {}
            def close(self):
                outer.events.append('client_closed')
        def text_stage(client,p):
            pid = p['paper_id']
            folder = self.root/'papers'/pid
            write_json(folder/'inventory.json',{'metric_registry':[{'outcome_domain':'SOC'}]})
            result = dict(status='complete',seconds=0)
            if cached_receipt is not None and pid=='p':
                import common, text_pipeline
                schema = {'type':'object','properties':{},'additionalProperties':False}
                prompt, payload, phase = 'Synthetic request', {}, 'cached_transport'
                system = prompt+'\nOutput a JSON DATA INSTANCE, never a schema. All shown keys required. Unknown strings="", unknown numbers/booleans=null, empty arrays=[]. Angle brackets describe fields; do not echo them.\n'+common.packed(text_pipeline.shape(schema))
                signature = common.hashtext(system+common.packed(payload)+common.packed({'max_tokens':32768}))
                cached = self.root/'requests'/pid/(phase+'_'+signature[:12])/'response.json'
                write_json(cached,cached_receipt)
                self.events.append('p:cached_text')
                try:
                    text_pipeline.call(client,pid,phase,prompt,payload,schema)
                except Exception as exc:  # except-class: technical
                    result = dict(status='error',seconds=0,error=type(exc).__name__+': '+str(exc))
            else:
                client.complete(pid+':text')
            if text_error is not None and pid=='p':
                if isinstance(text_error,Exception):
                    raise text_error  # raise-class: programming
                result = text_error
            if swallowed and pid=='p':
                result = dict(status='partial',seconds=0,errors=[{'source':'table','error':refusal}])
            write_json(folder/'text_done.json',result)
            return result
        def supplemental(client,pid,kind,inv,bundle,folder):
            if supplemental_error is not None and pid=='p':
                if callable(supplemental_error):
                    supplemental_error()
                raise supplemental_error  # raise-class: programming
            if pid=='p' and kind=='metadata' and refusal:
                if refusal=='Per-paper request cap':
                    policy = dict(self.policy,deepseek_per_paper_max_calls=0)
                elif refusal=='Per-paper cost cap':
                    policy = dict(self.policy,deepseek_per_paper_cap_cny=.1)
                elif refusal=='OpenAI repair hard cap':
                    policy = dict(self.policy,wave_openai_cap_usd=.1)
                else:
                    policy = dict(self.policy,combined_cap_cny=.1)
                provider = 'openai' if refusal=='OpenAI repair hard cap' else 'deepseek'
                Budget(self.root,policy=policy).check_totals([],[
                    dict(key='test',paper=pid,provider=provider,reserved=.2)],datetime(2026,11,29,0,tzinfo=timezone.utc))
            client.complete(pid+':'+kind)
            return dict(status='complete')
        def assemble(p,final=True):
            self.events.append(p['paper_id']+':assembly')
            return dict(paper_id=p['paper_id'],status='complete')
        def aggregate():
            failures = collect_run_failures(self.root,self.papers)
            write_csv(self.root/'delivery/run_failures.csv',failures,COLUMNS)
            stats=[]
            for p in self.papers:
                stat=dict(paper_id=p['paper_id'],status='partial' if any(r['paper_id']==p['paper_id'] for r in failures) else 'complete')
                write_json(self.root/'papers'/p['paper_id']/'production_done.json',stat)
                stats.append(stat)
            return stats,dict(papers=2)
        with ExitStack() as stack:
            for target,value in [('run.OUT',self.root),('common.OUT',self.root),('run.Budget',lambda:Budget(self.root)),
                ('run.ds_client',lambda:Client()),('run.text_pipeline.one',text_stage),
                ('run.metadata_bd.run_call',supplemental),('run.assemble_one',assemble),('run.aggregate',aggregate)]:
                stack.enter_context(patch(target,value))
            stats,summary=run.run()
        return stats,summary,read_json(self.root/'progress.json'),read_json(self.root/'run_status.json')

    def test_fresh_path_orders_text_metadata_bd_assembly(self):
        vision = {p:sha256(self.root/'papers'/p/'vision_done.json') for p in ('p','q')}
        self.run_fixture()
        self.assertEqual(self.events,['p:text','p:metadata','p:bd','p:assembly','q:text','q:metadata','q:bd','q:assembly','client_closed'])
        for p,h in vision.items():
            self.assertEqual(sha256(self.root/'papers'/p/'vision_done.json'),h)

    def test_perpaper_cost_and_call_cap_contained(self):
        # Separate fixture roots allow each refusal to be tested once.
        stats,_,progress,status=self.run_fixture('Per-paper cost cap')
        self.assertEqual(stats[0]['status'],'partial')
        self.assertIn('q:metadata',self.events)
        self.assertEqual(status['phase'],'finished')
        failures = scorer.read_csv(self.root/'delivery/run_failures.csv')
        self.assertEqual(failures[0]['exception_type'],'BudgetStop')
        self.assertEqual(progress['papers']['p'],'partial')
        self.assertEqual(read_json(self.root/'papers/p/runner_error.json')['message'],'Per-paper cost cap')

    def test_perpaper_call_cap_contained(self):
        self.run_fixture('Per-paper request cap')
        self.assertIn('q:bd',self.events)

    def test_combined_cap_stops_before_next_paper(self):
        _,_,progress,status=self.run_fixture('Combined request-start CNY hard cap')
        # A hard stop does not schedule another stage against potentially bad state.
        self.assertEqual(self.events,['p:text','client_closed'])
        self.assertEqual(progress['papers']['q'],'not_started_wave_stop')
        self.assertEqual(status['phase'],'stopped')
        self.assertEqual((self.root/'STOP_NEW_REQUESTS').read_text(),'Combined request-start CNY hard cap')

    def test_openai_cap_stops_before_next_paper(self):
        self.run_fixture('OpenAI repair hard cap')
        self.assertNotIn('q:text',self.events)

    def test_swallowed_stage_budget_stop_is_detected(self):
        self.run_fixture('Combined request-start CNY hard cap',swallowed=True)
        self.assertNotIn('p:metadata',self.events)
        self.assertNotIn('q:text',self.events)

    def test_lazy_client_does_not_access_credentials_for_cache(self):
        import run
        with patch('run.ds_client',side_effect=AssertionError('must not open client')):
            client=run.LazyDeepSeek()
            client.close()

    def test_B1_hard_stops_survive_serialization_and_corrupt_caches(self):
        import run
        from flag_rules import config_error
        from transport_deepseek import ProviderError
        cases = [dict(text_error={'status':'error','error':'RuntimeError: unavailable credential configuration'}),
                 dict(supplemental_error=json.JSONDecodeError('corrupt cache','{',1)),
                 dict(supplemental_error=__import__('sqlite3').DatabaseError('database disk image is malformed')),
                 dict(supplemental_error=lambda:config_error('Invalid registry')),
                 dict(client_error=ProviderError('Authentication refused',{'http_status':401})),
                 dict(client_error=ValueError('Unknown per-call option')),
                 dict(refusal='Unknown prior request retained; no duplicate paid dispatch',swallowed=True)]
        for args in cases:
            with self.subTest(args=args):
                case = Runner()
                case.setUp()
                try:
                    case.run_fixture(**args)
                    self.assertNotIn('q:text',case.events)
                    self.assertNotIn('p:bd',case.events)
                    self.assertEqual(read_json(case.root/'run_status.json')['phase'],'stopped')
                    self.assertNotIn('Authorized wave completed',(case.root/'STOP_NEW_REQUESTS').read_text('utf8'))
                finally:
                    case.doCleanups()
        for message in run.BUDGET_STOPS:
            self.assertIsInstance(run.stage_budget_stop({'errors':[{'error':message}]}),BudgetStop)
        self.assertEqual(str(run.stage_budget_stop({'errors':[{'error':'Per-paper cost cap'},
            {'error':'Unknown prior request retained; no duplicate paid dispatch'}]})),
            'Unknown prior request retained; no duplicate paid dispatch')
        self.assertIsInstance(run.stage_budget_stop({'error_type':'BudgetStop','message':'future refusal'}),BudgetStop)
        self.assertIsInstance(run.stage_budget_stop({'error':'BudgetStop: future refusal'}),BudgetStop)
        import ast
        for name in ('production_budget.py','common.py','vision_standard.py','run.py'):
            tree=ast.parse((Path(__file__).parent/name).read_text('utf-8-sig'))
            for node in ast.walk(tree):
                if isinstance(node,ast.Raise) and isinstance(node.exc,ast.Call) and isinstance(node.exc.func,ast.Name) and node.exc.func.id=='BudgetStop' and node.exc.args and isinstance(node.exc.args[0],ast.Constant):
                    self.assertIn(node.exc.args[0].value,run.BUDGET_STOPS)

    def test_B1_stage_io_guard_stops_cache_and_ledger_corruption_before_serialization(self):
        import run,common,text_pipeline
        broken=self.root/'broken_cache.json'
        broken.write_text('{',encoding='utf8')
        original=text_pipeline.read
        with patch('run.OUT',self.root),run.runner_boundaries():
            with self.assertRaises(run.RunnerHardStop):
                text_pipeline.read(broken)
        self.assertIs(text_pipeline.read,original)
        self.assertIn('JSONDecodeError',(self.root/'STOP_NEW_REQUESTS').read_text('utf8'))
        (self.root/'STOP_NEW_REQUESTS').unlink()
        ledger=self.root/'ledgers/combined_budget.sqlite'
        ledger.parent.mkdir()
        ledger.write_bytes(b'corrupt SQLite ledger')
        with patch('run.OUT',self.root),run.runner_boundaries():
            with self.assertRaises(run.RunnerHardStop):
                common.Budget(self.root)
        self.assertIn('DatabaseError',(self.root/'STOP_NEW_REQUESTS').read_text('utf8'))

    def test_B1_declared_paper_failures_continue(self):
        from text_pipeline import InvalidOutput, TransportFailure
        for error in (InvalidOutput('bounded retry exhausted'),TransportFailure('transport failed'),RuntimeError('paper-local crash')):
            case = Runner()
            case.setUp()
            try:
                case.run_fixture(text_error=error)
                self.assertIn('q:text',case.events)
            finally:
                case.doCleanups()

    def test_B1_cached_401_stops_before_legacy_transport_failure(self):
        receipt = {'status':'error','error_type':'ProviderError','audit':{'http_status':401}}
        _,_,progress,status = self.run_fixture(cached_receipt=receipt)
        self.assertEqual(self.events,['p:cached_text'])
        self.assertEqual(progress['papers']['q'],'not_started_wave_stop')
        self.assertEqual(status['phase'],'stopped')
        self.assertIn('401',(self.root/'STOP_NEW_REQUESTS').read_text('utf8'))
        error = read_json(self.root/'papers/p/text_done.json')['error']
        self.assertTrue(error.startswith('RunnerHardStop:'))
        self.assertNotIn('TransportFailure',error)
        cached = next((self.root/'requests/p').glob('*/response.json'))
        self.assertEqual(read_json(cached),receipt)
        self.assertEqual(Budget(self.root).totals()['calls'],0)

    def test_B1_returned_and_cached_hard_stop_receipt_categories(self):
        import common, run, text_pipeline
        receipts = [dict(status='error',error_type='ProviderError',audit={'http_status':code})
                    for code in (401,403,402)]
        receipts += [dict(status='error',error_type=kind) for kind in
                     ('CredentialError','AuthenticationError','ConfigurationError','ConfigError')]
        for receipt in receipts:
            with self.subTest(receipt=receipt):
                case = Runner()
                case.setUp()
                try:
                    case.run_fixture(cached_receipt=receipt)
                    self.assertEqual(case.events,['p:cached_text'])
                    self.assertEqual(read_json(case.root/'run_status.json')['phase'],'stopped')
                    (case.root/'STOP_NEW_REQUESTS').unlink()
                    original = text_pipeline.ds_call
                    with patch('run.OUT',case.root),patch('common.ds_call',return_value=receipt),run.runner_boundaries():
                        with self.assertRaises(run.RunnerHardStop):
                            common.ds_call(None,'p','synthetic','',{})
                        self.assertTrue((case.root/'STOP_NEW_REQUESTS').exists())
                    self.assertIs(text_pipeline.ds_call,original)
                finally:
                    case.doCleanups()

    def test_B1_cached_transient_receipts_remain_per_paper_failures(self):
        receipts = [dict(status='error',error_type='ProviderError',audit={'http_status':code})
                    for code in (429,500,502,503)]
        receipts += [dict(status='error',error_type=kind) for kind in ('TimeoutError','ConnectionError')]
        for receipt in receipts:
            with self.subTest(receipt=receipt):
                case = Runner()
                case.setUp()
                try:
                    case.run_fixture(cached_receipt=receipt)
                    self.assertIn('q:text',case.events)
                    self.assertEqual(read_json(case.root/'run_status.json')['phase'],'finished')
                    self.assertTrue(read_json(case.root/'papers/p/text_done.json')['error'].startswith('TransportFailure:'))
                finally:
                    case.doCleanups()

    def test_B7_vision_only_completed_no_supplemental_cache(self):
        self.policy['resume_vision_only']=True
        write_json(self.root/'run_policy.json',self.policy)
        before={p:sha256(self.root/'papers'/p/'vision_done.json') for p in ('p','q')}
        for pid in ('p','q'):
            write_json(self.root/'papers'/pid/'production_done.json',{'status':'complete'})
            write_json(self.root/'papers'/pid/'text_done.json',{'status':'complete'})
            write_json(self.root/'papers'/pid/'inventory.json',{'metric_registry':[{'outcome_domain':'SOC'}]})
        self.run_fixture()
        self.assertFalse(self.events)
        for pid,digest in before.items():
            self.assertEqual(sha256(self.root/'papers'/pid/'vision_done.json'),digest)
            self.assertFalse((self.root/'papers'/pid/'metadata_raw.json').exists())

    def test_B7_vision_only_missing_prerequisites_stops_without_calls(self):
        self.policy['resume_vision_only']=True
        write_json(self.root/'run_policy.json',self.policy)
        (self.root/'papers/p/vision_done.json').unlink()
        write_json(self.root/'papers/p/text_done.json',{'status':'complete'})
        write_json(self.root/'papers/p/inventory.json',{'metric_registry':[{'outcome_domain':'SOC'}]})
        self.run_fixture()
        self.assertFalse(self.events)
        self.assertIn('Vision-only prerequisite failure',(self.root/'STOP_NEW_REQUESTS').read_text('utf8'))


class PartCScore(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.item=dict(item_id='i',paper_id='p',source_id='p',category='tier1',entity='arms',
            entity_id='a',field='tillage_category',extracted_value='NT',value_kind='token',
            allowed_values=['NT','CT','unclear'],members=[{'entity_id':'a'},{'entity_id':'b'}],
            row_ids=['metadata_p.csv:1','metadata_p.csv:2'])
        self.items=[self.item]
        self.cross=[dict(row_id=f'metadata_p.csv:{i+1}',sheet='metadata_p.csv',data_row=i+1,paper_id='p',
                        entity='arms',entity_id=a,field='tillage_category',category='tier1',item_id='i')
                    for i,a in enumerate(('a','b'))]
        self.originals={'metadata_p.csv':[dict(value='NT'),dict(value='NT')]}
        self.answer=dict(item_id='i',status='ok',physical_page=1,location='Table 1',quote='Zero tillage.',member_overrides=[])
        self.routing={'items':[dict(item_id='i',label='model_3of3_unverified',answers={
            c:dict(valid=True,answer=copy.deepcopy(self.answer)) for c in scorer.CHECKERS})]}
        self.sample={'item_ids':[]}

    def result(self,human=None,sample=None):
        return scorer.score(self.cross,self.items,self.routing,sample or self.sample,human or {},{'p':10},self.originals)

    def test_consensus_is_never_human_accuracy_or_correction(self):
        rows,corrections,scores=self.result()
        self.assertTrue(all(r['label']=='model_3of3_unverified' for r in rows))
        self.assertEqual(scores['human_verified']['tier1_conditional']['row_weighted']['denominator'],0)
        self.assertEqual(scores['composite']['tier1_conditional']['row_weighted']['denominator'],2)
        self.assertEqual(corrections,[])

    def test_N1_pending_parent_confirmed_member_keeps_by_label_group_unassessed(self):
        answer = dict(self.answer,status='pending',member_overrides=[
            dict(entity_id='b',status='ok',physical_page=1,location='Table 1',quote='Zero tillage.')])
        for label in scorer.ACCEPTED_LABELS:
            with self.subTest(label=label):
                self.routing['items'][0]['label'] = label
                rows,corrections,scores = self.result({'i':answer},{'item_ids':['i']})
                self.assertEqual([(r['entity_id'],r['label'],r['correct']) for r in rows],
                    [('a','not_assessed',None),('b','human_adjudicated',True)])
                self.assertEqual(corrections,[])
                for provenance in ('human_verified','composite'):
                    table = scores[provenance]
                    breakdowns = [table['all'],table['tier1_conditional'],table['tier1_by_field']['tillage_category'],
                        table['tier1_by_paper']['p'],table['tier1_by_paper_and_field']['p']['tillage_category']]
                    for breakdown in breakdowns:
                        self.assertEqual(breakdown['group_weighted'],dict(numerator=0,denominator=0,rate=None,
                            scope_total=1,not_assessed=1,not_assessed_share=1.0))
                        self.assertEqual(breakdown['row_weighted']['denominator'],1)
                        if provenance=='composite':
                            human = breakdown['by_label']['human_adjudicated']
                            self.assertEqual(human['group_weighted'],breakdown['group_weighted'])
                            self.assertEqual(human['row_weighted'],dict(numerator=1,denominator=1,rate=1.0,
                                scope_total=1,not_assessed=0,not_assessed_share=0.0))
                _,_,model_scores = self.result()
                self.assertEqual(model_scores['human_verified']['all']['row_weighted']['denominator'],0)
                self.assertEqual(model_scores['human_verified']['all']['group_weighted']['denominator'],0)
                self.assertEqual(model_scores['composite']['all']['by_label'][label]['group_weighted']['denominator'],1)

    def test_human_overrides_expand_without_overwriting_siblings(self):
        answer=copy.deepcopy(self.answer)
        answer['member_overrides']=[dict(entity_id='b',status='wrong',correct_value='CT',physical_page=1,location='Table 1',quote='Ploughing.')]
        rows,corrections,scores=self.result({'i':answer})
        self.assertEqual([r['correct'] for r in rows],[True,False])
        self.assertEqual(len(corrections),1)
        self.assertEqual(corrections[0]['record_id'],'b')
        self.assertEqual(scores['human_verified']['tier1_conditional']['group_weighted']['rate'],0)
        self.assertEqual(scores['checker_disagreement_against_human']['gpt']['rate'],1)

    def test_pending_spot_check_is_not_consensus(self):
        rows,_,scores=self.result(sample={'item_ids':['i']})
        self.assertEqual({r['label'] for r in rows},{'not_assessed'})
        self.assertEqual(scores['spot_check']['shared_error_rate'],'not_assessed')

    def test_wrong_spot_check_escalates_same_field(self):
        second=copy.deepcopy(self.item)
        second.update(item_id='j',members=[{'entity_id':'c'}],row_ids=['metadata_p.csv:3'])
        self.items.append(second)
        self.cross.append(dict(self.cross[0],row_id='metadata_p.csv:3',data_row=3,entity_id='c',item_id='j'))
        self.originals['metadata_p.csv'].append(dict(value='NT'))
        self.routing['items'].append(dict(self.routing['items'][0],item_id='j'))
        answer=dict(self.answer,status='wrong',correct_value='CT')
        rows,_,scores=self.result({'i':answer},{'item_ids':['i']})
        self.assertEqual(rows[2]['label'],'not_assessed')
        self.assertEqual(scores['spot_check']['escalation_pending'],['j'])

    def test_not_reported_and_unclear_rules(self):
        for status in ('not_in_paper','should_be_unclear'):
            _,_,scores=self.result({'i':dict(self.answer,status=status)})
            self.assertEqual(scores['human_verified']['tier1_conditional']['row_weighted']['rate'],0)
        self.item['extracted_value']=''
        _,_,scores=self.result({'i':dict(self.answer,status='not_in_paper')})
        self.assertEqual(scores['human_verified']['tier1_conditional']['row_weighted']['rate'],1)

    def test_bound_and_distance(self):
        self.assertAlmostEqual(scorer.error_bound(0,30),1-.05**(1/30))
        self.assertIsNone(scorer.error_bound(0,0))
        self.assertAlmostEqual(scorer.distance_km(dict(latitude=0,longitude=0),dict(latitude=0,longitude=1)),111.1950802,places=4)

    def test_entity_missing_does_not_turn_into_a_verified_field(self):
        for row in self.cross:
            row['category']='entity_missing'
        rows,corrections,scores=self.result({'i':self.answer})
        self.assertEqual(scores['row_labels'],{'entity_missing':2})
        self.assertFalse(corrections)

    def test_workbook_reader_only_uses_human_cells(self):
        route=copy.deepcopy(self.routing)
        route['items'][0].update(label='to_user',action='adjudicate',reasons=[])
        for value in route['items'][0]['answers'].values():
            value['errors']=[]
        packet=dict(paper_id='p',title='Synthetic',pdf_path='not-opened',items=self.items)
        output=self.root/'human.xlsx'
        build_workbook([packet],route,{'item_ids':[]},[],output)
        human,_,_=scorer.workbook_answers(output,self.items)
        self.assertEqual(human['i']['status'],'pending')
        with scorer.workbook_reader(output,read_only=False) as wb:
            for cell,value in {'G6':'wrong','H6':'CT','I6':1,'J6':'Table 1','K6':'Ploughed'}.items():
                wb['p'][cell]=value
            wb['p']['F3']=12
            wb.save(output)
        human,minutes,_=scorer.workbook_answers(output,self.items)
        self.assertEqual(human['i']['correct_value'],'CT')
        self.assertEqual(minutes['p'],12)

    def test_workbook_xml_controls_preserve_text_and_human_reader(self):
        controls = ''.join(map(chr, list(range(9)) + [11, 12] + list(range(14, 32))))
        escaped = (r'\u0000\u0001\u0002\u0003\u0004\u0005\u0006\u0007\u0008'
                   r'\u000B\u000C\u000E\u000F\u0010\u0011\u0012\u0013\u0014'
                   r'\u0015\u0016\u0017\u0018\u0019\u001A\u001B\u001C\u001D\u001E\u001F')
        legal = '=literal\tline\nreturn\r中文 − 1.20 ' + chr(127) + r' \u0002'
        quote = 'N fertilizer 222 kg N ha' + chr(2) + '1.'
        route = copy.deepcopy(self.routing)
        route['items'][0].update(label='to_user',action='adjudicate',reasons=[])
        for value in route['items'][0]['answers'].values():
            value['errors'] = []
            value['answer'].update(quote=quote,location=legal+controls)
        packet = dict(paper_id='p',title=legal+controls,pdf_path='not-opened',items=self.items)
        decisions = [dict(decision_id='d',paper_id='p',question=legal+controls,
                          options=['confirmed','pending'],evidence_item_id='i')]
        before = copy.deepcopy((packet,route,decisions))
        output = self.root/'controls.xlsx'
        stats = build_workbook([packet],route,{'item_ids':[]},decisions,output)
        self.assertEqual(stats,dict(paper_tabs=1,routed=1,blind=0,decisions=1))
        self.assertEqual((packet,route,decisions),before)
        with scorer.workbook_reader(output) as wb:
            self.assertEqual(wb['p']['B1'].value,legal+escaped)
            self.assertEqual(wb['p']['B1'].data_type,'s')
            self.assertEqual(wb['Decisions']['C3'].value,legal+escaped)
            headers = [cell.value for cell in wb['p'][5]]
            row = dict(zip(headers,next(wb['p'].iter_rows(min_row=6,values_only=True))))
            for checker,column in zip(scorer.CHECKERS,('H','I','J')):
                self.assertEqual(row[checker+'_quote'],r'N fertilizer 222 kg N ha\u00021.')
                self.assertEqual(row[checker+'_location'],legal+escaped)
                self.assertEqual(json.loads(wb['Decisions'][column+'3'].value)[0]['quote'],quote)
        human,minutes,read_decisions = scorer.workbook_answers(output,self.items)
        self.assertEqual(human['i']['status'],'pending')
        self.assertIsNone(human['i']['quote'])
        self.assertIsNone(minutes['p'])
        self.assertEqual(read_decisions[0]['decision'],'pending')
        with scorer.workbook_reader(output,read_only=False) as wb:
            for cell,value in {'G6':'wrong','H6':'CT','I6':1,'J6':'Table 1','K6':'Ploughed'}.items():
                wb['p'][cell] = value
            wb['p']['F3'] = 12
            wb.save(output)
        human,minutes,_ = scorer.workbook_answers(output,self.items)
        self.assertEqual(human['i']['correct_value'],'CT')
        self.assertEqual(human['i']['quote'],'Ploughed')
        self.assertEqual(minutes['p'],12)

    def test_missing_source_prevents_a_confirmed_correction(self):
        with self.assertRaises(ValueError):
            scorer.validate_human(dict(self.answer,status='wrong',correct_value='CT',physical_page=None),self.item)

    def test_rejected_part_c_workbook_releases_windows_handle(self):
        route=copy.deepcopy(self.routing)
        route['items'][0].update(label='to_user',action='adjudicate',reasons=[])
        for value in route['items'][0]['answers'].values():
            value['errors']=[]
        path=self.root/'rejected.xlsx'
        build_workbook([dict(paper_id='p',items=self.items)],route,{'item_ids':[]},[],path)
        with scorer.workbook_reader(path,read_only=False) as wb:
            wb['p']['G6']='wrong'
            wb.save(path)
        with self.assertRaises(ValueError) as caught:
            scorer.workbook_answers(path,self.items)
        self.assertIn('Wrong requires',str(caught.exception))
        self.tmp.cleanup()
        self.assertFalse(self.root.exists())

    def test_task9_is_separate_diagnostic_per_field_and_paper(self):
        _,_,scores=self.result()
        human=scores['human_verified']['directive_task9']
        composite=scores['composite']['directive_task9']
        self.assertFalse(human['automatic_gate'])
        self.assertEqual(human['tier1_by_field']['tillage_category']['row_weighted']['status'],'not_assessed')
        self.assertEqual(composite['tier1_by_field']['tillage_category']['row_weighted']['status'],'met')
        for report in (human,composite):
            self.assertEqual(report['no_unrecovered_truncation']['evidence']['finish_reason_stop'],14)
            self.assertEqual(report['no_accepted_unknown_id']['observed'],0)
        answer=copy.deepcopy(self.answer)
        answer['member_overrides']=[dict(entity_id='b',status='wrong',correct_value='CT',physical_page=1,location='Table 1',quote='Ploughing.')]
        _,_,scores=self.result({'i':answer})
        for name in ('human_verified','composite'):
            diagnostic=scores[name]['directive_task9']
            self.assertEqual(diagnostic['tier1_by_paper_and_field']['p']['tillage_category']['row_weighted']['status'],'missed')

    def append_item(self,item):
        self.items.append(item)
        row=dict(self.cross[0],row_id='metadata_p.csv:'+str(len(self.cross)+1),data_row=len(self.cross)+1,
            category=item['category'],entity=item['entity'],entity_id=item['members'][0]['entity_id'],field=item['field'],item_id=item['item_id'])
        self.cross.append(row)
        self.originals['metadata_p.csv'].append(dict(value=item['extracted_value']))
        self.routing['items'].append(dict(item_id=item['item_id'],label='model_3of3_unverified',answers={
            c:dict(valid=True,answer=dict(self.answer,item_id=item['item_id'])) for c in scorer.CHECKERS}))

    def test_task9_printed_coordinates_use_exactness_not_route_tolerance(self):
        coordinate=dict(item_id='coordinate',paper_id='p',source_id='p',category='coordinates',entity='sites',
            field='coordinates',value_kind='coordinates',allowed_values=['exact','approximate','site_centroid'],members=[{'entity_id':'site'}],
            extracted_value=dict(printed_string='10 N 20 E',latitude=10,longitude=20,coordinate_precision='exact',geocode_candidates=[]))
        self.append_item(coordinate)
        _,_,scores=self.result()
        self.assertIsNone(scores['human_verified']['directive_task9']['printed_coordinate_exact_conversion']['rate'])
        self.assertEqual(scores['composite']['directive_task9']['printed_coordinate_exact_conversion']['status'],'met')
        corrected=dict(coordinate['extracted_value'],latitude=10.0005)
        answer=dict(self.answer,item_id='coordinate',status='wrong',correct_value=corrected)
        _,_,scores=self.result({'coordinate':answer})
        for name in ('human_verified','composite'):
            self.assertEqual(scores[name]['directive_task9']['printed_coordinate_exact_conversion']['status'],'missed')

    def test_task9_bd_recall_uses_only_human_marked_tables(self):
        for iid,extracted in (('found',True),('missed',False),('model_only',True)):
            self.append_item(dict(item_id=iid,paper_id='p',source_id='p',category='soc_presence',entity='tables',
                field='bd_missing',value_kind='token',allowed_values=['yes','no'],members=[{'entity_id':iid}],
                table_region_id=iid,extracted_bd_rows=[{'source_id':'p','source_region_id':iid}] if extracted else [],extracted_value='no'))
        human={'found':dict(self.answer,item_id='found'),
               'missed':dict(self.answer,item_id='missed',status='wrong',correct_value='yes')}
        _,_,scores=self.result(human)
        for name in ('human_verified','composite'):
            recall=scores[name]['directive_task9']['bd_table_recall']
            self.assertEqual((recall['numerator'],recall['denominator']),(1,2))
            self.assertEqual(recall['status'],'missed')
            self.assertEqual(recall['not_assessed_tables'],1)

    def test_B2_bd_recall_is_source_and_table_specific_with_blank_placeholders(self):
        context=[dict(item_id='bd1',source_id='p',source_region_id='covered'),
                 dict(item_id='bd2',source_id='other',source_region_id='missed')]
        for name in ('covered','missed'):
            self.append_item(dict(item_id=name,paper_id='p',source_id='p',category='soc_presence',entity='tables',
                field='bd_present_but_not_extracted',value_kind='token',allowed_values=['yes','no','unclear'],
                members=[{'entity_id':name}],table_region_id=name,extracted_bd_rows=context,extracted_value=''))
        human={'covered':dict(self.answer,item_id='covered'),
               'missed':dict(self.answer,item_id='missed',status='wrong',correct_value='yes')}
        _,_,report=self.result(human)
        for summary in (report,report['human_verified'],report['composite']):
            recall=summary['bd']['table_recall']
            self.assertEqual((recall['numerator'],recall['denominator']),(1,2))
        self.assertEqual(report['bd']['not_assessed_tables'],0)
        self.assertEqual(self.items[-1]['extracted_bd_rows'],context)

    def test_B3_coordinate_reference_uses_member_override_and_rejection(self):
        item=dict(item_id='point',paper_id='p',source_id='p',category='coordinates',entity='sites',
            field='coordinates',value_kind='coordinates',allowed_values=['exact','approximate'],members=[{'entity_id':'site'}],
            extracted_value=dict(printed_string='10 N 20 E',latitude=10,longitude=20,coordinate_precision='exact',geocode_candidates=[]))
        self.append_item(item)
        answer=dict(self.answer,item_id='point',member_overrides=[dict(entity_id='site',status='wrong',
            correct_value=dict(item['extracted_value'],latitude=11),physical_page=1,location='Site',quote='11 N 20 E')])
        rows,corrections,report=self.result({'point':answer})
        self.assertFalse(rows[-1]['correct'])
        self.assertTrue(any(c['field']=='latitude' and c['new_value']==11 for c in corrections))
        self.assertEqual(report['coordinates']['exact_conversion']['rate'],0)
        self.assertAlmostEqual(report['coordinates']['error_km']['median'],111.1950802,places=4)
        self.assertFalse(report['coordinates']['items'][0]['exact'])
        for status in ('should_be_unclear','not_in_paper','cannot_tell'):
            _,_,report=self.result({'point':dict(self.answer,item_id='point',status=status)})
            self.assertEqual(report['coordinates']['exact_conversion']['denominator'],0)
            self.assertIsNone(report['coordinates']['items'][0]['error_km'])
        answer['member_overrides'][0]['correct_value']['latitude']=10.0005
        _,_,report=self.result({'point':answer})
        self.assertFalse(report['coordinates']['items'][0]['exact'])
        self.assertTrue(report['coordinates']['items'][0]['agreement_within_0_001_degrees'])

    def test_B4_wrong_member_escalates_with_pending_sibling(self):
        self.append_item(dict(self.item,item_id='j',members=[{'entity_id':'c'}]))
        answer=dict(self.answer,status='pending',member_overrides=[dict(entity_id='b',status='wrong',
            correct_value='CT',physical_page=1,location='Table 1',quote='Ploughed')])
        rows,_,report=self.result({'i':answer},{'item_ids':['i']})
        self.assertEqual([r['label'] for r in rows],['not_assessed','human_adjudicated','not_assessed'])
        self.assertEqual(report['spot_check']['wrong_item_ids'],['i'])
        self.assertEqual(report['spot_check']['escalated_item_ids'],['i','j'])
        self.assertEqual(report['spot_check']['escalation_pending'],['i','j'])
        self.assertEqual(report['human_verified']['tier1_conditional']['group_weighted']['denominator'],0)

    def test_synthetic_export_writes_copies_and_only_human_confirmed_corrections(self):
        packet=self.root/'packet'
        originals=self.root/'originals'
        originals.mkdir()
        sheet=originals/'metadata_p.csv'
        write_csv(sheet,[dict(entity='arms',entity_id=a,field='tillage_category',value='NT',status='',correct_value='',note='') for a in ('a','b')],
                  ['entity','entity_id','field','value','status','correct_value','note'])
        before=sha256(sheet)
        write_csv(packet/'CROSSWALK.csv',self.cross,list(self.cross[0]))
        write_json(packet/'PACKET_MANIFEST.json',{})
        write_json(packet/'PACKET_INPUTS.json',{'hashes':{str(sheet):before}})
        route=copy.deepcopy(self.routing)
        route['packet_manifest_sha256']=sha256(packet/'PACKET_MANIFEST.json')
        route['items'][0].update(label='to_user',action='adjudicate',reasons=[])
        for value in route['items'][0]['answers'].values():
            value['errors']=[]
        routing=self.root/'routing.json'
        spot=self.root/'spot.json'
        write_json(routing,route)
        write_json(spot,{'item_ids':[]})
        workbook=self.root/'human.xlsx'
        packets=[dict(paper_id='p',title='synthetic',pdf_path='not-opened',items=self.items)]
        build_workbook(packets,route,{'item_ids':[]},[],workbook)
        with scorer.workbook_reader(workbook,read_only=False) as wb:
            for cell,value in {'G6':'wrong','H6':'CT','I6':1,'J6':'Table 1','K6':'Ploughed'}.items():
                wb['p'][cell]=value
            wb.save(workbook)
        with patch('part_c_score.load_packets',return_value=(packets,self.items)):
            scorer.export(workbook,packet,routing,spot,originals,self.root/'export',expected_scope=(2,1))
        self.assertEqual(sha256(sheet),before)
        corrections=scorer.read_csv(self.root/'export/corrections.csv')
        self.assertEqual(len(corrections),2)
        self.assertTrue(all(r['review_status']=='human_confirmed' for r in corrections))
        self.assertEqual(scorer.read_csv(self.root/'export/filled_csv/metadata_p.csv')[0]['value'],'NT')
        self.assertEqual(scorer.read_csv(self.root/'export/filled_csv/metadata_p.csv')[0]['correct_value'],'"CT"')

    def resolution(self,provenance='rule_resolved',**changes):
        self.routing['items'][0]['label']='to_user'
        return dict(item_id='i',provenance=provenance,user_decision='',final_status='wrong',final_value='CT',
                    physical_page=1,location='Methods',quote='Moldboard ploughed.',member_overrides=[],**changes)

    def resolved_result(self,resolutions,human=None):
        return scorer.score(self.cross,self.items,self.routing,self.sample,human or {},{'p':None},self.originals,
                            resolutions=resolutions)

    def test_RES_provenance_separation_and_correction_status(self):
        for provenance in scorer.RESOLUTION_PROVENANCE:
            with self.subTest(provenance=provenance):
                resolution=self.resolution(provenance)
                rows,corrections,scores=self.resolved_result([resolution],{'i':dict(self.answer,status='pending')})
                label='model_adjudicated_pending_user' if provenance=='model_adjudicated' else provenance
                self.assertEqual({r['label'] for r in rows},{label})
                self.assertEqual(scores['human_verified']['all']['row_weighted']['denominator'],0)
                self.assertEqual(scores['composite']['all']['by_label'][label]['row_weighted']['denominator'],2)
                self.assertEqual(scores['composite']['all']['row_weighted']['rate'],0)
                self.assertEqual({r['review_status'] for r in corrections},{label})
                self.assertEqual({r['resolution_provenance'] for r in corrections},{provenance})
                self.assertTrue(all(r['human_status']=='pending' for r in rows))
                self.assertEqual(scores['checker_disagreement_against_human']['gpt']['denominator'],0)
                self.assertFalse(scores['source_accuracy_verified'])
                self.assertFalse(scores['analysis_ready'])

    def test_RES_human_precedence_including_member_and_abstention(self):
        resolution=self.resolution('model_adjudicated')
        rows,corrections,scores=self.resolved_result([resolution],{'i':self.answer})
        self.assertEqual({r['label'] for r in rows},{'human_adjudicated'})
        self.assertEqual(corrections,[])
        self.assertEqual(scores['human_verified']['all']['row_weighted']['rate'],1)
        human=dict(self.answer,status='pending',member_overrides=[dict(self.answer,entity_id='a')])
        rows,corrections,scores=self.resolved_result([resolution],{'i':human})
        self.assertEqual([r['label'] for r in rows],['human_adjudicated','model_adjudicated_pending_user'])
        self.assertEqual([c['record_id'] for c in corrections],['b'])
        self.assertEqual(scores['human_verified']['all']['group_weighted']['denominator'],0)
        self.assertEqual(scores['composite']['all']['group_weighted']['rate'],0)
        rows,corrections,_=self.resolved_result([resolution],{'i':dict(self.answer,status='cannot_tell')})
        self.assertEqual({r['label'] for r in rows},{'not_assessed'})
        self.assertEqual(corrections,[])
        human=dict(self.answer,status='wrong',correct_value='unclear')
        _,corrections,_=self.resolved_result([resolution],{'i':human})
        self.assertEqual({c['new_value'] for c in corrections},{'unclear'})
        self.assertEqual({c['review_status'] for c in corrections},{'human_confirmed'})

    def test_RES_pending_accepted_rejected_hard_cases(self):
        for decision,label,denominator in [('', 'model_adjudicated_pending_user',2),('accept','model_adjudicated',2),('reject','not_assessed',0)]:
            with self.subTest(decision=decision):
                resolution=self.resolution('model_adjudicated')
                resolution['user_decision']=decision
                rows,corrections,scores=self.resolved_result([resolution])
                self.assertEqual({r['label'] for r in rows},{label})
                self.assertEqual(scores['human_verified']['all']['row_weighted']['denominator'],0)
                self.assertEqual(scores['composite']['all']['row_weighted']['denominator'],denominator)
                self.assertEqual(len(corrections),denominator)
                self.assertEqual(scores['composite']['directive_task9']['tier1_by_field']['tillage_category']['row_weighted']['denominator'],denominator)
                if decision=='reject':self.assertTrue(all(r['correct'] is None for r in rows))
        resolution['user_decision']='reject'
        rows,_,_=self.resolved_result([resolution],{'i':self.answer})
        self.assertEqual({r['label'] for r in rows},{'human_adjudicated'})

    def test_RES_coordinate_diagnostics_use_resolution_not_extracted_point(self):
        self.item.update(category='coordinates',entity='sites',field='coordinates',value_kind='coordinates',
            allowed_values=['exact'],extracted_value=dict(printed_string='10 N 20 E',latitude=10,longitude=20,
                                                         coordinate_precision='exact',geocode_candidates=[]))
        for r in self.cross:r.update(category='coordinates',entity='sites',field='')
        self.originals['metadata_p.csv']=[dict(self.item['extracted_value']) for _ in self.cross]
        resolution=self.resolution('model_adjudicated')
        resolution['final_value']=dict(self.item['extracted_value'],latitude=11)
        _,corrections,scores=self.resolved_result([resolution])
        self.assertEqual({c['field'] for c in corrections},{'latitude'})
        self.assertEqual(scores['human_verified']['coordinates']['exact_conversion']['denominator'],0)
        self.assertEqual(scores['composite']['coordinates']['exact_conversion']['rate'],0)
        self.assertEqual(scores['composite']['directive_task9']['printed_coordinate_exact_conversion']['status'],'missed')
        resolution['user_decision']='reject'
        _,_,scores=self.resolved_result([resolution])
        self.assertEqual(scores['composite']['coordinates']['exact_conversion']['denominator'],0)

    def test_RES_unresolved_and_member_override(self):
        resolution=self.resolution()
        resolution.update(final_status='unresolved',final_value='',member_overrides=[dict(entity_id='b',
            final_status='wrong',final_value='unclear',physical_page=1,location='Methods',quote='Unspecified.',missing_reason='not_reported')])
        rows,corrections,scores=self.resolved_result([resolution])
        self.assertEqual([r['correct'] for r in rows],[None,False])
        self.assertEqual(scores['composite']['all']['group_weighted']['denominator'],0)
        self.assertEqual([c['record_id'] for c in corrections],['b'])
        self.assertEqual(corrections[0]['missing_reason'],'not_reported')

    def test_RES_validation_rejects_invalid_provenance_scope_and_members(self):
        resolution=self.resolution()
        for changes in ({'provenance':'human_verified'},{'user_decision':'accept'},{'final_value':'INVALID'},
                        {'item_id':'unknown'},{'member_overrides':[dict(entity_id='unknown')]}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                self.resolved_result([dict(resolution,**changes)])
        with self.assertRaises(ValueError):self.resolved_result([resolution,resolution])
        self.routing['items'][0]['label']='model_3of3_unverified'
        with self.assertRaises(ValueError):self.resolved_result([resolution])

    def test_RES_export_with_blank_workbook_and_resolution_manifest(self):
        packet=self.root/'packet'
        originals=self.root/'originals'
        originals.mkdir()
        sheet=originals/'metadata_p.csv'
        write_csv(sheet,[dict(value='NT') for _ in self.cross],['value'])
        before=sha256(sheet)
        write_csv(packet/'CROSSWALK.csv',self.cross,list(self.cross[0]))
        write_json(packet/'PACKET_MANIFEST.json',{})
        write_json(packet/'PACKET_INPUTS.json',{'hashes':{str(sheet):before}})
        resolution=self.resolution('model_adjudicated')
        routing=self.root/'routing.json';spot=self.root/'spot.json';workbook=self.root/'human.xlsx'
        route=copy.deepcopy(self.routing)
        route['packet_manifest_sha256']=sha256(packet/'PACKET_MANIFEST.json')
        route['items'][0].update(action='adjudicate',reasons=[])
        for a in route['items'][0]['answers'].values():a['errors']=[]
        packets=[dict(paper_id='p',title='synthetic',pdf_path='not-opened',items=self.items)]
        write_json(routing,route);write_json(spot,self.sample)
        build_workbook(packets,route,self.sample,[],workbook)
        workbook_hash=sha256(workbook)
        path=self.root/'resolutions.json';write_json(path,[resolution])
        csv_path=self.root/'resolutions.csv'
        write_csv(csv_path,[dict(resolution,member_overrides='[]')],list(resolution))
        self.assertEqual(scorer.read_resolutions(csv_path),scorer.read_resolutions(path))
        output=packet/'score_provisional'
        with patch('part_c_score.load_packets',return_value=(packets,self.items)):
            scores=scorer.export(workbook,packet,routing,spot,originals,output,expected_scope=(2,1),resolutions_path=path)
        self.assertEqual(sha256(sheet),before)
        self.assertEqual(sha256(workbook),workbook_hash)
        self.assertEqual(scores['human_verified']['all']['row_weighted']['denominator'],0)
        self.assertEqual(read_json(output/'export_manifest.json')['inputs'][str(path)],sha256(path))
        rows=scorer.read_csv(output/'filled_csv/metadata_p.csv')
        self.assertTrue(all(r['value']=='NT' and r['human_quote']=='' and r['resolution_value']=='"CT"' for r in rows))
        self.assertEqual({c['review_status'] for c in scorer.read_csv(output/'corrections.csv')},{'model_adjudicated_pending_user'})


class Benchmark(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.pdf=self.root/'paper.pdf'
        self.pdf.write_bytes(b'PDF-only synthetic identity')
        self.paper=dict(paper_id='p',pdf_path=str(self.pdf),pdf_sha256=sha256(self.pdf))
        self.selection=self.root/'selection.json'
        write_json(self.selection,{'papers':[self.paper]})
        self.scan=self.root/'prescan.csv'
        bench.prescan(self.selection,self.scan)

    def completed_prescan(self):
        rows=scorer.read_csv(self.scan)
        rows[0].update(eligibility='yes',experiments_or_sites=1,target_tables='["Table 1"]',
            target_figures='[]',outcomes='["Yield"]',arm_count=2,expected_pairs=1,
            reviewer='human',completed_at='2026-11-30',minutes=5)
        write_csv(self.scan,rows,bench.PRESCAN_FIELDS)
        lock=self.root/'prescan_locked.json'
        bench.lock_prescan(self.selection,self.scan,lock)
        return lock

    def pair(self,identity='x'):
        return dict(paper_id='p',comparison_id=identity,treatment_observation_id=identity+'t',
            control_observation_id=identity+'c',treatment_mean_standard=2,control_mean_standard=1,
            treatment_n=4,control_n=4,treatment_sd_standard=None,control_sd_standard=None,
            flag_codes=[],source_pdf_sha256=self.paper['pdf_sha256'])

    def test_synthetic_draw_is_seeded_and_excludes_all_frozen_classes(self):
        rows=[]
        for i in range(8):
            p=dict(self.paper,paper_id=str(i),main_cohort=True,survey=False,pilot=False,wave1=False,already_audited=False,high_risk=False)
            if i<5:
                p[('survey','pilot','wave1','already_audited','high_risk')[i]]=True
            rows.append(p)
        frame=self.root/'frame.json'
        write_json(frame,dict(eligibility_provenance='synthetic explicit frame',papers=rows))
        first=bench.draw(frame,self.root/'one.json',3,2)
        second=bench.draw(frame,self.root/'two.json',3,2)
        self.assertEqual(first['papers'],second['papers'])
        self.assertTrue({p['paper_id'] for p in first['papers']}<={'5','6','7'})
        self.assertEqual(first['eligible_size'],3)

    def test_prescan_has_no_pipeline_output(self):
        self.assertEqual(tuple(scorer.read_csv(self.scan)[0]),bench.PRESCAN_FIELDS)
        self.assertEqual(scorer.read_csv(self.scan)[0]['expected_pairs'],'')
        with self.assertRaises(ValueError):
            bench.lock_prescan(self.selection,self.scan,self.root/'lock.json')

    def test_lock_detects_changed_prescan(self):
        lock=self.completed_prescan()
        self.scan.write_text(self.scan.read_text('utf-8-sig')+'\n',encoding='utf8')
        with self.assertRaises(ValueError):
            bench.verify_lock(lock)

    def test_workbook_requires_lock_before_reading_pipeline(self):
        with self.assertRaises(FileNotFoundError):
            bench.build_verification(self.root/'missing-lock.json','p',self.root/'missing-pipeline',self.root/'w.xlsx')

    def workbook(self):
        lock=self.completed_prescan()
        pipeline=self.root/'pipeline'
        write_json(pipeline/'pairs.json',[self.pair()])
        write_json(pipeline/'source_bundle.json',{'pdf_sha256':self.paper['pdf_sha256']})
        write_json(pipeline/'inventory.json',{'treatment_arms':[
            dict(arm_id='a',metadata={'tillage_category':'NT'}),dict(arm_id='b',metadata={'tillage_category':'NT'})]})
        output=self.root/'verification.xlsx'
        bench.build_verification(lock,'p',pipeline,output)
        return output

    def test_workbook_roundtrip_preserves_candidates_and_metadata_groups(self):
        output=self.workbook()
        data=bench.read_verification(output)
        self.assertEqual(len(data['candidates']),1)
        self.assertEqual(len(data['metadata']),8)
        self.assertEqual(data['coverage'][0]['source_unit'],'Table 1')
        scored=bench.score_benchmark([data])
        self.assertIsNone(scored['pair_recall']['rate'])
        self.assertEqual(scored['pair_precision']['not_assessed'],1)

    def test_workbook_candidate_edit_is_rejected(self):
        output=self.workbook()
        with scorer.workbook_reader(output,read_only=False) as wb:
            wb['Candidates']['B2']='{}'
            wb.save(output)
        with self.assertRaises(ValueError) as caught:
            bench.read_verification(output)
        self.assertIn('Displayed pipeline pair changed',str(caught.exception))
        # Keep the exception live, and remove the whole directory immediately.
        self.tmp.cleanup()
        self.assertFalse(self.root.exists())

    def verified(self):
        pair=self.pair()
        return dict(paper_id='p',pairs=[pair],candidates=[
            dict(candidate_id=bench.pair_id(pair),human_status='correct',reference_pair_id='r1',
                 human_page=1,human_location='Table 1',effect_defect='no')],
            missed=[],metadata=[],coverage=[dict(source_unit='Table 1',human_checked='yes',present_in_pipeline='yes')],
            review=dict(pair_enumeration_complete='yes',completion_without_crash='yes',active_minutes=10,cost_cny=.5,cost_usd=0))

    def test_scoring_has_real_numerators_denominators_and_leakage(self):
        data=self.verified()
        data['missed']=[dict(reference_pair_id='r2',reference_values='{"treatment_mean_standard":3,"control_mean_standard":1}',
                            human_page=2,human_location='Table 2')]
        score=bench.score_benchmark([data])
        self.assertEqual(score['pair_recall']['numerator'],1)
        self.assertEqual(score['pair_recall']['denominator'],2)
        self.assertEqual(score['pair_recall']['rate'],.5)
        self.assertEqual(score['core_value_accuracy']['numerator'],4)
        self.assertEqual(score['core_value_accuracy']['excluded_both_missing'],2)
        self.assertEqual(score['lnrr_within_002']['rate'],1)
        self.assertEqual(score['effect_flag_leakage']['rate'],0)
        self.assertEqual(score['thresholds']['pair_recall']['status'],'missed')
        data['candidates'][0]['effect_defect']='yes'
        self.assertEqual(bench.score_benchmark([data])['effect_flag_leakage']['rate'],1)

    def test_B5_missing_selected_paper_keeps_completion_denominator(self):
        write_json(self.selection,{'papers':[self.paper,dict(self.paper,paper_id='q')]})
        self.scan=self.root/'two_prescan.csv'
        bench.prescan(self.selection,self.scan)
        scans=scorer.read_csv(self.scan)
        for row in scans:
            row.update(eligibility='yes',experiments_or_sites=1,target_tables='["Table 1"]',target_figures='[]',
                outcomes='["Yield"]',arm_count=2,expected_pairs=1,reviewer='human',completed_at='2026-11-30',minutes=5)
        write_csv(self.scan,scans,bench.PRESCAN_FIELDS)
        lock=self.root/'two_locked.json'
        bench.lock_prescan(self.selection,self.scan,lock)
        pipeline=self.root/'pipeline'
        write_json(pipeline/'pairs.json',[self.pair()])
        write_json(pipeline/'inventory.json',{})
        write_json(pipeline/'source_bundle.json',{'pdf_sha256':self.paper['pdf_sha256']})
        good,bad=self.root/'good.xlsx',self.root/'crashed.xlsx'
        bench.build_verification(lock,'p',pipeline,good)
        bench.build_verification(lock,'q',self.root/'absent_pipeline',bad)
        with scorer.workbook_reader(good,read_only=False) as wb:
            wb['Review']['B5']='yes'
            wb.save(good)
        failed=bench.read_verification(bad)
        self.assertIn('inventory.json',failed['missing_outputs'])
        self.assertEqual(failed['review']['completion_without_crash'],'no')
        with self.assertRaisesRegex(ValueError,'Incomplete primary input set'):
            bench.export_scores([good],self.root/'incomplete')
        self.assertFalse((self.root/'incomplete/scores.json').exists())
        result=bench.export_scores([good,bad],self.root/'complete_scope')
        self.assertEqual((result['completion']['numerator'],result['completion']['denominator']),(1,2))
        self.assertEqual(result['thresholds']['completion']['status'],'missed')
        self.assertEqual(result['completion']['missing_output_paper_ids'],['q'])
        pending=bench.read_verification(good)
        pending['review']['completion_without_crash']=None
        result=bench.score_benchmark([pending,failed])
        self.assertEqual(result['completion']['denominator'],2)
        self.assertEqual(result['completion']['not_assessed'],1)
        self.assertEqual(result['thresholds']['completion']['status'],'not_assessed')

    def test_B6_spurious_defect_counts_in_leakage(self):
        data=self.verified()
        spurious=self.pair('spurious')
        data['pairs'].append(spurious)
        data['candidates'].append(dict(candidate_id=bench.pair_id(spurious),human_status='spurious',
            human_page=1,human_location='Table 1',effect_defect='yes'))
        result=bench.score_benchmark([data])
        self.assertEqual((result['effect_flag_leakage']['numerator'],result['effect_flag_leakage']['denominator']),(1,2))
        self.assertEqual(result['core_value_accuracy']['matched_pairs'],1)
        self.assertEqual(result['thresholds']['effect_flag_leakage']['status'],'missed')
        data['pairs']=data['pairs'][1:]
        data['candidates']=data['candidates'][1:]
        self.assertEqual(bench.score_benchmark([data])['effect_flag_leakage']['rate'],1)
        from flag_rules import FLAGS
        data['pairs'][0]['flag_codes']=[next(c for c,f in FLAGS.items() if f['blocks']=='effect')]
        self.assertEqual(bench.score_benchmark([data])['effect_flag_leakage']['rate'],0)

    def test_wrong_fields_are_still_matched_pairs_and_lnrr_can_fail(self):
        data=self.verified()
        data['candidates'][0].update(human_status='wrong_field',wrong_fields='["treatment_mean_standard"]',
            checked_fields='["treatment_mean_standard","control_mean_standard"]',
            reference_values='{"treatment_mean_standard":4,"control_mean_standard":1}')
        score=bench.score_benchmark([data])
        self.assertEqual(score['pair_precision']['rate'],1)
        self.assertEqual(score['pair_recall']['rate'],1)
        self.assertEqual(score['core_value_accuracy']['denominator'],2)
        self.assertEqual(score['core_value_accuracy']['not_assessed'],4)
        self.assertEqual(score['lnrr_within_002']['rate'],0)

    def test_incomplete_enumeration_cannot_claim_recall_threshold(self):
        data=self.verified()
        data['review']['pair_enumeration_complete']='no'
        score=bench.score_benchmark([data])
        self.assertEqual(score['thresholds']['pair_recall']['status'],'not_assessed')
        self.assertEqual(score['pair_recall']['conditional_observed_rate'],1)

    def test_duplicate_missed_and_matched_reference_is_rejected(self):
        data=self.verified()
        data['missed']=[dict(reference_pair_id='r1')]
        with self.assertRaises(ValueError):
            bench.score_benchmark([data])

    def test_core_configuration_and_missing_denominators(self):
        data=self.verified()
        data['pairs'][0]['treatment_mean_standard']=0
        result=bench.score_benchmark([data])['core_value_accuracy']
        self.assertEqual((result['numerator'],result['denominator'],result['excluded_both_missing']),(4,4,2))
        self.assertEqual(result['configured_value_slots'],result['denominator']+result['not_assessed']+result['excluded_both_missing'])
        self.assertEqual(result['method_status'],'pending method confirmation at Gate C')
        alternate=bench.score_benchmark([data],core_value_config='matched_pair_means')['core_value_accuracy']
        self.assertEqual(alternate['denominator'],2)
        self.assertEqual(alternate['excluded_both_missing'],0)
        with self.assertRaises(ValueError):
            bench.score_benchmark([data],core_value_config='unknown')

    def test_one_sided_missing_counts_as_incorrect(self):
        data=self.verified()
        data['candidates'][0].update(human_status='wrong_field',wrong_fields=['treatment_n','treatment_sd_standard'],
            checked_fields=['treatment_n','treatment_sd_standard','control_sd_standard'],
            reference_values={'treatment_n':None,'treatment_sd_standard':1,'control_sd_standard':None})
        core=bench.score_benchmark([data])['core_value_accuracy']
        self.assertEqual((core['numerator'],core['denominator'],core['excluded_both_missing'],core['not_assessed']),(0,2,1,3))

    def test_unknown_pair_not_in_matched_value_denominator(self):
        data=self.verified()
        data['candidates'][0]['human_status']='not_assessed'
        core=bench.score_benchmark([data])['core_value_accuracy']
        self.assertEqual(core['matched_pairs'],0)
        self.assertEqual(core['configured_value_slots'],0)
        self.assertEqual(core['unassessed_candidate_pairs'],1)
        self.assertIsNone(core['rate'])

    def metadata_fixture(self):
        return [dict(group_id='g',entity='arms',field='tillage_category',members=['a','b'],pipeline_value='NT',
                     human_status='ok',member_overrides={'b':{'status':'wrong','correct_value':'CT'}}),
                dict(group_id='latitude',entity='sites',field='latitude',members=['s'],pipeline_value=10,human_status='ok'),
                dict(group_id='bd',entity='arm_observations',field='bulk_density',members=['bd'],pipeline_value=1.2,human_status='not_assessed')]

    def test_tier1_is_per_field_with_member_overrides_coordinates_bd(self):
        data=self.verified()
        data['metadata']=self.metadata_fixture()
        report=bench.score_benchmark([data])['tier1_field_agreement']
        self.assertEqual(report['by_field']['tillage_category']['percentage'],50)
        self.assertEqual(report['by_field']['latitude']['percentage'],100)
        self.assertEqual(report['by_field']['bulk_density']['not_assessed'],1)
        self.assertEqual(report['by_paper']['p']['tillage_category']['denominator'],2)

    def test_second_checker_counts_percentages_and_unassessed(self):
        first=self.verified()
        first['eligibility']='yes'
        first['metadata']=self.metadata_fixture()
        second=copy.deepcopy(first)
        second['eligibility']='doubt'
        second['candidates'][0]['human_status']='wrong_field'
        second['metadata'][0]['member_overrides']={'b':{'status':'wrong','correct_value':'RT'}}
        report=bench.score_benchmark([first],[second])['checker_agreement']
        self.assertEqual(report['doubly_checked_papers'],1)
        self.assertEqual(report['eligibility']['percentage'],0)
        self.assertEqual(report['pair_verdicts']['percentage'],0)
        self.assertEqual((report['tier1_fields']['numerator'],report['tier1_fields']['denominator']),(2,3))
        self.assertEqual(report['tier1_fields']['not_assessed'],1)
        self.assertEqual(report['tier1_by_field']['tillage_category']['percentage'],50)

    def test_second_checker_absent_is_not_perfect_agreement(self):
        report=bench.score_benchmark([self.verified()])['checker_agreement']
        self.assertEqual(report['doubly_checked_papers'],0)
        self.assertIsNone(report['eligibility']['percentage'])
        self.assertEqual(report['not_doubly_checked_papers'],1)

    def test_second_checker_rejects_changed_pipeline(self):
        first=self.verified()
        second=copy.deepcopy(first)
        second['pairs'][0]['treatment_mean_standard']=10
        with self.assertRaises(ValueError):
            bench.score_benchmark([first],[second])

    def test_tier1_builder_uses_converted_coordinates_and_soc_bd(self):
        inv={'site_registry':[dict(site_id='s',latitude=10,longitude=20,coordinate_precision='exact',
                                  metadata={'country':'Country','admin1':'Region'})],
             'metric_registry':[dict(metric_id='m',outcome_domain='SOC',metadata={'soc_metric_type':'stock'})]}
        core={'observations':[dict(arm_observation_id='bd',supporting_variable='bulk_density',arm_id='a',
                                  mean_value=1.2,unit_reported='g/cm3',soil_depth_top_cm=0,soil_depth_bottom_cm=10)]}
        groups=bench.tier1_groups(inv,core)
        self.assertEqual(next(g['value'] for g in groups if g['field']=='latitude'),10)
        bd=next(g for g in groups if g['field']=='bulk_density')
        self.assertEqual(bd['members'],['bd'])
        self.assertEqual(bd['value']['mean_value'],1.2)
        with self.assertRaises(ValueError):
            bench.tier1_groups(inv)

    def test_workbook_carries_locked_eligibility(self):
        data=bench.read_verification(self.workbook())
        self.assertEqual(data['eligibility'],'yes')


class RepairGateTests(unittest.TestCase):
    def test_I1_quotes_preserve_numeric_signs_and_separators(self):
        from part_c_common import quote_found
        for left,right in (('-1.2','1.2'),('1.2','-1.2'),('+1.2','1.2'),('1e-3','1e3'),
                           ('1-2','12'),('1,200','1200'),('1.2','12'),('-\n1.2','1.2'),('−1.2','1.2'),
                           ('x-y','xy'),('x-\ny','xy')):
            with self.subTest(left=left,right=right):
                self.assertFalse(quote_found(left,right))
        self.assertTrue(quote_found('−1.2','-1.2'))
        self.assertTrue(quote_found('independent','inde-\npendent'))
        self.assertTrue(quote_found('long-term','long-\nterm'))
        self.assertTrue(quote_found('office','of\ufb01ce'))

    def test_I2_checker_gap_gate_blocks_routing_and_workbook_until_user_choice(self):
        import part_c_check as check
        with tempfile.TemporaryDirectory() as name:
            root=Path(name)
            items=[dict(item_id='i'+str(i),paper_id='p',category='tier1',entity='arms',field='tillage_category',
                value_kind='token',allowed_values=['NT'],extracted_value='NT',members=[{'entity_id':'a'+str(i)}]) for i in range(46)]
            packet=dict(paper_id='p',page_count=1,pages=[{'text_file':'page.txt'}],items=items)
            folder=root/'papers/p'
            folder.mkdir(parents=True)
            (folder/'page.txt').write_text('Zero tillage.',encoding='utf8')
            write_json(root/'PACKET_MANIFEST.json',{})
            for c in check.CHECKERS:
                write_json(root/'locks'/f'{c}.json',{})
            def loaded(path,checker,packets):
                answers=[] if checker=='gpt' else [dict(item_id=i['item_id'],status='ok',physical_page=1,
                    location='Table 1',quote='Zero tillage.') for i in items]
                return {f'answers/{checker}/p.json':dict(paper_id='p',checker=checker,answers=answers),
                        f'evidence/{checker}/p.json':dict(paper_id='p',checker=checker,evidence=[])}
            output=root/'routing'
            decision=output/'GAP_DECISION.json'
            with patch('part_c_check.load_packets',return_value=([packet],items)),patch('part_c_check.read_locked',side_effect=loaded):
                with self.assertRaisesRegex(ValueError,'GAP_DECISION'):
                    check.route(root,output)
                gap=read_json(output/'checker_gaps.json')['checkers']['gpt']
                self.assertEqual((gap['unresolved_papers'],gap['unresolved_items']),(1,46))
                self.assertFalse((output/'routing.json').exists())
                write_json(decision,dict(checker='gpt',choice='wait',date='2026-11-30'))
                with self.assertRaisesRegex(ValueError,'user chose wait'):
                    check.route(root,output)
                write_json(decision,dict(checker='gpt',choice='two_model_fallback',date='2026-11-30'))
                routed=check.route(root,output)
            self.assertEqual({r['label'] for r in routed['items']},{'two_model_fallback'})
            write_json(decision,dict(checker='gpt',choice='wait',date='2026-11-30'))
            with self.assertRaisesRegex(ValueError,'user chose wait'):
                build_workbook([packet],routed,{'item_ids':[]},[],root/'blocked.xlsx',decision)
            self.assertFalse((root/'blocked.xlsx').exists())
            write_json(decision,dict(checker='gpt',choice='two_model_fallback',date='2026-11-30'))
            build_workbook([packet],routed,{'item_ids':[]},[],root/'allowed.xlsx',decision)
            with scorer.workbook_reader(root/'allowed.xlsx') as wb:
                self.assertEqual(wb['p'].max_row,5)
            few=[dict(items[i],paper_id='p'+str(i)) for i in range(3)]
            validations={c:{i['item_id']:dict(valid=c!='gpt',answer=None if c=='gpt' else {'status':'ok'}) for i in few} for c in check.CHECKERS}
            decision.unlink()
            with self.assertRaisesRegex(ValueError,'GAP_DECISION'):
                check.checker_gap_gate(few,validations,decision)
            self.assertEqual(check.checker_gap_gate(few[:2],validations,decision)['status'],'ready')


class GapFallbackTests(unittest.TestCase):
    """T2d: real failure shapes, entirely synthetic packets and locked answers."""

    def setUp(self):
        import part_c_check as check
        self.check = check
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.output = self.root/'routing'
        self.decision = self.output/'GAP_DECISION.json'

    def fixture(self, sizes):
        self.packets, self.items = [], []
        self.data = {c:{} for c in self.check.CHECKERS}
        write_json(self.root/'PACKET_MANIFEST.json',{})
        for p,size in enumerate(sizes):
            pid = 'p'+str(p)
            items = [dict(item_id=f'{pid}-{i}',paper_id=pid,source_id=pid,category='tier1',
                entity='arms',field='tillage_category',value_kind='token',allowed_values=['NT','CT','unclear'],
                extracted_value='NT',members=[{'entity_id':f'{pid}-a{i}'}]) for i in range(size)]
            packet = dict(paper_id=pid,page_count=1,pages=[{'text_file':'page.txt'}],items=items)
            folder = self.root/'papers'/pid
            folder.mkdir(parents=True)
            (folder/'page.txt').write_text('Zero tillage. Ploughed soil.',encoding='utf8')
            self.packets.append(packet)
            self.items.extend(items)
            for c in self.check.CHECKERS:
                self.data[c][pid] = dict(checker=c,paper_id=pid,answers=[dict(item_id=i['item_id'],
                    status='ok',physical_page=1,location='Table 1',quote='Zero tillage.') for i in items])

    def lock(self):
        for c in self.check.CHECKERS:
            for pid,data in self.data[c].items():
                path = self.root/f'answers/{c}/{pid}.json'
                if isinstance(data,bytes):
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(data)
                elif data is not None:
                    write_json(path,data)
                write_json(self.root/f'evidence/{c}/{pid}.json',dict(checker=c,paper_id=pid,evidence=[]))
            with patch('part_c_check.load_packets',return_value=(self.packets,self.items)):
                self.check.lock_checker(self.root,c)

    def route(self):
        with patch('part_c_check.load_packets',return_value=(self.packets,self.items)):
            return self.check.route(self.root,self.output)

    def receipt(self, choice='two_model_fallback', checker='gpt', **extra):
        write_json(self.decision,dict(checker=checker,choice=choice,date='2026-11-30',**extra))

    def real_pattern(self):
        self.fixture([31,31]+[2]*8)
        self.data['gpt']['p0'] = None
        for c in self.check.CHECKERS:
            for a in self.data[c]['p1']['answers']:
                a['quote'] = 'Unavailable in the garbled synthetic text layer.'
        for p in range(2,10):
            self.data[self.check.CHECKERS[p%3]]['p'+str(p)]['answers'][0]['status'] = 'cannot_tell'
        answers = self.data['claude']['p0']['answers']
        answers[1]['quote'] = 'Not on the page.'
        answers[2]['status'] = 'cannot_tell'
        answers[3]['member_overrides'] = [dict(entity_id='p0-a3',status='ok',physical_page=1,
                                             location='Table 1',quote='Zero tillage.')]
        for c in ('claude','gemini'):
            self.data[c]['p0']['answers'][4].update(status='wrong',correct_value='CT')
            self.data[c]['p0']['answers'][6]['status'] = 'should_be_unclear'
        answers[5]['status'] = 'should_be_unclear'
        answers[7]['physical_page'] = 2
        self.lock()

    def test_T2d_real_pattern_counts_only_absent_answers_and_applies_scoped_choice(self):
        self.real_pattern()
        before = self.route()
        gate = before['checker_gap_gate']
        self.assertEqual(gate['status'],'ready')
        self.assertEqual((gate['checkers']['gpt']['unresolved_papers'],gate['checkers']['gpt']['unresolved_items']),(1,31))
        self.assertEqual([gate['checkers'][c]['unresolved_items'] for c in ('claude','gemini')],[0,0])
        self.assertTrue(all(r['label']=='to_user' for r in before['items'] if r['paper_id'] in ('p0','p1')))
        self.receipt(paper_ids=['p0'],source='Synthetic explicit user choice')
        after = self.route()
        missing = [r for r in after['items'] if r['paper_id']=='p0']
        self.assertEqual(sum(r['label']=='two_model_fallback' for r in missing),24)
        expected = {1:'invalid_or_missing_answer',2:'abstention',3:'member_override',4:'unanimous_correction',
                    5:'status_split',6:'does_not_confirm_extracted_value',7:'invalid_or_missing_answer'}
        by_id = {r['item_id']:r for r in after['items']}
        for i,reason in expected.items():
            row = by_id[f'p0-{i}']
            self.assertEqual(row['label'],'to_user')
            self.assertIn(reason,row['reasons'])
            self.assertIn('fallback_checker_missing',row['reasons'])
        self.assertEqual(by_id['p0-4']['action'],'confirm_correction')
        self.assertTrue(all(r['label']=='to_user' for r in after['items'] if r['paper_id']=='p1'))
        self.assertEqual(after['checker_gap_gate']['fallback_item_ids']['gpt'],[f'p0-{i}' for i in range(31)])
        self.assertEqual(len(scorer.read_csv(self.output/'two_model_fallback.csv')),24)
        self.assertFalse(after['source_accuracy_verified'])
        self.assertFalse(after['analysis_ready'])

    def test_T2d_three_missing_papers_pause_wait_then_two_model_decision(self):
        self.fixture([2,2,2])
        for p in self.data['gpt']:
            self.data['gpt'][p] = None
        self.data['claude']['p2']['answers'][1]['status'] = 'cannot_tell'
        self.lock()
        with self.assertRaisesRegex(ValueError,'GAP_DECISION'):
            self.route()
        self.assertFalse((self.output/'routing.json').exists())
        self.receipt('wait')
        with self.assertRaisesRegex(ValueError,'user chose wait'):
            self.route()
        self.assertFalse((self.output/'routing.json').exists())
        self.receipt()
        routed = self.route()
        self.assertEqual(sum(r['label']=='two_model_fallback' for r in routed['items']),5)
        self.assertEqual(routed['items'][-1]['label'],'to_user')
        self.assertIn('fallback_checker_missing',routed['items'][-1]['reasons'])

    def test_T2d_two_checkers_with_large_gaps_refuse_fallback(self):
        self.fixture([1,1,1])
        for c in ('gpt','claude'):
            self.data[c] = {p:None for p in self.data[c]}
        self.lock()
        with self.assertRaisesRegex(ValueError,'GAP_DECISION'):
            self.route()
        self.receipt()
        with self.assertRaisesRegex(ValueError,'Two-model fallback'):
            self.route()
        write_json(self.decision,dict(decisions=[dict(checker=c,choice='two_model_fallback',date='2026-11-30')
                                               for c in ('gpt','claude')]))
        with self.assertRaisesRegex(ValueError,'Two-model fallback'):
            self.route()
        self.assertFalse((self.output/'routing.json').exists())

    def test_T2d_decoding_schema_and_missing_entries_count_duplicate_and_invalid_do_not(self):
        self.fixture([2]*6)
        self.data['gpt']['p0'] = b'{broken JSON'
        self.data['gpt']['p1']['answers'] = 'invalid list schema'
        self.data['gpt']['p2']['answers'].pop()
        self.data['gpt']['p3']['answers'].append(copy.deepcopy(self.data['gpt']['p3']['answers'][0]))
        self.data['gpt']['p4']['paper_id'] = 'wrong identity'
        self.data['gpt']['p5']['answers'][0]['physical_page'] = 2
        self.lock()
        with self.assertRaisesRegex(ValueError,'GAP_DECISION'):
            self.route()
        gap = read_json(self.output/'checker_gaps.json')['checkers']['gpt']
        self.assertEqual((gap['unresolved_papers'],gap['unresolved_items']),(3,5))
        self.assertEqual(gap['item_ids'],['p0-0','p0-1','p1-0','p1-1','p2-1'])
        self.receipt()
        routed = self.route()
        by_id = {r['item_id']:r for r in routed['items']}
        self.assertEqual(by_id['p3-0']['label'],'to_user')
        self.assertEqual(by_id['p4-0']['label'],'to_user')
        self.assertEqual(by_id['p5-0']['label'],'to_user')
        self.assertTrue(all(by_id[i]['label']=='two_model_fallback' for i in gap['item_ids']))

    def test_T2d_receipt_scope_small_wait_and_single_checker_limit(self):
        self.fixture([2,2])
        self.data['gpt'] = {p:None for p in self.data['gpt']}
        self.data['claude']['p1']['answers'].pop()
        self.lock()
        self.receipt('wait',paper_ids=['p0'])
        with self.assertRaisesRegex(ValueError,'user chose wait'):
            self.route()
        self.receipt(paper_ids=['p0'])
        routed = self.route()
        self.assertEqual([r['label'] for r in routed['items']],['two_model_fallback']*2+['to_user']*2)
        self.receipt()
        routed = self.route()
        self.assertEqual([r['label'] for r in routed['items']],['two_model_fallback']*3+['to_user'])
        self.assertIn('invalid_or_missing_answer',routed['items'][-1]['reasons'])
        self.assertIn('fallback_checker_missing',routed['items'][-1]['reasons'])
        write_json(self.decision,dict(decisions=[dict(checker=c,choice='two_model_fallback',date='2026-11-30')
                                               for c in ('gpt','claude')]))
        with self.assertRaisesRegex(ValueError,'Two-model fallback'):
            self.route()
        for extra in ({'paper_ids':['unknown']},{'paper_ids':'p0'},{'paper_ids':None},
                      {'source':42},{'date':'not a date'}):
            write_json(self.decision,dict(dict(checker='gpt',choice='two_model_fallback',date='2026-11-30'),**extra))
            with self.subTest(extra=extra),self.assertRaises(ValueError):
                self.route()

    def test_T2d_scope_leaving_large_unanswered_gap_stays_paused(self):
        self.fixture([46,1])
        self.data['gpt'] = {p:None for p in self.data['gpt']}
        self.lock()
        self.receipt(paper_ids=['p1'])
        with self.assertRaisesRegex(ValueError,'above the allowance'):
            self.route()
        self.assertFalse((self.output/'routing.json').exists())
        self.receipt(paper_ids=['p0'])
        routed = self.route()
        self.assertEqual(sum(r['label']=='two_model_fallback' for r in routed['items']),46)
        self.assertEqual(routed['items'][-1]['label'],'to_user')

    def test_T2d_blank_confirmations_are_accepted_only_when_both_remaining_answers_confirm(self):
        self.fixture([3])
        self.data['gpt']['p0'] = None
        for item in self.items:
            item['extracted_value'] = ''
        for c in ('claude','gemini'):
            self.data[c]['p0']['answers'][0].update(status='not_in_paper',sections_searched=['Methods'])
            self.data[c]['p0']['answers'][1]['status'] = 'should_be_unclear'
        self.data['claude']['p0']['answers'][2].update(status='wrong',correct_value='CT')
        self.data['gemini']['p0']['answers'][2].update(status='wrong',correct_value='NT')
        self.lock()
        self.receipt()
        routed = self.route()
        self.assertEqual([r['label'] for r in routed['items']],['two_model_fallback']*2+['to_user'])
        self.assertIn('different_corrections',routed['items'][2]['reasons'])
        self.assertIn('fallback_checker_missing',routed['items'][2]['reasons'])

    def test_T2d_workbook_excludes_accepted_fallback_except_blind_and_rechecks_choice(self):
        self.real_pattern()
        self.receipt(paper_ids=['p0'])
        routed = self.route()
        output = self.root/'human.xlsx'
        sample = {'item_ids':['p0-0']}
        build_workbook(self.packets,routed,sample,[],output,self.decision)
        with scorer.workbook_reader(output) as wb:
            rows = list(wb['p0'].iter_rows(min_row=6,values_only=True))
            self.assertEqual({r[0] for r in rows},{'p0-0'}|{f'p0-{i}' for i in range(1,8)})
            blind = next(r for r in rows if r[0]=='p0-0')
            self.assertEqual(blind[1],'blind_spot_check')
            self.assertTrue(all(v is None for v in blind[12:]))
        inconsistent = copy.deepcopy(routed)
        inconsistent['items'][1]['label'] = 'two_model_fallback'
        with self.assertRaisesRegex(ValueError,'Fallback routing inconsistent'):
            build_workbook(self.packets,inconsistent,sample,[],self.root/'invalid.xlsx',self.decision)
        self.decision.unlink()
        with self.assertRaisesRegex(ValueError,'Fallback routing inconsistent'):
            build_workbook(self.packets,routed,sample,[],self.root/'revoked.xlsx',self.decision)

    def test_T2d_sampler_and_escalation_include_both_accepted_labels(self):
        from test_part_c import PartC
        items,routed = PartC().sample_fixture()
        for row in routed['items']:
            if not row['item_id'].endswith('0'):
                row['label'] = 'two_model_fallback'
        sample = self.check.sample_accepted(items,routed,501)
        by_id = {r['item_id']:r for r in routed['items']}
        self.assertEqual(len(sample['item_ids']),30)
        self.assertEqual([s['selected'] for s in sample['strata']],[15,3,6,2,4])
        self.assertEqual(sample['strata'][0]['spread_units_selected'],10)
        self.assertEqual(sample['strata'][2]['spread_units_selected'],4)
        self.assertTrue(any(by_id[i]['label']=='two_model_fallback' for i in sample['item_ids']))
        self.assertEqual(sample,self.check.sample_accepted(list(reversed(items)),routed,501))
        for category in ('tier1','bd_values'):
            bad = next(i for i in items if i['item_id']==('bd_values4' if category=='bd_values' else 'tier13'))
            escalated = self.check.escalated_items(items,routed,[bad['item_id']],{'item_ids':[bad['item_id']]})
            expected = {i['item_id'] for i in items if
                        (i.get('bd_table')==bad['bd_table'] if category=='bd_values' else i['field']==bad['field'])}
            self.assertEqual(set(escalated),expected)
            self.assertEqual({by_id[i]['label'] for i in escalated},set(self.check.ACCEPTED_LABELS))

    def test_T2d_scorer_reports_fallback_separately_and_human_overrides_escalate(self):
        case = PartCScore()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.append_item(dict(case.item,item_id='fallback',members=[{'entity_id':'c'}]))
        case.routing['items'][-1]['label'] = 'two_model_fallback'
        case.routing['items'][-1]['answers']['gpt'] = dict(valid=False,answer=None,errors=['missing_answer'])
        rows,corrections,scores = case.result()
        self.assertEqual([r['label'] for r in rows],['model_3of3_unverified']*2+['two_model_fallback'])
        table = scores['composite']['all']
        self.assertEqual(table['row_weighted']['denominator'],3)
        self.assertEqual(table['by_label']['model_3of3_unverified']['row_weighted']['denominator'],2)
        self.assertEqual(table['by_label']['two_model_fallback']['row_weighted']['denominator'],1)
        self.assertEqual(scores['human_verified']['all']['row_weighted']['denominator'],0)
        self.assertEqual(scores['label_shares']['two_model_fallback'],1/3)
        for name in ('human_verified','composite'):
            diagnostics = scores[name]['directive_task9']
            groups = [diagnostics['tier1_by_field']['tillage_category'],
                      diagnostics['tier1_by_paper']['p'],
                      diagnostics['tier1_by_paper_and_field']['p']['tillage_category']]
            for measures in groups:
                self.assertEqual(set(measures),{'row_weighted','group_weighted'})
                for weight,denominator in (('row_weighted',3),('group_weighted',2)):
                    expected = denominator if name=='composite' else 0
                    self.assertEqual(measures[weight]['denominator'],expected)
                    self.assertEqual(measures[weight]['status'],'met' if expected else 'not_assessed')
        self.assertFalse(corrections)
        self.assertFalse(scores['source_accuracy_verified'])
        self.assertFalse(scores['analysis_ready'])
        rows,_,scores = case.result(sample={'item_ids':['fallback']})
        self.assertEqual(rows[-1]['label'],'not_assessed')
        self.assertEqual(scores['composite']['all']['by_label']['two_model_fallback']['row_weighted']['denominator'],0)
        answer = dict(case.answer,item_id='fallback',status='wrong',correct_value='CT')
        rows,corrections,scores = case.result({'fallback':answer},{'item_ids':['fallback']})
        self.assertEqual([r['label'] for r in rows],['not_assessed']*2+['human_adjudicated'])
        self.assertEqual(scores['spot_check']['escalation_pending'],['i'])
        self.assertEqual(scores['human_verified']['all']['row_weighted']['denominator'],1)
        self.assertEqual(len(corrections),1)


if __name__=='__main__':
    unittest.main()
