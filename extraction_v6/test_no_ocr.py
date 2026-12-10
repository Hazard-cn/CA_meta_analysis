"""Owner continuation: original-PDF-only recognition input boundary."""
import builtins
import io
import json
import os
import tempfile
import unittest
from contextlib import contextmanager, ExitStack
from pathlib import Path
from unittest.mock import patch
import fitz
from .util import RUN, BENCHMARK, read, write
from .offline import network_denied

@contextmanager
def deny_ocr_reads():
    reads=[]
    def inspect(path):
        if not isinstance(path,(str,os.PathLike)):return
        name=str(path).replace('\\','/').lower()
        if any(x in name for x in ('/figures_tables/','/page_001_ocr.txt','/production_extraction/common.py')) or name.endswith('targets.json') or ('ocr' in Path(name).name and name.endswith('.txt')):
            raise AssertionError('Forbidden OCR/archive input access: '+str(path))
        reads.append(str(path))
    old_open=builtins.open;old_io=io.open;old_os=os.open;old_fitz=fitz.open
    def opened(path,mode='r',*a,**kw):
        if 'r' in mode or '+' in mode:inspect(path)
        return old_open(path,mode,*a,**kw)
    def io_opened(path,mode='r',*a,**kw):
        if 'r' in mode or '+' in mode:inspect(path)
        return old_io(path,mode,*a,**kw)
    def os_opened(path,flags,*a,**kw):
        if not flags & os.O_WRONLY:inspect(path)
        return old_os(path,flags,*a,**kw)
    def pdf_opened(filename=None,*a,**kw):
        if filename:inspect(filename)
        return old_fitz(filename,*a,**kw)
    with patch('builtins.open',opened),patch('io.open',io_opened),patch('os.open',os_opened),patch('fitz.open',pdf_opened):
        yield reads

class NoOCRTests(unittest.TestCase):
    def setUp(self):
        (RUN/'no_ocr').mkdir(exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=RUN/'no_ocr');self.folder=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()

    def test_no_ocr_path_or_text_read_on_extraction_path(self):
        from .packet import build_packet,full_text
        from .pipeline import paper_pipeline
        from .fixtures import responder
        from .transport import MockTerra
        from .prepare import estimate
        paper=read(BENCHMARK/'selection.json')['papers'][0]
        with network_denied() as attempts,deny_ocr_reads() as accessed:
            packet,inputs=build_packet(paper,self.folder/'packet')
            # Old fallback fields are ignored even in a deliberately hostile
            # in-memory packet; production packets contain none of them.
            packet['pages'][0]['body_ocr_path']=str(self.folder/'page_001_ocr.txt')
            full_text(packet)
            packet['pages'][0].pop('body_ocr_path')
            transport=MockTerra(responder(packet))
            result=paper_pipeline(packet,transport,self.folder/'paper')
            estimate(packet)
        self.assertFalse(attempts);self.assertEqual(result['observations'],4)
        self.assertEqual(Path(packet['pdf_path']),Path(paper['pdf_path']))
        self.assertFalse(packet.get('regions'))
        self.assertTrue(all(p['dpi']>=220 for p in packet['pages']))
        self.assertFalse(any('OCR FALLBACK' in str(m) for m in transport.messages))
        self.assertFalse(any(Path(p).name=='targets.json' for p in inputs))
        context=json.loads(transport.messages[0]['messages'][0]['content'][0]['text'])
        self.assertNotIn('regions',context)
        self.assertNotIn('source_registry',context)
        self.assertTrue(accessed)

    def make_packet(self,image_only=False,pages=1):
        from .packet import build_packet
        from .util import sha256
        doc=fitz.open()
        for number in range(pages):
            page=doc.new_page(width=600,height=800)
            text='MOCK a MOCK b MOCK mean MOCK value 6.0 SD 0.5 MOCK value 5.0 SD 0.5'
            if image_only:
                sample=fitz.open();sample.new_page(width=600,height=800).insert_text((100,200),text,fontsize=8)
                page.insert_image(page.rect,stream=sample[0].get_pixmap().tobytes('png'));sample.close()
            else:page.insert_text((180,200),text,fontsize=6)
        pdf=self.folder/'original.pdf';doc.save(pdf);doc.close()
        return build_packet({'paper_id':'SYNTH','pdf_path':str(pdf),'pdf_sha256':sha256(pdf)},self.folder/'packet')[0]

    def test_padded_model_crop_keeps_full_page_and_falls_back_on_cut(self):
        from .packet import prepare_source_views,view_images
        from .fixtures import inventory
        packet=self.make_packet();source=inventory(packet)['source_registry'][0]
        source['page_regions'][0].update(bbox_normalized=[.28,.20,.80,.35],source_complete=True)
        view=prepare_source_views(packet,source,self.folder)[0]
        self.assertFalse(view['full_page_fallback'])
        self.assertLess(view['bbox_points'][0],.28*600)
        self.assertGreater(view['bbox_points'][2],.80*600)
        self.assertEqual(len(view_images([view])),2)
        self.assertIn(packet['pages'][0]['image_path'],view_images([view]))
        for box,complete,reason in [([0,0,.8,.4],True,'padded_box_reaches_page_edge'),
                                   ([.28,.20,.80,.35],False,'model_box_incomplete'),
                                   ([.28,.20,.40,.35],True,'padded_box_cuts_native_block')]:
            with self.subTest(reason=reason):
                source['page_regions'][0].update(bbox_normalized=box,source_complete=complete)
                view=prepare_source_views(packet,source,self.folder)[0]
                self.assertTrue(view['full_page_fallback']);self.assertEqual(view['fallback_reason'],reason)
                self.assertEqual(view_images([view]),[packet['pages'][0]['image_path']])

    def test_multi_page_source_sends_each_page_and_binds_native_evidence(self):
        import copy
        from .pipeline import paper_pipeline
        from .fixtures import inventory,blind_inventory,value
        from .transport import MockTerra
        packet=self.make_packet(pages=2);inv=inventory(packet);inv['source_registry']=inv['source_registry'][:1]
        source=inv['source_registry'][0]
        source['page_regions'].append({'physical_page':2,'bbox_normalized':None,'source_complete':False})
        def answer(phase,messages):
            if phase in ('inventory','inventory_reconcile'):return copy.deepcopy(inv)
            if phase=='inventory_blind':return blind_inventory(inv)
            payload=json.loads(messages[0]['content'][0]['text'])
            cells=[value(g,payload['source']) for g in payload['grid']]
            for c in cells:c['physical_page']=2
            return {'cells':cells}
        transport=MockTerra(answer)
        paper_pipeline(packet,transport,self.folder/'paper')
        for call in transport.messages:
            if call['phase'].startswith(('extract_','verify_')):
                self.assertEqual(sum(c['type']=='input_image' for c in call['messages'][0]['content']),2)
                payload=json.loads(call['messages'][0]['content'][0]['text'])
                self.assertEqual([p['physical_page'] for p in payload['page_native_text']],[1,2])
        rows=read(self.folder/'paper/core_tables.json')['observations']
        self.assertTrue(all(r['physical_page']==2 and r['provenance'][0]['physical_page']==2 for r in rows))
        self.assertTrue(all(r['provenance'][0]['quote_match'] for r in rows))
        self.assertTrue(all('H12' not in r['flag_codes'] for r in rows))

    def test_image_only_evidence_is_flagged_and_reported_separately(self):
        from .pipeline import paper_pipeline
        from .fixtures import responder
        from .transport import MockTerra
        from .packet import prepare_source_views
        from .score_dev30 import run_score
        packet=self.make_packet(image_only=True);normal=responder(packet)
        def answer(phase,messages):
            result=normal(phase,messages)
            for c in result.get('cells',[]):c.update(quote='',visual_locator='page 1, mock data row '+c['cell_id'])
            return result
        result=paper_pipeline(packet,MockTerra(answer),self.folder/'run/papers/SYNTH')
        rows=read(self.folder/'run/papers/SYNTH/core_tables.json')['observations']
        self.assertTrue(all(r['image_only_evidence'] and not r['provenance'][0]['quote_match'] for r in rows))
        self.assertTrue(all('R02' in r['flag_codes'] for r in rows))
        self.assertEqual(result['ledger']['scope']['image_only_evidence_cells'],4)
        self.assertEqual(result['ledger']['scope']['native_token_checkable'],0)
        score=run_score(self.folder/'run')
        self.assertEqual(score['evidence_mode']['image_only_evidence_cells'],4)
        self.assertIn('Image-only evidence: 4 cells',(self.folder/'run/PILOT_REPORT.md').read_text('utf8'))

    def test_native_quote_and_number_stay_bound_to_actual_page(self):
        from .checks import check_cell
        from .fixtures import inventory,value
        packet=self.make_packet(pages=2);source=inventory(packet)['source_registry'][0];grid=source['grid'][0]
        source['page_regions'].append({'physical_page':2,'bbox_normalized':None,'source_complete':False})
        cell=value(grid,source);cell['physical_page']=2
        errors,_=check_cell(grid,cell,source,'Different native page text has no correct numeric content','')
        self.assertIn('H01',{e['code'] for e in errors})
        self.assertNotIn('H12',{e['code'] for e in errors if e['detail']=='Source page mismatch'})

    def test_old_packet_contract_is_rejected_before_any_model_call(self):
        from .pipeline import paper_pipeline
        from .transport import MockTerra
        from .fixtures import responder
        packet=self.make_packet();packet['regions']=[{'region_id':'old'}]
        transport=MockTerra(responder(packet))
        with self.assertRaises(ValueError):paper_pipeline(packet,transport,self.folder/'paper')
        self.assertEqual(transport.messages,[])

if __name__=='__main__':unittest.main(verbosity=2)
