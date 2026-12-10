"""Traceable decisive evidence gates; ancillary warnings do not veto decisions."""
from __future__ import annotations
import json
import re
from sources import normal
from reasons import DEFER, normalize_reason

TYPES = {'field_experiment', 'survey', 'mixed', 'other', 'unclear'}


def quote_form(text):
    # Join only physical line-end hyphenation, never arbitrary words or negations.
    text = re.sub(r'(?<=\w)[\-‐]\s*\r?\n\s*(?=\w)', '', text)
    text = normal(text)
    return text.translate(str.maketrans({'“': '"', '”': '"', '‘': "'", '’': "'"}))


def contains_quote(quote, text):
    if not quote or not any(c.isalnum() for c in quote):
        return False
    pattern = re.escape(quote)
    if quote[0].isalnum():
        pattern = r'(?<!\w)' + pattern
    if quote[-1].isalnum():
        pattern += r'(?!\w)'
    return bool(re.search(pattern, text))


def locate(item, sources):
    sources = [u for u in sources if u.get('text_usable', True)]
    claimed = item.get('source_id')
    exact = {u['source_id']: normal(u['text']) for u in sources}
    folded = {u['source_id']: quote_form(u['text']) for u in sources}
    for method, quote, lookup in [('normalized_exact', normal(item['quote']), exact),
                                  ('line_end_hyphenation', quote_form(item['quote']), folded)]:
        if contains_quote(quote, lookup.get(claimed, '')):
            return {'text_location_verified': True, 'located_source_id': claimed, 'match_method': method}
        matches = [sid for sid, text in lookup.items() if contains_quote(quote, text)]
        if len(matches) == 1:
            return {'text_location_verified': True, 'located_source_id': matches[0],
                    'match_method': method + '_source_relocated'}
    return {'text_location_verified': False, 'located_source_id': '', 'match_method': 'unmatched'}


def validate_decision(raw, packet):
    obj = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(obj, dict):
        raise ValueError('screening_response_not_object')
    for key in ('paper_id', 'stage', 'decision', 'primary_reason', 'study_type', 'rationale', 'evidence', 'uncertainties'):
        if key not in obj:
            raise ValueError('screening_missing_' + key)
    if obj['paper_id'] != packet['paper_id'] or obj['stage'] != packet['stage']:
        raise ValueError('screening_identity_mismatch')
    if obj['decision'] not in {'include', 'exclude', 'uncertain'} or obj['study_type'] not in TYPES:
        raise ValueError('screening_invalid_enumeration')
    if not isinstance(obj['primary_reason'], str) or not isinstance(obj['rationale'], str) or not obj['rationale'].strip():
        raise ValueError('screening_empty_rationale_or_bad_reason')
    if not isinstance(obj['uncertainties'], list) or not all(isinstance(x, str) for x in obj['uncertainties']):
        raise ValueError('screening_invalid_uncertainties')
    if not isinstance(obj['evidence'], list):
        raise ValueError('screening_invalid_evidence')
    evidence, warnings, blockers = [], [], []
    for item in obj['evidence']:
        if (not isinstance(item, dict) or not isinstance(item.get('quote'), str)
                or not isinstance(item.get('source_id'), str)):
            raise ValueError('screening_invalid_evidence_item')
        located = locate(item, packet['sources'])
        evidence.append({**item, **located})
        if not located['text_location_verified']:
            warnings.append('evidence_not_located_in_text')
        elif located['located_source_id'] != item['source_id']:
            warnings.append('evidence_source_relocated')
    requested = obj['decision']
    decision, original_reason = requested, obj['primary_reason']
    reason, supported = normalize_reason(original_reason, packet['stage'])
    if requested == 'exclude':
        if reason != original_reason:
            warnings.append('equivalent_stage_code_normalized')
        if not supported:
            blockers.append('unsupported_exclusion_code')
        if reason in DEFER:
            blockers.append('exclusion_requires_further_evidence')
        decisive = [e for e in evidence if e.get('role') == 'decisive' and e.get('supports_reason') is True]
        if not any(e['text_location_verified'] for e in decisive):
            blockers.append('exclusion_without_traceable_decisive_quote')
        if not packet['complete']:
            blockers.append('incomplete_source_cannot_exclude')
        if obj['study_type'] in {'survey', 'mixed'} and reason in {'TA04', 'TA07', 'E01', 'E02', 'E03', 'E12', 'E17'}:
            blockers.append('survey_retained_by_user_policy')
        if blockers:
            decision = 'uncertain'
    elif reason:
        warnings.append('non_exclusion_reason_cleared')
    return {**obj, 'decision': decision, 'primary_reason': reason if decision == 'exclude' else '',
            'model_decision': requested, 'model_primary_reason': original_reason,
            'normalized_reason': reason if requested == 'exclude' else '', 'evidence': evidence,
            'automatic_flags': sorted(set(warnings + blockers)), 'blocking_flags': sorted(set(blockers)),
            'warning_flags': sorted(set(warnings)), 'source_accuracy_verified': False, 'analysis_ready': False}


def route(ta, ft):
    if ta and ta.get('decision') == 'exclude':
        return 'excluded_title_abstract'
    if not ft:
        return 'pending_full_text'
    if ft.get('decision') == 'exclude':
        return 'excluded_full_text'
    if ft.get('study_type') == 'survey':
        return 'retained_survey'
    return 'retained_uncertain' if ft['decision'] == 'uncertain' else 'retained_for_extraction'
