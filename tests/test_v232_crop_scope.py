import json
import pytest
from test_screening_v2 import prepared, FakeClient
from test_v22_workflow import assessed
from decisions import validate_decision
from reasons import stage_instruction
import screening_v2 as app


def crop_case(stage='title_abstract', status='out_of_scope'):
    a,p=assessed(stage,'TA11' if stage=='title_abstract' else 'E21')
    a.update(decision_basis='explicit_disqualifier',eligible_subcomparison='absent')
    a['initial_assessment']['direct_comparison']='present'
    a['crop_assessment']={'status':status,'crops':['sugar beet'],'basis':'实际只研究甜菜，非RR目标作物'}
    p['sources'][0]['text']='Sugar beet was grown under conventional tillage and no tillage.'
    return a,p


@pytest.mark.parametrize('code',['TA05','E06','TA10'])
def test_abstract_outcome_only_exclusion_must_reach_fulltext(code):
    a,p=assessed('title_abstract',code)
    a['initial_assessment']['direct_comparison']='present'
    a['initial_assessment']['target_outcome_scope']='clearly_outside'
    out=validate_decision(a,p)
    assert out['decision']=='uncertain' and not out['potential_expansion']
    assert out['model_decision']=='exclude'


@pytest.mark.parametrize('stage',['title_abstract','full_text'])
def test_confirmed_outside_crop_exclusion_accepted(stage):
    a,p=crop_case(stage)
    result=validate_decision(a,p)
    assert result['decision']=='exclude'
    assert result['primary_reason']==('TA11' if stage=='title_abstract' else 'E21')
    assert not result['potential_expansion']


@pytest.mark.parametrize('status',['target_present','mixed_with_target','unclear','not_applicable'])
@pytest.mark.parametrize('stage',['title_abstract','full_text'])
def test_unclear_or_target_crops_cannot_be_excluded_by_crop_code(status,stage):
    a,p=crop_case(stage,status)
    result=validate_decision(a,p)
    assert result['decision']=='uncertain'
    assert 'crop_exclusion_not_confirmed_outside' in result['blocking_flags']


def test_fulltext_can_synthesize_confirmed_outside_crop():
    a,p=crop_case('full_text');a['decision_basis']='scope_synthesis'
    assert validate_decision(a,p)['decision']=='exclude'


def test_publication_metadata_cannot_prove_crop_exclusion():
    a,p=crop_case();p['sources'][0]['source_id']='publication_metadata'
    a['evidence'][0]['source_id']='publication_metadata'
    assert validate_decision(a,p)['decision']=='uncertain'


@pytest.mark.parametrize('status',['unclear','out_of_scope','not_applicable'])
def test_fulltext_retention_needs_target_crop_identity(status):
    a,p=crop_case('full_text',status)
    a.update(decision='include',primary_reason='')
    assert validate_decision(a,p)['decision']=='uncertain'


def test_initial_outcome_rejection_reaches_fulltext_without_reusing_old_result(tmp_path):
    folder=prepared(tmp_path)
    class Client(FakeClient):
        def complete(self,system,content):
            raw,audit=super().complete(system,content)
            a=json.loads(raw)
            a.update(schema='compact-v23',decision_basis='scope_synthesis',eligible_subcomparison='absent')
            a['initial_assessment']={'direct_comparison':'present','target_outcome_scope':'clearly_outside'}
            if a['stage']=='title_abstract':a.update(decision='exclude',primary_reason='TA05')
            else:a.update(decision='exclude',primary_reason='E06')
            return json.dumps(a),audit
    client=Client();summary=app.run(folder,workers=1,client=client)
    assert [s for _,s in client.calls]==['title_abstract','full_text']
    assert app.read(summary/'summary.json')['statuses']=={'excluded_full_text':1}


def test_stage_instructions_omit_ta05_as_allowed_exclusion():
    assert 'TA11：' in stage_instruction('title_abstract')
    assert 'TA05：' not in stage_instruction('title_abstract')
    assert 'E21：' in stage_instruction('full_text')
