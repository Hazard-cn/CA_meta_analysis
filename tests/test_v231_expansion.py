"""Expansion flags remain separate from actual eligibility and extraction routes."""
import copy
import csv
import json

import pytest
from test_screening_v2 import prepared, FakeClient, answer, packet
from test_v22_workflow import assessed
import screening_v2 as app
from decisions import validate_decision, route
from expansion import expansion_annotation, RULE_VERSION
from extraction_bridge import accepted_rows


def ta(decision='exclude', reason='TA05', direct='present'):
    return {'decision': decision, 'primary_reason': reason,
            'initial_assessment': {'direct_comparison': direct,
                                   'target_outcome_scope': 'clearly_outside'}}


def test_flag_is_a_non_mutating_annotation():
    initial = ta()
    before = copy.deepcopy(initial)
    flag = expansion_annotation(initial)
    assert flag['potential_expansion'] and flag['potential_expansion_rule'] == RULE_VERSION
    assert initial == before and route(initial, None) == 'excluded_title_abstract'


@pytest.mark.parametrize('reason', ['TA01','TA02','TA03','TA04','TA06','TA07','TA08','TA09','TA10'])
def test_other_primary_exclusions_are_not_expansion_candidates(reason):
    assert not expansion_annotation(ta(reason=reason))['potential_expansion']


@pytest.mark.parametrize('decision,direct', [('include','present'),('uncertain','present'),
                                           ('exclude','absent'),('exclude','unclear'),('exclude',None)])
def test_unknown_comparison_or_non_exclusion_is_not_tagged(decision,direct):
    assert not expansion_annotation(ta(decision=decision,direct=direct))['potential_expansion']


def test_fulltext_outcome_exclusion_can_use_initial_comparison():
    flag = expansion_annotation(ta('include',''), {'decision':'exclude','primary_reason':'E06'})
    assert flag['potential_expansion'] and flag['potential_expansion_stage'] == 'full_text'
    assert flag['potential_expansion_comparison_source'] == 'title_abstract'


@pytest.mark.parametrize('reason', ['E01','E02','E04','E12','E13','E15','E16','E17','E18','E19','E20'])
def test_other_fulltext_disqualifiers_never_inherit_a_candidate_flag(reason):
    assert not expansion_annotation(ta('include',''), {'decision':'exclude','primary_reason':reason})['potential_expansion']


def test_later_comparison_rejection_overrides_initial_present():
    for direct in ['absent','unclear']:
        final = {'decision':'exclude','primary_reason':'E06','initial_assessment':{'direct_comparison':direct}}
        assert not expansion_annotation(ta('include',''),final)['potential_expansion']


def test_final_decision_and_non_model_flag_are_used():
    raw,p = assessed('title_abstract','TA05')
    raw['initial_assessment']['direct_comparison'] = 'present'
    assert validate_decision(raw,p)['decision'] == 'uncertain'
    assert not validate_decision(raw,p)['potential_expansion']
    p['complete'] = False
    result = validate_decision(raw,p)
    assert result['decision'] == 'uncertain' and not result['potential_expansion']
    raw['primary_reason'] = 'TA06'; raw['potential_expansion'] = True; p['complete'] = True
    assert not validate_decision(raw,p)['potential_expansion']


@pytest.mark.parametrize('terminal_stage', ['full_text'])
def test_end_to_end_flag_export_does_not_trigger_extraction(tmp_path, monkeypatch, terminal_stage):
    folder = prepared(tmp_path)
    class OutcomeClient(FakeClient):
        def complete(self,system,content):
            raw,audit = super().complete(system,content)
            result=json.loads(raw); source=json.loads(content[0]['text'])
            is_terminal=source['stage']==terminal_stage
            result.update(schema='compact-v23',decision='exclude' if is_terminal else 'include',
                          primary_reason=('TA05' if terminal_stage=='title_abstract' else 'E06') if is_terminal else '',
                          decision_basis='explicit_disqualifier',eligible_subcomparison='absent')
            result['initial_assessment']={'direct_comparison':'present','target_outcome_scope':'clearly_outside'}
            if source['stage']=='full_text': result.pop('initial_assessment')
            return json.dumps(result),audit
    if terminal_stage=='title_abstract':
        def forbidden(*args,**kwargs):raise AssertionError('Flag must not open full text')
        monkeypatch.setattr(app,'fulltext',forbidden)
    client=OutcomeClient();summary=app.run(folder,1,client=client)
    assert len(client.calls)==(1 if terminal_stage=='title_abstract' else 2)
    stats=app.read(summary/'summary.json')
    assert stats['potential_expansion_count']==1
    assert stats['statuses']=={f'excluded_{terminal_stage}':1}
    candidates=app.read(summary/'potential_expansion.json')['records']
    assert len(candidates)==1 and candidates[0]['screening_decision']=='exclude'
    assert app.read(summary/'extraction_queue.json')['records']==[]
    assert accepted_rows(folder,app.read(folder/'run_manifest.json'))==([],[])
    with (summary/'screening.csv').open(encoding='utf-8-sig',newline='') as f:
        assert next(csv.DictReader(f))['potential_expansion']=='True'
    pid=app.read(folder/'run_manifest.json')['papers'][0]['paper_id']
    assert app.latest(folder,pid,terminal_stage)['decision']['potential_expansion']
