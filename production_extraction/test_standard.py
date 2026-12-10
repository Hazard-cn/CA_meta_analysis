import tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import common, batch_transport, vision_standard as standard
from contracts import obj, S


class StandardTest(unittest.TestCase):
    def test_standard_full_price_and_cache_resume(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            common.save(root/'run_policy.json',dict(deepseek_cap_cny=8,openai_cap_usd=.8,trial_cap_cny=15,deepseek_per_paper_max_calls=12,deepseek_per_paper_cap_cny=1))
            receipt={'id':'response_test','status':'completed','service_tier':'default',
                     'usage':{'input_tokens':100,'output_tokens':20,'input_tokens_details':{'cached_tokens':0}},
                     'output':[{'type':'message','content':[{'type':'output_text','text':'{"answer":"ok"}'}]}]}
            response=SimpleNamespace(model_dump=lambda **kw:receipt)
            calls=[]
            class Stream:
                def __enter__(self):return self
                def __exit__(self,*args):pass
                def __iter__(self):return iter([SimpleNamespace(type='response.completed',response=response)])
            def stream(**kw):calls.append(kw);return Stream()
            client=SimpleNamespace(responses=SimpleNamespace(stream=stream))
            spec=dict(custom_id='std_plan',paper_id='paper',job_id='figure',phase='plan',diagnostic=False,
                      body={'model':common.MODEL,'service_tier':'default'},body_sha256='fixed',
                      schema=obj({'answer':S}),maximum_usd=.02,items=None,transport='OpenAI_Standard_Responses')
            with patch.object(common,'OUT',root),patch.object(batch_transport,'OUT',root),patch.object(standard,'OUT',root):
                result=standard.request(client,spec)
                self.assertEqual(result['status'],'complete')
                self.assertAlmostEqual(result['cost_usd'],.0002)
                self.assertEqual(standard.request(client,spec),result)
                self.assertEqual(len(calls),1)
                self.assertEqual(calls[0]['service_tier'],'default')
                self.assertAlmostEqual(common.Budget().totals()['openai_usd'],.0002)

    def test_unknown_prior_request_keeps_reservation_and_never_dispatches(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            common.save(root/'run_policy.json',dict(deepseek_cap_cny=8,openai_cap_usd=.8,trial_cap_cny=15,deepseek_per_paper_max_calls=12,deepseek_per_paper_cap_cny=1))
            with patch.object(common,'OUT',root),patch.object(standard,'OUT',root):
                common.Budget().reserve_many([dict(key='unknown',provider='openai',paper='paper',phase='read',reserved=.1)])
                with self.assertRaises(common.BudgetStop):
                    standard.request(None,{'custom_id':'unknown'})
                self.assertAlmostEqual(common.Budget().totals()['openai_maximum_usd'],.1)


if __name__=='__main__':unittest.main()
