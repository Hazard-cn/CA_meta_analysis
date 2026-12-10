"""Zero-network reproductions of the independent review, using real reference IDs."""
import copy
import json
import math
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from . import schema
from .assembly import assemble, exclusion
from .budget import Budget, StopController, HardStop
from .checks import check_cell, standardized
from .fixtures import inventory, responder
from .pipeline import paper_pipeline
from .score_dev30 import load_benchmark, score_pairs, compatible, reference_scalars
from .test_v6 import packet, row, policy
from .transport import PaidTerra, MockTerra
from .util import RUN, read


class ReviewR1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.refs = {r['id']: r for r in load_benchmark()[0]}

    def setUp(self):
        (RUN/'fix_r1').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=RUN/'fix_r1')
        self.folder = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def real_packet(self):
        return read(RUN/'packets/S006c629b84fa4f80/packet.json')

    def test_B1_stop_dispatch_interleaving(self):
        controller = StopController(self.folder)
        released, stopped = threading.Event(), threading.Event()
        real_lock = controller.lock
        authorized = threading.Event()
        class BoundaryLock:
            def acquire(self, *a, **kw): return real_lock.acquire(*a, **kw)
            def release(self):
                real_lock.release()
                if threading.current_thread().name == 'worker-A' and authorized.is_set() and not released.is_set():
                    released.set()
                    if not stopped.wait(5): raise AssertionError('worker B did not stop')
            def __enter__(self): self.acquire(); return self
            def __exit__(self, *args): self.release()
        controller.lock = BoundaryLock()
        budget = Budget(self.folder, policy=policy())
        authorize = budget.authorize_dispatch
        def authorize_and_mark(key):
            authorize(key); authorized.set()
        budget.authorize_dispatch = authorize_and_mark
        calls, failures = [], []
        def create(**args):
            calls.append(controller.event.is_set())
            # Model the real HTTP transport's completed-send trace; no socket.
            if hasattr(controller, 'request_hook'):
                request = SimpleNamespace(extensions={})
                controller.request_hook(request)
                request.extensions['trace']('http11.send_request_body.complete', {})
            return SimpleNamespace(output_text='{"cells":[]}', model_dump=lambda: {
                'status':'completed','id':'mock','usage':{'input_tokens':10,'output_tokens':10}})
        client = PaidTerra.__new__(PaidTerra)
        client.client = SimpleNamespace(responses=SimpleNamespace(
            input_tokens=SimpleNamespace(count=Mock(return_value=SimpleNamespace(input_tokens=10))), create=create))
        client.controller, client.budget, client.pid = controller, budget, 'A'
        client.folder, client.calls = self.folder/'paper', []
        def worker_a():
            try: client.call('extract', 'mock', [], schema.EXTRACT, 100)
            except BaseException as exc: failures.append(exc)
        def worker_b():
            if released.wait(5): controller.stop('HTTP401 boundary in another worker')
            stopped.set()
        a=threading.Thread(target=worker_a,name='worker-A'); b=threading.Thread(target=worker_b,name='worker-B')
        b.start(); a.start(); a.join(8); b.join(8)
        self.assertFalse(a.is_alive() or b.is_alive())
        self.assertTrue(stopped.is_set())
        self.assertFalse(any(calls), 'generation entered after hard stop')
        self.assertTrue(all(isinstance(e,HardStop) for e in failures), failures)

    def test_B2_permuted_repairs_preserve_cell_bindings(self):
        p=self.real_packet(); normal=responder(p)
        def answer(phase,messages):
            result=normal(phase,messages)
            if phase.startswith('rework_'): result['cells'].reverse()
            return result
        paper_pipeline(p,MockTerra(answer),self.folder)
        rows=read(self.folder/'core_tables.json')['observations']
        for r in rows:
            self.assertEqual(r['cell_id'],r['arm_observation_id'].split(':')[-1])
            self.assertTrue(r['cell_id'].endswith('_'+r['arm_id']))
            self.assertIn(r['cell_id'],r['location'])
        pair=next(p for p in read(self.folder/'pairs.json') if p['outcome_domain']=='Yield')
        self.assertEqual((pair['treatment_mean_standard'],pair['control_mean_standard']),(6000,5000))

    def test_M1_empty_responses_are_incomplete(self):
        p=self.real_packet(); normal=responder(p)
        def answer(phase,messages):
            return normal(phase,messages) if phase.startswith('inventory') else {'cells':[]}
        result=paper_pipeline(p,MockTerra(answer),self.folder)
        for source in read(self.folder/'grid_coverage.json')['sources']:
            self.assertEqual(source['extracted'],0)
            self.assertFalse(source['complete'])
            self.assertEqual(len(source['missing']),source['expected'])
            self.assertEqual(source['synthesized_placeholders'],source['expected'])
        self.assertEqual(result['ledger']['scope']['extracted_cells'],0)
        self.assertEqual(result['observations'],4)

    def test_M2_sd_uses_validated_n_and_sem(self):
        for typ,n,quote,expected in [('SE',12,'',None),('SEM',3,'MOCK plots',500*math.sqrt(3))]:
            with self.subTest(typ=typ,n=n):
                inv=inventory(packet());s=inv['source_registry'][0];rows=[row(g,s) for g in s['grid']]
                for r in rows:
                    r.update(uncertainty_type=typ,independent_n=n,uncertainty_n_quote=quote)
                    r.update(standardized(r,r))
                core,pairs=assemble('SYNTH',inv,rows,self.folder)
                p=pairs[0]
                self.assertEqual(p['treatment_n'],None if expected is None else 3)
                if expected is None:
                    self.assertIsNone(p['treatment_sd_standard']);self.assertIsNone(p['treatment_variance_standard'])
                else:
                    self.assertIsNotNone(p['treatment_sd_standard'])
                    self.assertAlmostEqual(p['treatment_sd_standard'],expected)
                    self.assertAlmostEqual(p['treatment_variance_standard'],expected**2)
                self.assertEqual(core['observations'][0]['sd_standard'],p['treatment_sd_standard'])

    def test_M3_final_flags_tiers_and_blockers(self):
        for unit,mean,code in [('unsupported',6,'R04'),('Mg/ha',150,'H04')]:
            with self.subTest(code=code):
                inv=inventory(packet());s=inv['source_registry'][0];rows=[row(g,s) for g in s['grid']]
                for r in rows:
                    r.update(unit_reported=unit,mean_value=mean,quote=str(mean)+' 0.5')
                    r['provenance'][0]['quote']=r['quote']
                    errors,std=check_cell(r,r,s,'MOCK a MOCK b MOCK mean '+r['quote'],'')
                    r.update(std,flag_codes=sorted({f['code'] for f in errors}))
                _,pairs=assemble('SYNTH',inv,rows,self.folder)
                self.assertIn(code,pairs[0]['flag_codes'])
                self.assertEqual(pairs[0]['mean_tier_pass'],code=='R04')
                if code=='R04':self.assertTrue(pairs[0]['same_raw_unit_ratio_compatible'])
                if code=='H04': self.assertIn(code,pairs[0]['mean_blockers'])

    def test_M4_sites_and_mutual_uniqueness(self):
        for pid,ids in [('S48716133d80e8bb7',['sc_075d22cb85e0e34eef21bc9f','sc_c0ce103f8db905edeeb37bd4']),
                        ('S528dae5dc9bcf333',['sc_0fe6c10e31a4a0e3ed5c8f10','sc_242705710e32839f6580cbb7'])]:
            refs=[self.refs[pid+':'+i] for i in ids]
            p=dict(refs[0]['comparison'],paper_id=pid,pair_id='candidate')
            with self.subTest(pid=pid,kind='site'):
                self.assertEqual(len(score_pairs([p],refs)['matches']),1)
            p.pop('site',None);p.pop('experiment',None)
            with self.subTest(pid=pid,kind='many-to-one'):
                scored=score_pairs([p],refs)
                self.assertEqual(scored['matches'],{})
                self.assertEqual(scored['precision']['counts'],{'unknown':1})
            with self.subTest(pid=pid,kind='one-to-many'):
                self.assertEqual(score_pairs([p,dict(p,pair_id='second')],refs[:1])['matches'],{})

    def test_M5_actual_wue_and_fraction_descriptors(self):
        for key,changes in [
            ('Sccf0f2cbf9405011:sc_00263adeca9d829b36c30046',dict(outcome_domain='WUE',outcome_metric='WUE_ET')),
            ('S755e453204b9bae8:sc_0488a0f02f97808953df5103',dict(outcome_domain='SOC',outcome_metric='soc_concentration',carbon_pool='particle_size_fraction',carbon_pool_label='clay'))]:
            ref=self.refs[key]['comparison'];candidate=dict(ref,**changes);candidate.pop('outcome')
            with self.subTest(reference=key):
                self.assertTrue(compatible(candidate,ref))
                other=dict(candidate)
                if changes['outcome_domain']=='WUE': other.update(outcome_metric='PUE',measurement_basis='precipitation use efficiency')
                else: other['carbon_pool_label']='sand'
                self.assertFalse(compatible(other,ref))

    def test_M6_raw_reference_units_and_single_conversion(self):
        ref=self.refs['Sef80fa417b9c64dd:sc_d0ea29f706e368e938221343']
        values,known=reference_scalars(ref['values'],ref['comparison'])
        self.assertIn('treatment_mean_standard',known)
        self.assertAlmostEqual(values['treatment_mean_standard'],.291)
        self.assertAlmostEqual(values['control_mean_standard'],.222)
        comparison={'outcome':'SOC concentration','measurement_basis':'soil mass'}
        values,_=reference_scalars({'treatment_mean_raw':12,'unit_reported':'g C/kg soil'},comparison)
        self.assertEqual(values['treatment_mean_standard'],12)
        values,_=reference_scalars({'treatment_mean_standard':6000,'unit_standard':'kg/ha',
            'treatment_mean_raw':6,'unit_reported':'Mg/ha','treatment_sd_standard':500}, {'outcome':'grain yield'})
        self.assertEqual((values['treatment_mean_standard'],values['treatment_sd_standard']),(6000,500))

    def test_M7_unmatched_candidate_six_scalar_bounds(self):
        comparison={'outcome':'grain yield','treatment_label':'NT','control_label':'CT','crop':'wheat',
                    'year_or_season':'2000','depth':'','measurement_basis':'dry grain','aggregation_basis':'cell'}
        values={'treatment_mean_standard':6000,'control_mean_standard':5000,'treatment_n':3,'control_n':3,
                'treatment_sd_standard':500,'control_sd_standard':500,'unit_standard':'kg/ha'}
        ref={'id':'r','paper_id':'SYNTH','included':True,'invalid':False,'comparison':comparison,'values':values,
             'values_status':'resolved','values_label':'model_2of2_unverified','basis':'dual_checker_enumeration','item':{}}
        p=dict(comparison,**values,paper_id='SYNTH',pair_id='p')
        scored=score_pairs([p,dict(p,pair_id='unknown',year_or_season='2001')],[ref])
        m=scored['core_values']
        self.assertEqual((m['numerator'],m['denominator'],m['not_assessed']),(6,6,6))
        self.assertEqual((m['lower'],m['upper']),(.5,1))
        self.assertEqual(len(scored['scalar_rows']),12)

    def test_M8_target_crop_rotation_and_conflicts(self):
        inv=inventory(packet());s=inv['source_registry'][0];g=s['grid'][0];arm=inv['treatment_arms'][0]
        g['crop_name']='winter wheat / sugar beet-winter wheat-winter wheat rotation'
        self.assertEqual(exclusion(g,arm,inv),'')
        for name,scope in [('canola','target'),('wheat','non_target'),('wheat-canola rotation','target')]:
            with self.subTest(name=name,scope=scope):
                rows=[row(x,s) for x in s['grid']]
                for r in rows:r.update(crop_name=name,crop_scope=scope)
                core,pairs=assemble('SYNTH',inv,rows,self.folder)
                self.assertEqual(len(pairs),1)
                self.assertIn('H12',pairs[0]['flag_codes'])
                self.assertFalse(pairs[0]['mean_tier_pass'])
                self.assertNotIn('scope_exclusion_rule',core['observations'][0])


if __name__=='__main__': unittest.main(verbosity=2)
