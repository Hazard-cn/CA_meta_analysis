import unittest,tempfile,copy
from pathlib import Path
from unittest.mock import patch
import text_pipeline as tp
from common import OUT,read,BudgetStop

class Adaptive(unittest.TestCase):
    def test_truncation_distinguished_from_network_failure(self):
        schema={'type':'object','properties':{},'required':[],'additionalProperties':False}
        with patch.object(tp,'ds_call',lambda *a,**kw:{'status':'error','audit':{'finish_reason':'length'}}):
            with self.assertRaises(tp.InvalidOutput):tp.call(None,'fixture','body','',{},schema)
        with patch.object(tp,'ds_call',lambda *a,**kw:{'status':'error','audit':{}}):
            with self.assertRaises(tp.TransportFailure):tp.call(None,'fixture','body','',{},schema)
    def fixture(self):
        inv=copy.deepcopy(read(next((OUT/'papers').glob('*/inventory.json'))));inv['assets']=[]
        b={'paper_id':'fixture','sources':[dict(source_id='p'+str(i),physical_page=i,kind='native_pdf_text',text='source '+str(i)) for i in range(1,5)]}
        return inv,b
    def test_whole_default_and_real_failure_binary(self):
        inv,b=self.fixture();sizes=[]
        def fake(client,pid,phase,prompt,payload,schema,check=None):
            sizes.append(len(payload['target_sources']))
            if len(sizes)==1:raise tp.InvalidOutput('actual schema validation failure fixture')
            return {'observations':[],'coverage_note':'','unresolved_items':[]}
        with tempfile.TemporaryDirectory() as td,patch.object(tp,'OUT',Path(td)),patch.object(tp,'call',fake):
            rows,errors,splits=tp.values(None,'fixture',inv,b)
            self.assertEqual(sizes,[4,2,2]);self.assertEqual(len(splits),1)
    def test_completed_left_half_survives_right_cap(self):
        inv,b=self.fixture();calls=[]
        def fake(client,pid,phase,prompt,payload,schema,check=None):
            calls.append(phase)
            if len(calls)==1:raise tp.InvalidOutput('actual validation failure')
            if len(calls)==3:raise BudgetStop('paper cap')
            return {'observations':[{'mean_value':7,'arm_id':'fixture'}],'coverage_note':'','unresolved_items':[]}
        with tempfile.TemporaryDirectory() as td,patch.object(tp,'OUT',Path(td)),patch.object(tp,'call',fake),patch.object(tp,'hydrate',lambda r,*a:r):
            rows,errors,splits=tp.values(None,'fixture',inv,b)
            self.assertEqual(len(rows),1);self.assertEqual(rows[0]['mean_value'],7);self.assertTrue(errors)

if __name__=='__main__':unittest.main()
