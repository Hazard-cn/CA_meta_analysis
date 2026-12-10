"""Round 2 regression probes, real frozen references plus synthetic PDF evidence."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import fitz
from . import schema
from .util import RUN, read, sha256
from .fixtures import inventory, blind_inventory, value
from .packet import build_packet, prepare_source_views
from .pipeline import paper_pipeline
from .transport import MockTerra, PaidTerra
from .score_dev30 import load_benchmark, descriptor, compatible, reference_scalars


class ReviewR2Tests(unittest.TestCase):
    def setUp(self):
        (RUN/'fix_r2').mkdir(exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=RUN/'fix_r2');self.folder=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()

    def packet(self, raster=True):
        doc=fitz.open();page=doc.new_page(width=600,height=800)
        page.insert_text((30,35),'Searchable journal header with no table values',fontsize=10)
        text='MOCK a MOCK b MOCK mean MOCK value 6.0 SD 0.5 MOCK value 5.0 SD 0.5'
        if raster:
            sample=fitz.open();sample.new_page(width=500,height=160).insert_text((10,60),text,fontsize=8)
            page.insert_image(fitz.Rect(50,160,550,320),stream=sample[0].get_pixmap().tobytes('png'));sample.close()
        else:page.insert_text((60,220),text,fontsize=8)
        pdf=self.folder/('raster.pdf' if raster else 'text.pdf');doc.save(pdf);doc.close()
        packet=build_packet({'paper_id':'SYNTH','pdf_path':str(pdf),'pdf_sha256':sha256(pdf)},self.folder/('raster' if raster else 'text'))[0]
        inv=inventory(packet);inv['source_registry']=inv['source_registry'][:1]
        inv['source_registry'][0]['page_regions'][0].update(bbox_normalized=[.08,.19,.93,.42],source_complete=True)
        return packet,inv

    def run_readings(self, packet, inv, mode='matched', bad_native=False, name='paper'):
        def answer(phase,messages):
            if phase in ('inventory','inventory_reconcile'):return copy.deepcopy(inv)
            if phase=='inventory_blind':return blind_inventory(inv)
            payload=json.loads(messages[0]['content'][0]['text'])
            cells=[value(g,payload['source']) for g in payload['grid']]
            for c in cells:
                c.update(quote='' if not bad_native else 'invented 999 value',visual_locator='Table MOCK row '+c['cell_id'])
            if (mode=='primary_only' and phase.startswith('verify_')) or (mode=='blind_only' and phase.startswith(('extract_','rework_'))):cells=[]
            if mode=='disagreed' and phase.startswith('verify_'):
                for c in cells:c['mean_value']+=1
            result={'cells':cells}
            return result
        result=paper_pipeline(packet,MockTerra(answer),self.folder/name)
        return read(self.folder/name/'core_tables.json')['observations'],result

    def test_R2_01_runoff_four_frozen_references(self):
        ids={'sc_3d3f82e3bc6e09558b8ed2ff','sc_a652efe7e1d44a4a4ae36eae','sc_ad55425004042ff90651b3ce','sc_ffa6407c5d4edbdb29226046'}
        refs=[r for r in load_benchmark()[0] if r['id'].split(':')[-1] in ids];self.assertEqual(len(refs),4)
        candidates=[]
        for ref in refs:
            with self.subTest(reference=ref['id']):
                candidate={**ref['comparison'],'outcome_domain':'Runoff','outcome_metric':'runoff_depth'}
                self.assertEqual(descriptor(ref['comparison'])['outcome_domain'],'Runoff')
                self.assertTrue(compatible(candidate,ref['comparison']))
                vals,_=reference_scalars(ref['values'],ref['comparison'])
                self.assertTrue(vals);self.assertEqual(vals['treatment_mean_standard'],ref['values']['treatment_mean_raw'])
                self.assertEqual(vals['control_mean_standard'],ref['values']['control_mean_raw'])
                candidates.append({**candidate,**vals,'paper_id':ref['paper_id'],'pair_id':ref['id']})
        from .score_dev30 import score_pairs
        score=score_pairs(candidates,refs)
        self.assertEqual(len(score['matches']),4)
        self.assertEqual(score['precision']['numerator'],4)

    def test_R2_01_every_frozen_outcome_and_cross_domain_boundaries(self):
        from .outcome_audit import frozen_outcome_names
        from .outcomes import canonical_outcome
        from .util import CODE
        expected=read(CODE/'outcome_expectations.json')
        self.assertEqual(set(frozen_outcome_names()),set(expected));self.assertEqual(len(expected),307)
        for name,identity in expected.items():
            with self.subTest(outcome=name):
                actual=canonical_outcome(name)
                self.assertEqual({k:actual[k] for k in identity},identity)
                self.assertEqual(descriptor({'outcome':name})['outcome_domain'],identity['outcome_domain'])
                # Supplying a contradictory declared domain cannot turn a
                # known scientific name into another outcome silently.
                wrong='SWC' if identity['outcome_domain']!='SWC' else 'Runoff'
                self.assertEqual(canonical_outcome(name,domain=wrong)['mapping_status'],'conflict')
        for token in ('WUE_ET','WP_irrigation','WP_irrigation_rain','WUE_biomass','transpiration_efficiency_grain','precipitation_use_efficiency_grain'):
            mapped=canonical_outcome(token)
            self.assertEqual(mapped['outcome_domain'],'WUE');self.assertEqual(mapped['efficiency_definition'],token)
        self.assertEqual(canonical_outcome('WUE','grain yield / evapotranspiration')['efficiency_definition'],'WUE_ET')
        self.assertNotEqual(canonical_outcome('volumetric')['outcome_metric'],canonical_outcome('profile_storage_mm')['outcome_metric'])
        self.assertNotEqual(canonical_outcome('Total SOC stock in s + c_M')['carbon_pool_label'],canonical_outcome('Total SOC stock in s + c_m')['carbon_pool_label'])
        for name in ('Ca-OC','Fe/Al-OC'):
            self.assertEqual(canonical_outcome(name)['carbon_pool'],'chemically_bound')

    def test_R2_02_mixed_page_uses_source_geometry(self):
        packet,inv=self.packet();self.assertTrue(packet['pages'][0]['native_text_present'])
        rows,result=self.run_readings(packet,inv)
        self.assertTrue(all(r['image_only_evidence'] for r in rows))
        self.assertTrue(all('R02' in r['flag_codes'] and 'H01' not in r['flag_codes'] and 'H12' not in r['flag_codes'] for r in rows))
        scope=result['ledger']['scope']
        self.assertEqual(scope['native_token_checkable'],0);self.assertEqual(scope['image_only_evidence_cells'],2)
        self.assertEqual(scope['image_only_evidence_sources'],1)
        self.assertEqual(scope['image_only_evidence_pages'],1)
        native,ninv=self.packet(False)
        nrows,_=self.run_readings(native,ninv,bad_native=True,name='bad_native')
        self.assertTrue(all(not r['image_only_evidence'] and 'H01' in r['flag_codes'] for r in nrows))
        source=inv['source_registry'][0];source['page_regions'][0]['bbox_normalized']=None
        fallback=prepare_source_views(packet,source,self.folder/'fallback')[0]
        self.assertFalse(fallback['source_scope_checked']);self.assertEqual(fallback['native_text_scope'],'page_fallback')
        self.assertFalse(fallback['image_only_evidence'])

    def test_R2_03_three_state_blind_verification(self):
        packet,inv=self.packet()
        for mode,expected in [('primary_only','not_verified'),('blind_only','not_verified'),('matched','agreed'),('disagreed','disagreed')]:
            with self.subTest(mode=mode):
                rows,_=self.run_readings(packet,inv,mode=mode,name=mode)
                self.assertTrue(all(r.get('independent_verification_status')==expected for r in rows))
                self.assertTrue(all(r['independent_verification_agreed']==(expected=='agreed') for r in rows))

    def test_R2_04_compact_inventory_ceiling_and_expansion(self):
        self.assertTrue(hasattr(schema,'COMPACT_INV'),'P1 still requires per-cell records')
        from .compact import compact_inventory, expand_inventory, size_profile
        packet,inv=self.packet()
        compact=compact_inventory(inv);schema.validate(compact,schema.COMPACT_INV)
        self.assertNotIn('grid',compact['source_registry'][0])
        expanded=expand_inventory(compact);schema.validate_inventory(expanded)
        self.assertEqual(expanded,inv)
        block=compact['source_registry'][0]['grid_blocks'][0]
        block['periods']*=2
        with self.assertRaises(ValueError):expand_inventory(compact)
        estimates=read(RUN/'cost_estimate.json')['papers']
        for est in sorted(estimates,key=lambda e:e['estimated_cell_count'],reverse=True)[:5]:
            with self.subTest(paper=est['paper_id']):
                profile=size_profile(est['estimated_cell_count'],est['pages'])
                schema.validate(profile['inventory'],schema.COMPACT_INV)
                expanded=expand_inventory(profile['inventory']);schema.validate_inventory(expanded)
                self.assertGreaterEqual(sum(s['expected_cell_count'] for s in expanded['source_registry']),est['estimated_cell_count'])
                self.assertGreater(profile['margin_tokens'],0)
                self.assertFalse(profile['output_saturation_risk'])

    def test_R2_04_incomplete_is_flagged_contained_without_retry(self):
        from .budget import Budget,StopController
        from .test_v6 import policy
        controller=StopController(self.folder);budget=Budget(self.folder,policy=policy())
        raw={'status':'incomplete','incomplete_details':{'reason':'max_output_tokens'},'id':'mock','usage':{'input_tokens':10,'output_tokens':100}}
        client=PaidTerra.__new__(PaidTerra)
        create=Mock(return_value=SimpleNamespace(output_text='',model_dump=lambda:raw))
        client.client=SimpleNamespace(responses=SimpleNamespace(input_tokens=SimpleNamespace(count=Mock(return_value=SimpleNamespace(input_tokens=10))),create=create))
        client.controller,client.budget,client.pid,client.folder,client.calls=controller,budget,'A',self.folder/'paper',[]
        with self.assertRaises(RuntimeError):client.call('inventory','offline',[],schema.INV,100)
        self.assertEqual(create.call_count,1);self.assertFalse(controller.event.is_set())
        failure=read(next((self.folder/'paper/requests').glob('*.failure.json')))
        self.assertTrue(failure.get('output_saturated'));self.assertEqual(failure['classification'],'paper_failure')

if __name__=='__main__':unittest.main(verbosity=2)
