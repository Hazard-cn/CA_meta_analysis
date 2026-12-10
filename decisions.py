"""Model-led eligibility decisions with separate, non-certifying source audits."""
from __future__ import annotations
import json
import re
from sources import normal
from reasons import DEFER, normalize_reason
from expansion import expansion_annotation

TYPES = {'field_experiment', 'survey', 'mixed', 'other', 'unclear'}


def available_evidence(item, packet, reason):
    """Source existence/readability, not an independent scientific judgement."""
    sid = item.get('located_source_id') or item.get('source_id')
    if packet['stage'] == 'title_abstract' and sid == 'publication_metadata' and reason != 'TA08':
        return False
    text = any(s['source_id'] == sid and s.get('text_usable', True) and s.get('text', '').strip()
               for s in packet['sources'])
    page = next((s.get('physical_page') for s in packet['sources'] if s['source_id'] == sid), None)
    image = any(s['source_id'] == sid or (page is not None and s.get('physical_page') == page
                and packet['stage'] == 'full_text') for s in packet.get('images', []))
    return text or image


def model_assessment_supported(obj, evidence, packet, reason):
    """Accept explicit source-based synthesis; quote matching is a separate audit."""
    return (obj.get('decision_basis') in {'explicit_disqualifier', 'scope_synthesis'}
            and (obj.get('eligible_subcomparison') == 'absent' or reason in {'TA08', 'E13'})
            and isinstance(obj.get('scope_explanation'), str) and bool(obj['scope_explanation'].strip())
            and any(available_evidence(e, packet, reason)
                    and isinstance(e.get('support_explanation'), str) and bool(e['support_explanation'].strip())
                    and (e.get('quote', '').strip() or str(e.get('location', '')).strip())
                    for e in evidence))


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
    # Compact responses express the scientific explanation once. Expand only for
    # compatibility with existing audit/export fields; do not invent new evidence.
    obj = dict(obj)
    if obj.get('schema') == 'compact-v23':
        obj['scope_explanation'] = obj.get('rationale', '')
        obj['evidence'] = [dict(e, role='decisive', supports_reason=True,
                              support_explanation=obj.get('rationale', ''))
                           if isinstance(e, dict) else e for e in obj.get('evidence', [])]
        obj['explanation_storage'] = 'rationale_reused_locally_not_separate_model_claims'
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
    crop = obj.get('crop_assessment', {})
    if not isinstance(crop, dict):
        raise ValueError('crop_assessment_not_object')
    if crop:
        if (crop.get('status') not in {'target_present','mixed_with_target','out_of_scope','unclear','not_applicable'}
                or not isinstance(crop.get('crops'), list)
                or not all(isinstance(x, str) for x in crop['crops'])
                or not isinstance(crop.get('basis'), str)):
            raise ValueError('crop_assessment_invalid')
    requested = obj['decision']
    decision, original_reason = requested, obj['primary_reason']
    reason, supported = normalize_reason(original_reason, packet['stage'])
    model_supported, traced = False, False
    if requested == 'exclude':
        decisive = [e for e in evidence if e.get('role') == 'decisive' and e.get('supports_reason') is True]
        model_supported = model_assessment_supported(obj, decisive, packet, reason)
        if not supported and reason not in DEFER and model_supported:
            reason = 'TA10' if packet['stage'] == 'title_abstract' else 'E20'
            supported = True
            warnings.append('model_reason_recorded_as_other_explicit_exclusion')
        if reason != original_reason and 'model_reason_recorded_as_other_explicit_exclusion' not in warnings:
            warnings.append('equivalent_stage_code_normalized')
        if not supported:
            blockers.append('unsupported_exclusion_code')
        if reason in DEFER:
            blockers.append('exclusion_requires_further_evidence')
        traced = any(e['text_location_verified'] and available_evidence(e, packet, reason) for e in decisive)
        if not traced and not model_supported:
            blockers.append('exclusion_without_accessible_source_basis')
        elif not traced:
            warnings.append('model_exclusion_kept_quote_audit_unresolved')
        if reason in {'TA10', 'E20'} and not model_supported:
            blockers.append('other_reason_requires_explained_scope')
        if obj.get('decision_basis') == 'insufficient_information':
            blockers.append('information_gap_is_not_exclusion')
        if reason not in {'TA08', 'E13'} and obj.get('eligible_subcomparison') in {'present', 'unclear'}:
            blockers.append('eligible_subcomparison_not_ruled_out')
        if packet['stage'] == 'title_abstract' and reason != 'TA08':
            assessment = obj.get('initial_assessment', {})
            if not isinstance(assessment, dict):
                assessment = {}
            if (assessment.get('direct_comparison') not in {'present', 'absent', 'unclear'}
                    or assessment.get('target_outcome_scope') not in {'possible', 'clearly_outside', 'unclear'}):
                blockers.append('initial_assessment_missing_or_invalid')
            if reason in {'TA04', 'TA09'} and assessment.get('direct_comparison') != 'absent':
                blockers.append('comparison_unclear_not_confirmed_absent')
            if reason == 'TA05' and assessment.get('target_outcome_scope') != 'clearly_outside':
                blockers.append('outcome_not_confirmed_outside_scope')
            if packet.get('abstract_boundary_confirmed') is False:
                blockers.append('abstract_not_located_for_scientific_exclusion')
        if not packet['complete']:
            # A positive disqualifier can remain decisive despite unrelated missing pages.
            # Negative scope synthesis cannot claim to have inspected missing material.
            metadata_gate = (packet['stage'] == 'title_abstract' and reason == 'TA08'
                             and any(available_evidence(e, packet, reason) and e.get('source_id') == 'publication_metadata'
                                     for e in decisive))
            explicit = model_supported and obj.get('decision_basis') == 'explicit_disqualifier'
            if not (metadata_gate or (explicit and reason not in {'TA05', 'E06'})):
                blockers.append('incomplete_source_for_scope_assessment')
            else:
                warnings.append('explicit_disqualifier_despite_source_gap')
        # Explicit v2.3.2 policy: outcome-only abstract exclusions must see full text.
        if packet['stage'] == 'title_abstract':
            assessment = obj.get('initial_assessment') or {}
            if original_reason in {'TA05', 'E06'} or reason == 'TA05':
                blockers.append('abstract_outcome_requires_fulltext')
            elif (reason == 'TA10' and assessment.get('direct_comparison') == 'present'
                  and assessment.get('target_outcome_scope') == 'clearly_outside'):
                blockers.append('abstract_other_code_cannot_bypass_outcome_deferral')
        if reason in {'TA11','E21'}:
            if (crop.get('status') != 'out_of_scope' or not crop.get('crops')
                    or not crop.get('basis', '').strip()
                    or (packet['stage'] == 'title_abstract' and obj.get('decision_basis') != 'explicit_disqualifier')):
                blockers.append('crop_exclusion_not_confirmed_outside')
        if blockers:
            decision = 'uncertain'
    elif reason:
        warnings.append('non_exclusion_reason_cleared')
    if requested == 'include' and packet['stage'] == 'full_text' and crop:
        if crop.get('status') not in {'target_present','mixed_with_target'}:
            decision = 'uncertain'
            blockers.append('fulltext_target_crop_not_confirmed')
    result = {**obj, 'decision': decision, 'primary_reason': reason if decision == 'exclude' else '',
            'model_decision': requested, 'model_primary_reason': original_reason,
            'normalized_reason': reason if requested == 'exclude' else '', 'evidence': evidence,
            'automatic_flags': sorted(set(warnings + blockers)), 'blocking_flags': sorted(set(blockers)),
            'warning_flags': sorted(set(warnings)), 'model_assessment_accepted': model_supported and decision == 'exclude',
            'evidence_audit_status': ('decisive_quote_located' if traced
                                      else 'model_source_assessment_unverified' if model_supported else 'unresolved'),
            'source_accuracy_verified': False, 'analysis_ready': False}
    annotation = (expansion_annotation(result) if packet['stage'] == 'title_abstract'
                  else expansion_annotation(ft=result))
    return {**result, **annotation}


def route(ta, ft, through_stage='full_text'):
    if not ta:
        return 'pending_title_abstract'
    if ta and ta.get('decision') == 'exclude':
        return 'excluded_title_abstract'
    if through_stage == 'title_abstract':
        return 'retained_initial_provisional' if ta['decision'] == 'uncertain' else 'retained_initial_candidate'
    if not ft:
        return 'pending_full_text'
    if ft.get('decision') == 'exclude':
        return 'excluded_full_text'
    if ft.get('study_type') == 'survey':
        return 'retained_survey'
    return 'retained_uncertain' if ft['decision'] == 'uncertain' else 'retained_for_extraction'
