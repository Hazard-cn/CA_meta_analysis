"""Regressions for observed failures and unchanged scientific protections."""
import copy
import json
from pathlib import Path
import pytest
from test_screening_v2 import answer, packet, pdf, prepared, FakeClient
import screening_v2 as app
from decisions import validate_decision, locate
from reasons import normalize_reason, stage_instruction
from sources import text_quality, fulltext


def test_short_heading_exact_and_not_inside_word():
    p = packet(); p['sources'][0]['text'] = 'BOOKS\nNew publications'
    a = answer(); a['evidence'][0]['quote'] = 'BOOKS'
    assert validate_decision(a, p)['decision'] == 'exclude'
    p['sources'][0]['text'] = 'NOTEBOOKS'
    assert validate_decision(a, p)['decision'] == 'uncertain'


def test_ancillary_failure_does_not_veto_decisive_evidence():
    a = answer()
    a['evidence'].append({'source_id': 'p0001', 'quote': 'Unmatched auxiliary quote', 'role': 'supporting', 'supports_reason': False})
    d = validate_decision(a, packet())
    assert d['decision'] == 'exclude' and not d['blocking_flags']
    assert d['warning_flags'] == ['evidence_not_located_in_text']


def test_matched_auxiliary_cannot_replace_unmatched_decisive():
    a = answer(); auxiliary = {**a['evidence'][0], 'role': 'supporting', 'supports_reason': False}
    a['evidence'][0]['quote'] = 'This is an invented decisive quote.'
    a['evidence'].append(auxiliary)
    assert validate_decision(a, packet())['decision'] == 'uncertain'


@pytest.mark.parametrize('quote,source,found', [
    ('different occasions (Table 1).', 'different occa-\nsions (Table 1).', True),
    ('No tillage', 'No-tillage', False),
    ('The study is a review.', 'The study is not a review.', False),
    ('field trial', 'field trialist', False),
    ('BOOKS', 'BOOKS', True), ('', '', False), ('@ #', '@ #', False),
])
def test_only_formatting_normalization_not_semantic_fuzzy(quote, source, found):
    assert locate({'quote': quote, 'source_id': 'p0001'}, [{'source_id': 'p0001', 'text': source}])['text_location_verified'] == found


def test_unique_relocation_logged_and_ambiguous_relocation_refused():
    e = {'source_id': 'title', 'quote': 'Group preference modeling'}
    sources = [{'source_id': 'p0001', 'text': 'Group preference modeling'}]
    result = locate(e, sources)
    assert result['text_location_verified'] and result['located_source_id'] == 'p0001'
    assert e['source_id'] == 'title'
    sources.append({'source_id': 'p0002', 'text': 'Group preference modeling'})
    assert not locate(e, sources)['text_location_verified']


@pytest.mark.parametrize('old,new', [('TA01','E15'),('TA02','E16'),('TA06','E18'),('TA08','E13')])
def test_equivalent_stage_codes_normalize_both_ways(old, new):
    assert normalize_reason(old, 'full_text') == (new, True)
    assert normalize_reason(new, 'title_abstract') == (old, True)
    d = validate_decision(answer(reason=old), packet())
    assert d['primary_reason'] == new and d['model_primary_reason'] == old


def test_stage_local_catalog_and_other_reason_remains_pending():
    assert 'TA01：' not in stage_instruction('full_text')
    assert 'E15：' not in stage_instruction('title_abstract')
    assert 'E15：' in stage_instruction('full_text') and 'E18：' in stage_instruction('full_text')
    assert validate_decision(answer(reason='E14'), packet())['decision'] == 'uncertain'
    assert validate_decision(answer(reason='TA07'), packet())['decision'] == 'uncertain'


@pytest.mark.parametrize('reason', ['E17','TA04','TA07','E02','E12'])
@pytest.mark.parametrize('kind', ['survey','mixed'])
def test_survey_label_is_not_an_exemption_from_actual_comparison(reason, kind):
    expected = 'uncertain' if reason == 'TA07' else 'exclude'
    assert validate_decision(answer(reason=reason,kind=kind),packet())['decision'] == expected


def test_unreadable_text_cannot_support_exclusion():
    p = packet(); p['sources'][0]['text_usable'] = False
    assert validate_decision(answer(),p)['decision'] == 'uncertain'


def test_readability_distinguishes_real_language_and_corrupt_symbols():
    assert text_quality(('0 @ !# -"## . A ) % & 1 ')*30)['suspect']
    assert not text_quality('A field experiment compared conventional tillage and residue retention. '*20)['suspect']
    assert not text_quality('这是一项比较常规耕作与残茬保留的田间试验。'*20)['suspect']


def test_garbled_pdf_gets_images_and_caps_remain_conservative(tmp_path):
    path = tmp_path/'garbled.pdf'
    pdf(path, ('0 @ !# -"## . A ) % & 1 '*5+'\n')*5)
    c = app.read(app.PACKAGE/'config.json')
    p = fulltext({'paper_id':'S001','pdf_path':str(path)},c)
    assert p['page_coverage'][0]['text_chars'] > c['input_limits']['sparse_page_chars']
    assert len(p['images']) == 1 and p['images'][0]['fallback_reason'] == 'unreadable_text'
    c['input_limits']['max_sparse_page_images'] = 0
    assert not fulltext({'paper_id':'S001','pdf_path':str(path)},c)['complete']


def test_same_sample_keeps_ids_hashes_and_no_old_decisions(tmp_path):
    baseline = prepared(tmp_path, 2)
    app.run(baseline, 2, client=FakeClient())
    replay = app.prepare_same_sample(baseline, tmp_path/'rerun')
    a,b = app.read(baseline/'run_manifest.json'),app.verify_run(replay)
    assert [(r['paper_id'],r['pdf_sha256']) for r in a['papers']] == [(r['paper_id'],r['pdf_sha256']) for r in b['papers']]
    assert not list((replay/'papers').glob('*/*/attempt_*'))
    fresh = FakeClient();app.run(replay,2,client=fresh)
    assert len(fresh.calls)==4


def test_frozen_outcomes_and_legacy_extractor_preserved():
    baseline = app.PACKAGE.parent/'CA_meta_screening_v2_1/frozen_analysis_scope.json'
    if not baseline.is_file(): pytest.skip('Independent distribution without baseline')
    assert baseline.read_bytes() == (app.PACKAGE/'frozen_analysis_scope.json').read_bytes()
    assert (baseline.parent/'legacy_manifest.json').read_bytes() == (app.PACKAGE/'legacy_manifest.json').read_bytes()
