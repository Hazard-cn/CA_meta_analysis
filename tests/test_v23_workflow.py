import copy
import json
import threading
import fitz
import pytest
from test_screening_v2 import answer, packet, prepared, FakeClient
from test_v22_workflow import assessed
import screening_v2 as app
from decisions import validate_decision
from deepseek_client import make_payload
from sources import metadata, request_content


@pytest.mark.parametrize('stage,reason', [('title_abstract','TA08'), ('full_text','E13')])
@pytest.mark.parametrize('subcomparison', ['present', 'unclear'])
def test_publication_exclusion_is_terminal_despite_scientific_comparison(stage, reason, subcomparison):
    a,p=assessed(stage,reason)
    a.update(decision_basis='explicit_disqualifier',eligible_subcomparison=subcomparison)
    a.pop('initial_assessment',None)
    assert validate_decision(a,p)['decision']=='exclude'


def test_supplied_same_page_image_rescues_unreadable_text_reference():
    a,p=assessed(reason='E15')
    p['sources'][0].update(source_id='p0001',physical_page=1,text_usable=False)
    p['images']=[{'source_id':'image_p0001','physical_page':1}]
    a['evidence'][0]['source_id']='p0001'
    out=validate_decision(a,p)
    assert out['decision']=='exclude'
    assert not out['evidence'][0]['text_location_verified']
    p['images'][0]['physical_page']=2
    assert validate_decision(a,p)['decision']=='uncertain'


def test_compact_json_preserves_decision_with_one_explanation():
    a,p=assessed()
    a['schema']='compact-v23'
    a.pop('scope_explanation')
    for e in a['evidence']:
        for k in ['role','supports_reason','support_explanation']: e.pop(k)
    d=validate_decision(a,p)
    assert d['decision']=='exclude'
    assert d['scope_explanation']==d['rationale']
    assert not d['analysis_ready']


def test_abstract_column_excludes_adjacent_publication_history(tmp_path):
    path=tmp_path/'two_columns.pdf'
    with fitz.open() as doc:
        page=doc.new_page()
        page.insert_text((40,40),'Physical properties under long-term tillage',fontsize=18)
        page.insert_text((220,90),'a b s t r a c t',fontsize=10)
        page.insert_text((40,90),'Article info',fontsize=10)
        page.insert_text((40,115),'Article history:\nReceived 1 January 2010\nAccepted 2 January 2010',fontsize=9)
        page.insert_text((40,160),'Keywords:\nsoil carbon',fontsize=9)
        page.insert_textbox(fitz.Rect(220,110,550,210),
            'A field trial compared conventional tillage and no-tillage. Soil organic carbon and crop yield '
            'were measured after ten years. These measurements represent the field management treatments.',fontsize=10)
        page.insert_text((40,240),'1. Introduction',fontsize=11)
        page.insert_text((40,270),'Body text must not become part of the abstract.',fontsize=11)
        doc.save(path)
    p=metadata({'paper_id':'S001','pdf_path':str(path)})
    a=next(s['text'] for s in p['sources'] if s['source_id']=='abstract')
    assert 'Soil organic carbon' in a
    assert 'Received' not in a and 'Body text' not in a
    assert p['abstract_location']['method']=='heading_column_end_marker'


def test_pipeline_starts_fulltext_before_later_abstract_finishes(tmp_path):
    folder=prepared(tmp_path,4)
    ids=[r['paper_id'] for r in app.read(folder/'run_manifest.json')['papers']]
    fulltext_started=threading.Event()
    class Synchronised(FakeClient):
        def complete(self,system,content):
            p=json.loads(content[0]['text'])
            if p['paper_id']==ids[2] and p['stage']=='title_abstract':
                assert fulltext_started.wait(5), 'Full-text waited for all abstracts'
            if p['stage']=='full_text': fulltext_started.set()
            return super().complete(system,content)
    c=Synchronised(); app.run(folder,3,client=c)
    assert len(c.calls)==8 and fulltext_started.is_set()


def test_initial_exclusion_never_opens_fulltext(tmp_path,monkeypatch):
    folder=prepared(tmp_path,3)
    def forbidden(*a,**k): raise AssertionError('Excluded paper read fulltext')
    monkeypatch.setattr(app,'fulltext',forbidden)
    c=FakeClient(ta='exclude');app.run(folder,3,client=c)
    assert len(c.calls)==3


@pytest.mark.parametrize('effort',['high','max'])
def test_actual_effort_and_partition_sent_to_provider(effort):
    c=app.read(app.PACKAGE/'config.json')
    c['provider'].update(reasoning_effort=effort,cache_partition='benchmark-'+effort)
    p=make_payload(c,'fixed rules',[])
    assert p['reasoning_effort']==effort and p['user_id']=='benchmark-'+effort


def test_request_omits_audit_noise_but_keeps_coverage_limitations():
    p=packet();p['page_coverage']=[{'huge':'diagnostic'}]
    p['limitations']=['image_limit_page_20'];p['complete']=False
    p['sources'][0]['text_quality']={'diagnostic':'not needed'}
    q=json.loads(request_content(p)[0]['text'])
    assert 'page_coverage' not in q and 'text_quality' not in q['sources'][0]
    assert q['limitations']==p['limitations'] and q['complete'] is False


def test_unlocated_abstract_cannot_support_scientific_exclusion():
    a,p=assessed('title_abstract','TA01')
    p['abstract_boundary_confirmed']=False
    assert validate_decision(a,p)['decision']=='uncertain'
