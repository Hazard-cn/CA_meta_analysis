import unittest
from batch_retry import retry_specs
from batch_transport import confirmed_zero_execution

class Retry(unittest.TestCase):
    def test_release_only_explicit_terminal_zero_usage(self):
        r={'status':'cancelled','usage':{'input_tokens':0,'output_tokens':0,'total_tokens':0},'request_counts':{'completed':0,'failed':0},'output_file_id':None,'error_file_id':None}
        self.assertTrue(confirmed_zero_execution(r));self.assertFalse(confirmed_zero_execution({**r,'status':'cancelling'}));self.assertFalse(confirmed_zero_execution({**r,'usage':{}}));self.assertFalse(confirmed_zero_execution({**r,'output_file_id':'partial'}))
    def test_preserve_success_and_reuse_exact_input(self):
        old=[{'job_id':'j1','status':'complete','data':{'x':1}},{'job_id':'j2','status':'error'}]
        specs=[{'job_id':'j1','custom_id':'a','body':{'model':'test','input':'original1'}},{'job_id':'j2','custom_id':'b','body':{'model':'test','input':'original2'}}]
        kept,retry=retry_specs(old,specs,'r1')
        self.assertEqual(list(kept),['j1']);self.assertEqual(len(retry),1);self.assertEqual(retry[0]['custom_id'],'b_r1');self.assertEqual(retry[0]['body'],specs[1]['body']);self.assertEqual(specs[1]['custom_id'],'b')

if __name__=='__main__':unittest.main()
