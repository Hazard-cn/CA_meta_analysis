"""Behavioural regressions: scope clarity, model autonomy, and actual workflow."""
import copy
import json
from pathlib import Path

import pytest

from test_screening_v2 import prepared, FakeClient, answer, packet, pdf
import screening_v2 as app
from decisions import validate_decision, route
from extraction_bridge import accepted_rows, prepare_extraction
from sources import bounded_abstract, metadata


def assessed(stage='full_text', reason='E06'):
    p = packet(stage)
    sid = 'abstract' if stage == 'title_abstract' else 'p0001'
    p['sources'] = [{'source_id': sid, 'text': 'Measurements were restricted to solute transport in subsurface drains.'}]
    a = answer(stage, reason=reason)
    a.update(decision_basis='scope_synthesis', eligible_subcomparison='absent',
             scope_explanation='方法和全部结果仅为地下排水中的溶质，不是地表径流，没有本轮九类结局。')
    a['evidence'] = [{'source_id': sid, 'quote': '', 'location': 'Methods and results',
                      'role': 'decisive', 'supports_reason': True,
                      'support_explanation': '实际测量对象和结果范围清楚，排水管出流不是目标地表径流。'}]
    return a, p


@pytest.mark.parametrize('quote', ['', 'A sentence split across PDF columns.'])
def test_fulltext_scope_reason_can_exclude_without_literal_quote(quote):
    a, p = assessed()
    a['evidence'][0]['quote'] = quote
    result = validate_decision(a, p)
    assert result['decision'] == 'exclude'
    assert result['model_decision'] == 'exclude'
    assert result['model_assessment_accepted'] is True
    assert 'model_exclusion_kept_quote_audit_unresolved' in result['warning_flags']
    assert result['blocking_flags'] == []
    assert result['source_accuracy_verified'] is False and result['analysis_ready'] is False


@pytest.mark.parametrize('code,expected', [('TA10','TA10'),('unmapped_specific_reason','TA10')])
def test_model_can_explain_other_explicit_scope_mismatch(code, expected):
    a,p=assessed('title_abstract',code)
    a['decision_basis']='explicit_disqualifier'
    assert validate_decision(a,p)['primary_reason']==expected


@pytest.mark.parametrize('change', ['missing_source','unreadable_source','missing_scope_explanation','missing_evidence_explanation'])
def test_model_autonomy_does_not_invent_evidence(change):
    a,p=assessed()
    if change=='missing_source': a['evidence'][0]['source_id']='p9999'
    if change=='unreadable_source': p['sources'][0]['text_usable']=False
    if change=='missing_scope_explanation': a['scope_explanation']=''
    if change=='missing_evidence_explanation': a['evidence'][0]['support_explanation']=''
    assert validate_decision(a,p)['decision']=='uncertain'


def test_available_image_can_support_model_decision_without_claiming_text_match():
    a,p=assessed(reason='E13')
    a['decision_basis']='explicit_disqualifier'
    a['evidence'][0].update(source_id='image_p0001',location='首页会议论文集页眉',support_explanation='所给首页图片明确标注会议论文集。')
    p['sources']=[]
    p['images']=[{'source_id':'image_p0001'}]
    result=validate_decision(a,p)
    assert result['decision']=='exclude'
    assert result['evidence_audit_status']=='model_source_assessment_unverified'


def test_missing_pages_block_negative_scope_but_not_positive_topic_fact():
    a,p=assessed();p['complete']=False
    assert validate_decision(a,p)['decision']=='uncertain'
    a['primary_reason']='E15';a['decision_basis']='explicit_disqualifier'
    a['scope_explanation']='已读标题和方法明确为移植后的肝功能；缺失末页不影响医学主题判断。'
    p['sources'][0]['text']='This clinical study investigated liver function after bone marrow transplantation.'
    a['evidence'][0].update(location='Title and methods',support_explanation='研究对象与结局明确属于临床移植，与农业无关。')
    out=validate_decision(a,p)
    assert out['decision']=='exclude'
    assert 'explicit_disqualifier_despite_source_gap' in out['warning_flags']


@pytest.mark.parametrize('basis,subcomparison', [('insufficient_information','absent'),('scope_synthesis','unclear'),('scope_synthesis','present')])
def test_real_uncertainty_or_eligible_substudy_is_not_forced_to_exclude(basis,subcomparison):
    a,p=assessed();a.update(decision_basis=basis,eligible_subcomparison=subcomparison)
    assert validate_decision(a,p)['decision']=='uncertain'


@pytest.mark.parametrize('kind',['field_experiment','survey','mixed'])
def test_adoption_only_is_excluded_but_unstated_comparison_is_retained(kind):
    a,p=assessed('title_abstract','TA09')
    p['sources'][0]['text']='We surveyed farmers about their willingness to adopt no-till; no management outcomes were compared.'
    a.update(study_type=kind,decision_basis='explicit_disqualifier')
    a['scope_explanation']='摘要明确只调查采纳意愿，没有管理结果比较。'
    a['evidence'][0]['support_explanation']='自身研究是意愿调查，CA只是调查选项。'
    assert validate_decision(a,p)['decision']=='exclude'
    a['initial_assessment']['direct_comparison']='unclear'
    a['eligible_subcomparison']='unclear'
    assert validate_decision(a,p)['decision']=='uncertain'


def test_abstract_omitted_outcome_is_not_confirmed_absence():
    a,p=assessed('title_abstract','TA05')
    a['initial_assessment']['target_outcome_scope']='unclear'
    assert validate_decision(a,p)['decision']=='uncertain'


def test_journal_gate_does_not_need_complete_abstract_and_is_not_science_evidence():
    a,p=assessed('title_abstract','TA08');p['complete']=False
    p['sources'][0].update(source_id='publication_metadata',text='Conference proceedings, Agriculture for Life.')
    a['evidence'][0].update(source_id='publication_metadata',location='首页刊载类型',support_explanation='明确会议论文集。')
    a['decision_basis']='explicit_disqualifier'
    assert validate_decision(a,p)['decision']=='exclude'
    a['primary_reason']='TA05'
    assert validate_decision(a,p)['decision']=='uncertain'


def test_first_round_retains_unknown_without_constructing_fulltext(tmp_path,monkeypatch):
    folder=prepared(tmp_path,2)
    client=FakeClient(ta='uncertain')
    def forbidden(*args,**kwargs): raise AssertionError('First round must not read full text')
    monkeypatch.setattr(app,'fulltext',forbidden)
    summary=app.run(folder,1,client=client,through_stage='title_abstract')
    assert len(client.calls)==2 and all(s=='title_abstract' for _,s in client.calls)
    result=app.read(summary/'summary.json')
    assert result['statuses']=={'retained_initial_provisional':2}
    assert result['initial_screening_labels']=={'暂时保留':2}
    assert len(app.read(summary/'initial_retained.json')['records'])==2
    assert app.read(summary/'extraction_queue.json')['records']==[]
    assert accepted_rows(folder,app.read(folder/'run_manifest.json'))==([],[])
    with pytest.raises(ValueError,match='第一轮'): prepare_extraction(folder,tmp_path/'handoff')


def test_two_round_default_and_deliberate_resume_after_first_round(tmp_path):
    folder=prepared(tmp_path)
    client=FakeClient(ta='uncertain',ft='exclude')
    first=app.run(folder,1,client=client,through_stage='title_abstract')
    assert len(client.calls)==1
    second=app.run(folder,1,client=client)
    assert len(client.calls)==2 and client.calls[-1][1]=='full_text'
    final=app.read(second/'summary.json')
    assert final['statuses']=={'excluded_full_text':1}
    assert final['initial_screening_labels']=={'暂时保留':1}
    assert final['through_stage']=='full_text'
    assert app.read(first/'summary.json')['statuses']=={'retained_initial_provisional':1}
    app.run(folder,1,client=client)
    assert len(client.calls)==2


def test_abstract_exclusion_skips_fulltext_even_for_survey(tmp_path):
    folder=prepared(tmp_path)
    client=FakeClient(ta='exclude',kind='survey')
    summary=app.run(folder,1,client=client)
    assert len(client.calls)==1
    assert app.read(summary/'summary.json')['initial_screening_labels']=={'排除':1}


def test_bounded_abstract_never_fills_with_unbounded_body():
    value,problem=bounded_abstract('Title\nAbstract\nCT was compared to NT.\nIntroduction\nUnrelated body text.')
    assert value=='CT was compared to NT.' and not problem
    value,problem=bounded_abstract('Title\nAbstract\nCT was compared to NT.\nUnrecognised body heading\nBody results.')
    assert value=='' and problem=='abstract_end_not_confirmed'


def test_metadata_records_boundary_and_publication_purpose(tmp_path):
    p=tmp_path/'paper.pdf';pdf(p)
    result=metadata({'paper_id':'S001','pdf_path':str(p)})
    assert result['abstract_boundary_confirmed'] is True
    abstract=next(s for s in result['sources'] if s['source_id']=='abstract')
    assert 'We studied field soils' not in abstract['text']
    publication=next(s for s in result['sources'] if s['source_id']=='publication_metadata')
    assert publication['allowed_use']=='publication_type_only'


def test_model_choice_survives_end_to_end_summary_with_warning(tmp_path):
    folder=prepared(tmp_path)
    class ScopeClient(FakeClient):
        def complete(self,system,content):
            raw,audit=super().complete(system,content)
            obj=json.loads(raw)
            if obj['stage']=='full_text':
                obj.update(decision='exclude',primary_reason='E06',decision_basis='scope_synthesis',
                    eligible_subcomparison='absent',scope_explanation='已检查方法与结果，所有实测指标均在本轮范围外。')
                obj['evidence'][0].update(quote='',location='方法和结果',support_explanation='只报告范围外结局。')
            return json.dumps(obj),audit
    summary=app.run(folder,1,client=ScopeClient())
    out=app.read(summary/'summary.json')
    assert out['statuses']=={'excluded_full_text':1}
    assert out['exclusions_with_unresolved_quote_audit']==1
    assert out['source_accuracy_verified'] is False
