import unittest,tempfile,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import common,batch_transport as bt
from common import packed,Budget
from contracts import obj,arr,S

class Receipt:
    def __init__(self,d):self.__dict__.update(d);self.data=d
    def model_dump(self,mode=None):return self.data

class BatchTest(unittest.TestCase):
    def test_reordered_receipts_and_resume(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);common.save(root/'run_policy.json',dict(deepseek_cap_cny=8,openai_cap_usd=.8,trial_cap_cny=15,deepseek_per_paper_max_calls=12,deepseek_per_paper_cap_cny=1))
            schema=obj({'answer':S});usage=dict(input_tokens=100,output_tokens=20,input_tokens_details={'cached_tokens':0})
            records=[{'custom_id':k,'response':{'status_code':200,'body':{'id':'response_'+k,'status':'completed','usage':usage,'output':[{'type':'message','content':[{'type':'output_text','text':packed({'answer':k})}]}]}},'error':None} for k in ('b','a')]
            batch=Receipt(dict(id='batch_test',status='completed',output_file_id='out',error_file_id=None,request_counts={'completed':2,'failed':0,'total':2},metadata={}))
            count={'create':0}
            def create(**kw):count['create']+=1;return batch
            client=SimpleNamespace(files=SimpleNamespace(create=lambda **kw:SimpleNamespace(id='file_test'),content=lambda fid:SimpleNamespace(content=('\n'.join(packed(r) for r in records)).encode())),batches=SimpleNamespace(create=create,retrieve=lambda bid:batch))
            specs=[dict(custom_id=k,paper_id='p',job_id='j',phase='read',diagnostic=False,body={'model':common.MODEL},schema=schema,maximum_usd=.02,items=[]) for k in ('a','b')]
            with patch.object(common,'OUT',root),patch.object(bt,'OUT',root):
                a=bt.execute_wave(client,'test',specs);b=bt.execute_wave(client,'test',specs)
                self.assertEqual(count['create'],1);self.assertEqual([r['data']['answer'] for r in a],['a','b']);self.assertEqual(a,b)
                self.assertEqual(Budget().totals()['unsettled'],0);self.assertAlmostEqual(Budget().totals()['openai_usd'],.0002)
    def test_unknown_submission_never_duplicate(self):
        with tempfile.TemporaryDirectory() as td:
            client=SimpleNamespace(batches=SimpleNamespace(list=lambda **kw:[]))
            with self.assertRaises(RuntimeError):bt.recover_submit(client,{'state':'submitting','scope_key':'missing'},Path(td)/'state.json')

if __name__=='__main__':unittest.main()
