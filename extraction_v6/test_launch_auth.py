"""Credential-free launcher regressions; SDK calls are replaced with local mocks."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout,redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from . import launch
from .budget import HardStop, StopController
from .test_v6 import startup_packets
from .util import MODEL, RUN, read, sha256, write


class LaunchAuthTests(unittest.TestCase):
    def test_live_rejects_offline_flags_before_prompt_or_policy(self):
        variants=[['--manifest','x'],['--manifest=x'],['--table-mode','replay_observations'],
                  ['--figure-index','x'],['--figure-tier','none'],['--run-dir','x'],
                  ['--strict-dev30-policy'],['--table-m=interpret_ocr']]
        for extra in variants:
            with self.subTest(extra=extra),patch.object(launch,'self_check') as policy,patch.object(launch.getpass,'getpass') as prompt,patch.object(launch,'PaidTerra') as provider,redirect_stderr(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as stopped:launch.main(['--execution-mode','live',*extra])
                self.assertEqual(stopped.exception.code,2)
                self.assertIn('offline-only',output.getvalue())
                policy.assert_not_called();prompt.assert_not_called();provider.assert_not_called()

    def setUp(self):
        scratch=RUN/'tests'
        scratch.mkdir(exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=scratch)
        self.folder=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def invoke_main(self,key,execute=True):
        policy={'total_cap_usd':65,'per_paper_cap_usd':4.5}
        args=['--execution-mode','live','--policy-sha256','offline']
        if execute:
            args+=['--execute','--authorize-total-usd','65',
                   '--authorize-per-paper-usd','4.5','--confirm-key-revoked']
        output=io.StringIO()
        with patch.object(launch,'RUN',self.folder), \
             patch.object(launch,'self_check',return_value=policy), \
             patch.object(launch.sys.stdin,'isatty',return_value=True), \
             patch.object(launch.getpass,'getpass',return_value=key) as prompt, \
             patch.object(launch,'execute',return_value=0) as dispatch, \
             patch.object(launch,'PaidTerra') as provider,redirect_stdout(output):
            status=launch.main(args)
        provider.assert_not_called()
        return status,output.getvalue(),prompt,dispatch,policy

    def test_hidden_key_strips_surrounding_whitespace(self):
        dummy='sk-offline-placeholder'
        status,output,prompt,dispatch,policy=self.invoke_main(' \t'+dummy+'\r\n')
        self.assertEqual(status,0)
        prompt.assert_called_once_with('OpenAI key (hidden): ')
        dispatch.assert_called_once_with(self.folder,policy,dummy)
        self.assertEqual(output,f'Key sanity: characters={len(dummy)}; whitespace_removed=True; starts_with_sk=True\n')

    def test_sanity_output_reveals_only_count_and_two_booleans(self):
        for dummy,prefix in [('sk-offline-placeholder',True),('offline-placeholder',False)]:
            with self.subTest(prefix=prefix):
                status,output,_,dispatch,_=self.invoke_main(dummy)
                self.assertEqual(status,0)
                dispatch.assert_called_once()
                self.assertEqual(output,f'Key sanity: characters={len(dummy)}; whitespace_removed=False; starts_with_sk={prefix}\n')
                self.assertNotIn(dummy,output)

    def test_empty_after_stripping_stops_before_any_client(self):
        for raw,removed in [('',False),(' \r\n\t ',True)]:
            with self.subTest(whitespace=removed):
                status,output,_,dispatch,_=self.invoke_main(raw)
                self.assertEqual(status,2)
                dispatch.assert_not_called()
                self.assertEqual(output,f'Key sanity: characters=0; whitespace_removed={removed}; starts_with_sk=False\nSTOP: empty key\n')

    def test_offline_startup_never_prompts_or_preflights(self):
        status,output,prompt,dispatch,_=self.invoke_main('unused',execute=False)
        self.assertEqual(status,0)
        prompt.assert_not_called()
        dispatch.assert_not_called()
        self.assertIn('no provider calls',output)

    def fake_sdk(self,error=None,events=None):
        events=events if events is not None else []
        def retrieve(model):
            events.append('models.retrieve')
            self.assertEqual(model,MODEL)
            self.assertFalse((self.folder/'STARTED.json').exists())
            self.assertFalse((self.folder/'ledgers').exists())
            self.assertFalse((self.folder/'papers').exists())
            if error is not None:raise error
            return SimpleNamespace(id=MODEL)
        sdk=SimpleNamespace(models=SimpleNamespace(retrieve=Mock(side_effect=retrieve)),
                            responses=Mock(),close=Mock())
        captured={}
        def construct(**kwargs):
            captured.update(kwargs)
            def close():
                events.append('close')
                kwargs['http_client'].close()
            sdk.close.side_effect=close
            return sdk
        return sdk,captured,construct

    def test_preflight_success_reuses_paper_client_config_before_dispatch(self):
        events=[]
        sdk,kwargs,construct=self.fake_sdk(events=events)
        budget=Mock()
        budget.totals.return_value={'openai_usd':0}
        def make_budget(**_):
            events.append('Budget')
            return budget
        def make_pool(**_):
            events.append('ThreadPoolExecutor')
            return MagicMock()
        with patch('openai.OpenAI',side_effect=construct) as factory, \
             patch.object(launch,'Budget',side_effect=make_budget), \
             patch.object(launch,'ThreadPoolExecutor',side_effect=make_pool), \
             patch('extraction_v6.score_dev30.run_score'),redirect_stdout(io.StringIO()):
            status=launch.execute(self.folder,{'allowed_paper_ids':[]},'sk-offline-placeholder')
        self.assertEqual(status,0)
        self.assertEqual(events,['models.retrieve','close','Budget','ThreadPoolExecutor'])
        factory.assert_called_once()
        sdk.models.retrieve.assert_called_once_with('gpt-6.1-terra')
        sdk.responses.assert_not_called()
        sdk.close.assert_called_once()
        self.assertEqual(kwargs['api_key'],'sk-offline-placeholder')
        self.assertEqual(kwargs['base_url'],'https://api.openai.com/v1')
        self.assertEqual(kwargs['max_retries'],0)
        self.assertEqual(kwargs['timeout'],900)
        self.assertEqual(kwargs['http_client'].timeout.read,900)
        self.assertEqual(kwargs['http_client']._transport._pool._retries,0)
        self.assertIsInstance(kwargs['http_client'].event_hooks['request'][0].__self__,StopController)
        self.assertTrue(kwargs['http_client'].is_closed)
        self.assertEqual(read(self.folder/'auth_preflight.json')['status'],'passed')

    def check_preflight_failure(self,code):
        secret='sk-offline-must-never-appear'
        error=RuntimeError('provider echoed '+secret)
        error.status_code=code
        sdk,_,construct=self.fake_sdk(error)
        output=io.StringIO()
        with patch('openai.OpenAI',side_effect=construct) as factory, \
             patch.object(launch,'Budget') as budget, \
             patch.object(launch,'ThreadPoolExecutor') as pool, \
             patch.object(launch,'paper_pipeline') as paper,redirect_stdout(output):
            status=launch.execute(self.folder,{'allowed_paper_ids':['A','B','C','D']},secret)
        self.assertEqual(status,2)
        factory.assert_called_once()
        sdk.models.retrieve.assert_called_once_with(MODEL)
        sdk.close.assert_called_once()
        sdk.responses.assert_not_called()
        budget.assert_not_called()
        pool.assert_not_called()
        paper.assert_not_called()
        for name in ('STARTED.json','papers','ledgers','run_result.json'):
            self.assertFalse((self.folder/name).exists())
        detail=read(self.folder/'hard_stop.json')
        self.assertEqual(detail['phase'],'authentication_preflight')
        self.assertEqual(detail['status_code'],code)
        self.assertEqual(detail['paper_slots_started'],0)
        self.assertEqual(detail['spend_usd'],0)
        self.assertTrue((self.folder/'STOP_NEW_REQUESTS').exists())
        for content in [output.getvalue(),*(p.read_text('utf8') for p in self.folder.rglob('*') if p.is_file())]:
            self.assertNotIn(secret,content)
            self.assertNotIn(str(error),content)
        return output.getvalue()

    def test_401_stops_all_slots_and_redacts_error(self):
        self.assertEqual(self.check_preflight_failure(401),
            'STOP: OpenAI rejected the key (HTTP 401); nothing was spent\n')

    def test_403_stops_all_slots_and_redacts_error(self):
        self.assertEqual(self.check_preflight_failure(403),
            'STOP: OpenAI rejected the key (HTTP 403); nothing was spent\n')

    def test_404_reports_model_unavailable_and_stops(self):
        self.assertEqual(self.check_preflight_failure(404),
            'STOP: Model gpt-6.1-terra is unavailable to this key (HTTP 404); nothing was spent\n')

    def test_network_error_stops_without_retry_or_exception_text(self):
        self.assertIn('authentication preflight failed',self.check_preflight_failure(None))

    def test_startup_accepts_archived_attempt_and_refuses_each_live_marker(self):
        ids=[f'P{i}' for i in range(30)]
        write(self.folder/'input_manifest.json',{'selected_paper_ids':ids,
              'files':startup_packets(self.folder,ids)})
        policy=read(RUN/'run_policy.json')
        policy.update(allowed_paper_ids=ids,input_manifest_sha256=sha256(self.folder/'input_manifest.json'))
        write(self.folder/'run_policy.json',policy)
        h=sha256(self.folder/'run_policy.json')
        markers=('STARTED.json','STOP_NEW_REQUESTS','hard_stop.json','ledgers/combined_budget.sqlite')
        for name in markers:
            archived=self.folder/'attempt1_auth401'/name
            archived.parent.mkdir(parents=True,exist_ok=True)
            archived.write_text('archived evidence','utf8')
        self.assertEqual(launch.self_check(self.folder,h),policy)
        for name in markers:
            with self.subTest(marker=name):
                live=self.folder/name
                live.parent.mkdir(parents=True,exist_ok=True)
                live.write_text('live marker','utf8')
                with patch.object(launch,'RUN',self.folder), \
                     patch.object(launch.getpass,'getpass') as prompt, \
                     patch.object(launch,'PaidTerra') as provider,redirect_stdout(io.StringIO()):
                    self.assertEqual(launch.main(['--execution-mode','live','--policy-sha256',h,'--execute']),2)
                prompt.assert_not_called()
                provider.assert_not_called()
                live.unlink()
        self.assertEqual(launch.self_check(self.folder,h),policy)


if __name__=='__main__':unittest.main(verbosity=2)
