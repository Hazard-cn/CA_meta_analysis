"""Additional boundary checks for the review fixes, entirely offline."""
import copy
import threading
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from .budget import StopController, HardStop
from .util import RUN, read, write, sha256

class ReviewSupportTests(unittest.TestCase):
    def setUp(self):
        (RUN/'fix_r1').mkdir(exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=RUN/'fix_r1');self.folder=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()

    def test_actual_httpcore_trace_keeps_four_requests_in_flight(self):
        import httpx,httpcore
        from httpcore._backends.mock import MockBackend,MockStream
        controller=StopController(self.folder)
        waiting=threading.Event();finish=threading.Event();mutex=threading.Lock();readers=[]
        class Stream(MockStream):
            def read(self,*args,**kw):
                with mutex:
                    if threading.get_ident() not in readers:readers.append(threading.get_ident())
                    if len(readers)==4:waiting.set()
                if not finish.wait(5):raise AssertionError('response waits were serialized')
                return super().read(*args,**kw)
        class Backend(MockBackend):
            def connect_tcp(self,*args,**kw):
                return Stream([b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}'])
        transport=httpx.HTTPTransport(retries=0)
        transport._pool=httpcore.ConnectionPool(network_backend=Backend([]))
        with httpx.Client(transport=transport,event_hooks={'request':[controller.request_hook]}) as client:
            def request(i):
                with controller.dispatch():return client.post('https://offline.invalid/mock',json={'i':i}).status_code
            with ThreadPoolExecutor(4) as pool:
                futures=[pool.submit(request,i) for i in range(4)]
                try:
                    self.assertTrue(waiting.wait(5),'four requests must reach response wait together')
                    controller.stop('mock 401 in another completed request')
                    with self.assertRaises(HardStop):request(4)
                finally:finish.set()
                self.assertEqual([f.result() for f in futures],[200]*4)

    def test_explicit_missing_dispositions_count_without_placeholders(self):
        from .pipeline import paper_pipeline,missing_cell
        from .transport import MockTerra
        from .fixtures import responder
        import json
        p=read(RUN/'packets/S006c629b84fa4f80/packet.json');normal=responder(p)
        def answer(phase,messages):
            if phase.startswith('inventory'):return normal(phase,messages)
            payload=json.loads(messages[0]['content'][0]['text'])
            cells=[missing_cell(g,payload['source']) for g in payload['grid']]
            for c in cells:c.update(missing_reason='unreadable in supplied source',location='source cell')
            return {'cells':cells}
        paper_pipeline(p,MockTerra(answer),self.folder)
        for s in read(self.folder/'grid_coverage.json')['sources']:
            self.assertTrue(s['complete']);self.assertEqual(s['explicit_missing_or_unreadable'],2)
            self.assertEqual(s['synthesized_placeholders'],0);self.assertEqual(s['readable'],0)

    def test_failed_paper_preserves_full_frozen_denominator(self):
        from .pipeline import paper_pipeline
        from .transport import MockTerra
        from .fixtures import responder
        p=read(RUN/'packets/S006c629b84fa4f80/packet.json');normal=responder(p)
        def answer(phase,messages):
            if phase.startswith('extract_mock_figure'):raise RuntimeError('offline paper failure')
            return normal(phase,messages)
        with self.assertRaises(RuntimeError):paper_pipeline(p,MockTerra(answer),self.folder)
        coverage=read(self.folder/'grid_coverage.json')['sources']
        self.assertEqual(sum(s['expected'] for s in coverage),4)
        self.assertEqual(sum(s['extracted'] for s in coverage),2)
        self.assertEqual(sum(s['synthesized_placeholders'] for s in coverage),0)

    def test_reordered_cell_check_refuses_foreign_identity(self):
        from .checks import check_cell
        with self.assertRaises(AssertionError):check_cell({'cell_id':'a'},{'cell_id':'b'},{},'','')

    def test_unsupported_reference_format_reports_id(self):
        from .score_dev30 import score_pairs
        ref={'id':'unsupported-reference','paper_id':'X','included':True,'comparison':{'outcome':'grain yield'},
             'values_status':'resolved','values':{'treatment_mean_raw':3,'unit_reported':'ambiguous'},
             'values_label':'model_2of2_unverified','basis':'not_assessed','item':{}}
        report=score_pairs([],[ref])
        self.assertEqual(report['unsupported_reference_formats'][0]['reference_id'],ref['id'])
        self.assertTrue(any(i['reason']=='unsupported or absent unit/basis' for i in report['unsupported_reference_formats'][0]['issues']))

    def test_policy_preparation_and_startup_authorization(self):
        from .prepare_policy import prepare_policy,validate_policy
        from .launch import self_check,main
        pol=read(RUN/'run_policy.json');f=self.folder/'protected.txt';f.write_text('snapshot','utf8')
        from .test_v6 import startup_packets
        write(self.folder/'input_manifest.json',{'selected_paper_ids':pol['allowed_paper_ids'],
            'files':[{'path':str(f),'bytes':f.stat().st_size,'sha256':sha256(f)},*startup_packets(self.folder,pol['allowed_paper_ids'])]})
        write(self.folder/'run_policy.json',pol)
        h=prepare_policy(45,4.5,self.folder)
        prepared=self_check(self.folder,h)
        self.assertEqual((prepared['total_cap_usd'],prepared['per_paper_cap_usd']),(45,4.5))
        self.assertIn(h,(self.folder/'RUN_COMMANDS.md').read_text('utf8'))
        with patch('extraction_v6.launch.self_check',return_value=prepared),patch('extraction_v6.launch.getpass.getpass') as prompt:
            self.assertEqual(main(['--execution-mode','live','--policy-sha256',h,'--execute','--authorize-total-usd','25',
                '--authorize-per-paper-usd','1.5','--confirm-key-revoked']),2)
            prompt.assert_not_called()
        (self.folder/'STOP_NEW_REQUESTS').write_text('stop','utf8')
        with self.assertRaises(HardStop):self_check(self.folder,h)
        with self.assertRaises(HardStop):prepare_policy(45,4.5,self.folder)
        for total,per in [(0,1),(45,float('nan')),(45,46)]:
            with self.assertRaises(HardStop):validate_policy(dict(prepared,total_cap_usd=total,per_paper_cap_usd=per))

    def test_policy_never_rebaselines_protected_input_changes(self):
        from .prepare_policy import prepare_policy
        pol=read(RUN/'run_policy.json');f=self.folder/'protected.txt';f.write_text('old','utf8')
        write(self.folder/'input_manifest.json',{'selected_paper_ids':pol['allowed_paper_ids'],
            'files':[{'path':str(f),'bytes':f.stat().st_size,'sha256':sha256(f)}]})
        write(self.folder/'run_policy.json',pol);before=sha256(self.folder/'input_manifest.json')
        f.write_text('new','utf8')
        with self.assertRaises(HardStop):prepare_policy(45,4.5,self.folder)
        self.assertEqual(sha256(self.folder/'input_manifest.json'),before)

if __name__=='__main__':unittest.main(verbosity=2)
