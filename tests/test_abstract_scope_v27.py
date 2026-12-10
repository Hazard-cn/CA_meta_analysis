import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from abstract_scope import AbstractScopeError, DRAFT_FAMILIES, NoAbstractTargets, get_paper_scope, load_abstract_manifest, sha256, verify_prepared_abstract, validate_abstract_output
from prepare_teacher_batch import prepare_teacher_batch


class AbstractScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.evidence = self.root / 'review'
        self.evidence.mkdir()
        self.pdf = self.root / 'A9999.pdf'
        self.pdf.write_bytes(b'fixture source')
        (self.evidence/'raw.txt').write_text('Grain yield was measured.',encoding='utf-8')
        (self.evidence/'text.txt').write_text('Grain yield was measured.',encoding='utf-8')
        (self.evidence/'page.png').write_bytes(b'fixture visual evidence')
        self.paper = {'paper_id':'A9999','source_pdf':str(self.pdf),'source_pdf_sha256':sha256(self.pdf), 'review_status':'reviewed','reviewer':'test-reader','review_method':'visual page inspection','abstract_boundary':'Abstract body only','include_observational':True,'analysis_ready':False,'source_accuracy_verified':False,'raw_text_file':'raw.txt','raw_text_sha256':sha256(self.evidence/'raw.txt'),'reviewed_text_file':'text.txt','reviewed_text_sha256':sha256(self.evidence/'text.txt'),'physical_pages':[1],'evidence':[{'physical_page':1,'bbox_pdf_points':[0,0,10,10],'page_image':'page.png','page_image_sha256':sha256(self.evidence/'page.png'),'abstract_crop':'page.png','abstract_crop_sha256':sha256(self.evidence/'page.png')}],'confirmed_families':['Yield'],'pending_families':[],'outcome_families':['Yield'],'targets':[{'family':'Yield','source_term':'Grain yield','role':'result','definition_status':'confirmed','notes':'harvested yield'}],'non_target_or_context_terms':[],'notes':'scope review only'}
        self.manifest = {'format':'ca_abstract_scope_1','expected_paper_ids':['A9999'],'draft_families':list(DRAFT_FAMILIES),'runoff_testing':False,'review_status':'reviewed','include_observational':True,'papers':[self.paper]}
        self.path = self.evidence/'manifest.json'
        self.save()

    def tearDown(self): self.temp.cleanup()
    def save(self): self.path.write_text(json.dumps(self.manifest),encoding='utf-8')
    def load(self): return load_abstract_manifest(self.path,expected_paper_ids=['A9999'])
    def reject(self):
        self.save()
        with self.assertRaises(AbstractScopeError): self.load()

    def test_reviewed_scope(self):
        m=self.load(); self.assertEqual(get_paper_scope(m,'A9999')['outcome_families'],['Yield'])

    def test_default_requires_full_fifteen(self):
        with self.assertRaises(AbstractScopeError):load_abstract_manifest(self.path)

    def test_unreviewed_manifest_rejected(self):
        self.manifest['review_status']='pending'; self.reject()

    def test_unreviewed_paper_rejected(self):
        self.paper['review_status']='pending'; self.reject()

    def test_missing_paper_rejected(self):
        self.manifest['papers']=[]; self.reject()

    def test_duplicate_paper_rejected(self):
        self.manifest['papers'].append(copy.deepcopy(self.paper)); self.reject()

    def test_changed_pdf_rejected(self):
        self.pdf.write_bytes(b'changed'); self.reject()

    def test_changed_abstract_rejected(self):
        (self.evidence/'text.txt').write_text('changed',encoding='utf-8');self.reject()

    def test_changed_visual_rejected(self):
        (self.evidence/'page.png').write_bytes(b'changed');self.reject()

    def test_uncovered_continuation_page_rejected(self):
        self.paper['physical_pages']=[1,2];self.reject()

    def test_evidence_escape_rejected(self):
        self.paper['raw_text_file']='../A9999.pdf'; self.paper['raw_text_sha256']=sha256(self.pdf);self.reject()

    def test_background_cannot_activate(self):
        self.paper['targets'][0]['role']='background_only';self.reject()

    def test_keyword_not_in_abstract_cannot_activate(self):
        self.paper['targets'][0]['source_term']='Soil organic carbon';self.reject()

    def test_pending_does_not_grant_definition_acceptance(self):
        self.paper['targets'][0]['definition_status']='pending_definition'; self.paper['confirmed_families']=[];self.paper['pending_families']=['Yield'];self.save()
        result=get_paper_scope(self.load(),'A9999')
        self.assertEqual(result['pending_families'],['Yield']);self.assertFalse(result['analysis_ready'])

    def test_runoff_not_enabled(self):
        self.paper['outcome_families'].append('Runoff');self.reject()

    def test_observational_retention_required(self):
        self.paper['include_observational']=False;self.reject()

    def test_abstract_cannot_grant_readiness(self):
        self.paper['analysis_ready']=True;self.reject()

    def test_actual_pdf_map_verified(self):
        other=self.root/'other.pdf';other.write_bytes(b'wrong source')
        with self.assertRaises(AbstractScopeError):load_abstract_manifest(self.path,expected_paper_ids=['A9999'],pdf_paths={'A9999':other})

    def test_missing_requested_scope_no_fallback(self):
        with self.assertRaises(AbstractScopeError):get_paper_scope(self.load(),'A0000')

    def test_mutated_manifest_after_load_rejected(self):
        m=self.load();self.path.write_text('{}',encoding='utf-8')
        with self.assertRaises(AbstractScopeError):get_paper_scope(m,'A9999')

    def test_empty_reviewed_scope_never_calls_runner(self):
        self.paper['targets']=[];self.paper['confirmed_families']=[];self.paper['outcome_families']=[];self.save()
        with self.assertRaises(NoAbstractTargets):get_paper_scope(self.load(),'A9999')
        calls=[]
        record=prepare_teacher_batch(self.path,self.root/'prepared',expected_paper_ids=['A9999'],prepare_fn=lambda *a,**kw:calls.append(kw))
        self.assertEqual(calls,[]);self.assertEqual(record['papers'][0]['status'],'screened_no_abstract_targets')

    def test_existing_output_never_overwritten(self):
        output=self.root/'prepared';output.mkdir();(output/'sentinel').write_text('keep')
        with self.assertRaises(FileExistsError):prepare_teacher_batch(self.path,output,expected_paper_ids=['A9999'])
        self.assertEqual((output/'sentinel').read_text(),'keep')

    def test_prepare_passes_exact_scope_and_refreshes_task_hashes(self):
        calls=[]
        def fake_prepare(pdf_dir,output_dir,**kwargs):
            calls.append(kwargs);folder=Path(output_dir)/'A9999';folder.mkdir(parents=True)
            (folder/'task_paths.json').write_text('{}',encoding='utf-8')
            (folder/'task_prompt.md').write_text('base prompt',encoding='utf-8')
            (Path(output_dir)/'batch_preparation.json').write_text(json.dumps({'papers':[{'paper_id':'A9999','pdf_sha256':sha256(self.pdf)}]}),encoding='utf-8')
        output=self.root/'prepared'
        record=prepare_teacher_batch(self.path,output,expected_paper_ids=['A9999'],prepare_fn=fake_prepare)
        self.assertTrue(calls[0]['include_observational']);self.assertEqual(calls[0]['outcome_scope'],['Yield'])
        folder=Path(record['papers'][0]['folder']);batch=json.loads((folder.parent/'batch_preparation.json').read_text())
        self.assertEqual(batch['papers'][0]['task_paths_sha256'],sha256(folder/'task_paths.json'))
        self.assertEqual(batch['papers'][0]['task_prompt_sha256'],sha256(folder/'task_prompt.md'))
        self.assertFalse(record['analysis_ready'])

    def real_prepared(self):
        import fitz
        source=self.root/'inputs';source.mkdir();self.pdf=source/'A9999.pdf'
        doc=fitz.open();page=doc.new_page();page.insert_text((72,72),'Abstract. Grain yield was measured.');doc.save(self.pdf);doc.close()
        self.paper['source_pdf']=str(self.pdf);self.paper['source_pdf_sha256']=sha256(self.pdf);self.save()
        result=prepare_teacher_batch(self.path,self.root/'prepared',expected_paper_ids=['A9999'],dpi=72)
        folder=Path(result['papers'][0]['folder'])
        record=json.loads((folder.parent/'batch_preparation.json').read_text(encoding='utf-8'))['papers'][0]
        return record,folder

    def test_real_prepared_abstract_end_to_end(self):
        record,folder=self.real_prepared()
        self.assertTrue(verify_prepared_abstract(record,folder)['active'])

    def test_real_prepared_changed_decision_rejected(self):
        record,folder=self.real_prepared();path=folder/'abstract_scope_decision.json'
        decision=json.loads(path.read_text(encoding='utf-8'));decision['pending_families']=['SOC'];path.write_text(json.dumps(decision),encoding='utf-8')
        with self.assertRaises(AbstractScopeError):verify_prepared_abstract(record,folder)

    def test_real_prepared_changed_frozen_asset_rejected(self):
        record,folder=self.real_prepared()
        (folder.parent.parent/'abstract_evidence'/'page.png').write_bytes(b'changed')
        with self.assertRaises(AbstractScopeError):verify_prepared_abstract(record,folder)

    def test_real_prepared_changed_manifest_rejected(self):
        record,folder=self.real_prepared()
        (folder.parent.parent/'abstract_evidence'/'abstract_scope_manifest.json').write_text('{}',encoding='utf-8')
        with self.assertRaises(AbstractScopeError):verify_prepared_abstract(record,folder)

    def test_real_prepared_contract_downgrade_rejected(self):
        record,folder=self.real_prepared();record.pop('abstract_scope_contract_version')
        with self.assertRaises(AbstractScopeError):verify_prepared_abstract(record,folder)

    def test_real_prepared_scope_mismatch_rejected_even_after_rehash(self):
        record,folder=self.real_prepared();path=folder/'scope_manifest.json'
        scope=json.loads(path.read_text(encoding='utf-8'));scope['outcome_families']=['SOC'];path.write_text(json.dumps(scope),encoding='utf-8')
        record['scope_manifest_sha256']=sha256(path)
        with self.assertRaises(AbstractScopeError):verify_prepared_abstract(record,folder)

    def complete_output(self, pending=False):
        # A complete legacy output is the control. Attach an independently
        # frozen abstract contract without opting into unrelated newer gates.
        from test_validation import complete_fixture, modify
        folder=complete_fixture(self.root/'batch')
        if pending:
            self.paper['targets'][0]['definition_status']='pending_definition'
            self.paper['confirmed_families']=[];self.paper['pending_families']=['Yield'];self.save()
        decision=get_paper_scope(self.load(),'A9999')
        decision['frozen_abstract_manifest']=str(self.path)
        (folder/'abstract_scope_decision.json').write_text(json.dumps(decision),encoding='utf-8')
        scope={'format':'ca_outcome_scope_1','mode':'listed','outcome_families':['Yield'],
               'include_observational':True,'result_basis':'current_observed',
               'source_accuracy_verified':False,'analysis_ready':False}
        (folder/'scope_manifest.json').write_text(json.dumps(scope),encoding='utf-8')
        digest=sha256(folder/'abstract_scope_decision.json')
        task={'abstract_scope_decision_read_only':str(folder/'abstract_scope_decision.json'),
              'abstract_scope_decision_sha256':digest,'outcome_scope':scope}
        (folder/'task_paths.json').write_text(json.dumps(task),encoding='utf-8')
        record={'paper_id':'A9999','include_observational':True,'pdf_sha256':sha256(self.pdf),
                'abstract_scope_contract_version':'1','abstract_scope_decision_sha256':digest,
                'abstract_scope_manifest_sha256':sha256(self.path),'abstract_scope_expected_paper_ids':['A9999']}
        (folder.parent/'batch_preparation.json').write_text(json.dumps({'papers':[record]}),encoding='utf-8')
        review=json.loads((folder/'paper_review.json').read_text(encoding='utf-8'))
        review['include_observational']=True
        (folder/'paper_review.json').write_text(json.dumps(review),encoding='utf-8')
        modify(folder,'papers','source_pdf_sha256',sha256(self.pdf))
        render=json.loads((folder/'source/render_manifest.json').read_text(encoding='utf-8'))
        render['pdf_sha256']=sha256(self.pdf)
        (folder/'source/render_manifest.json').write_text(json.dumps(render),encoding='utf-8')
        return folder

    def test_confirmed_abstract_does_not_block_otherwise_complete_output(self):
        from validate_extraction import validate_paper
        report=validate_paper(self.complete_output())
        self.assertEqual(report['errors'],[])
        self.assertEqual(report['blockers'],[])
        self.assertTrue(report['extraction_complete'])
        self.assertFalse(report['analysis_ready'])

    def test_pending_definition_blocks_even_when_output_claims_confirmed(self):
        from validate_extraction import validate_paper
        folder=self.complete_output(pending=True)
        # Fixture already claims a valid ontology ID and reviewed definition.
        report=validate_paper(folder)
        self.assertEqual(report['errors'],[])
        self.assertEqual(len(report['blockers']),1)
        self.assertIn('pending_definition',report['blockers'][0])
        self.assertFalse(report['extraction_complete'])

    def test_output_cannot_strip_decision(self):
        folder=self.complete_output(pending=True)
        (folder/'abstract_scope_decision.json').unlink()
        self.assertTrue(validate_abstract_output(folder)['errors'])

    def test_output_cannot_strip_preparation(self):
        folder=self.complete_output(pending=True)
        (folder.parent/'batch_preparation.json').unlink()
        self.assertTrue(validate_abstract_output(folder)['errors'])

    def test_output_cannot_promote_pending_by_rehashing_only_decision(self):
        folder=self.complete_output(pending=True)
        decision_path=folder/'abstract_scope_decision.json'
        decision=json.loads(decision_path.read_text(encoding='utf-8'));decision['pending_families']=[]
        decision_path.write_text(json.dumps(decision),encoding='utf-8')
        task_path=folder/'task_paths.json';task=json.loads(task_path.read_text(encoding='utf-8'))
        task['abstract_scope_decision_sha256']=sha256(decision_path);task_path.write_text(json.dumps(task),encoding='utf-8')
        batch_path=folder.parent/'batch_preparation.json';batch=json.loads(batch_path.read_text(encoding='utf-8'))
        batch['papers'][0]['abstract_scope_decision_sha256']=sha256(decision_path);batch_path.write_text(json.dumps(batch),encoding='utf-8')
        report=validate_abstract_output(folder)
        self.assertTrue(any('pending_families' in e for e in report['errors']))

    def test_teacher_batch_signal_rejects_stripped_local_contract(self):
        folder=self.complete_output(pending=True)
        (folder/'abstract_scope_decision.json').unlink()
        (folder/'task_paths.json').write_text('{}',encoding='utf-8')
        (folder.parent/'batch_preparation.json').write_text(json.dumps({'papers':[{'paper_id':'A9999'}]}),encoding='utf-8')
        (folder.parent.parent/'teacher_batch_preparation.json').write_text('{}',encoding='utf-8')
        self.assertTrue(validate_abstract_output(folder)['errors'])

    def test_legacy_without_abstract_contract_is_unchanged(self):
        from test_validation import complete_fixture
        result=validate_abstract_output(complete_fixture(self.root/'legacy'))
        self.assertFalse(result['active']);self.assertEqual(result['errors'],[]);self.assertEqual(result['blockers'],[])


if __name__=='__main__':unittest.main()
