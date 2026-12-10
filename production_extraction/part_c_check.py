"""Validate, lock and route independent Part C answers; sample accepted items."""
import argparse
import hashlib
import json
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from part_c_common import (CHECKERS, STATUSES, equivalent, load_packets, number,
                           packet_files, quote_found, read_json, sha256, write_csv,
                           write_json)

ACCEPTED_LABELS = ('model_3of3_unverified', 'two_model_fallback')


def evidence_errors(answer, packet, folder):
    errors = []
    page = answer.get('physical_page')
    quote = answer.get('quote')
    if type(page) is not int or not 1 <= page <= packet['page_count']:
        errors.append('page_out_of_range_or_missing')
    if not isinstance(answer.get('location'), str) or not answer['location'].strip():
        errors.append('location_missing')
    if not isinstance(quote, str) or not quote.strip():
        errors.append('quote_missing')
    elif len(quote.split()) > 40:
        errors.append('quote_over_40_words')
    elif 'page_out_of_range_or_missing' not in errors:
        text_path = Path(folder)/packet['pages'][page-1]['text_file']
        if not quote_found(quote, text_path.read_text(encoding='utf-8')):
            errors.append('quote_not_on_page')
    return errors


def correction_errors(value, item):
    allowed = item.get('allowed_values', [])
    if item['category'] == 'coordinates':
        if not isinstance(value, dict) or set(value) != set(item['extracted_value']):
            return ['coordinate_correction_shape']
        if value['coordinate_precision'] not in allowed + ['', None]:
            return ['coordinate_precision_invalid']
        for key, limit in (('latitude', 90), ('longitude', 180)):
            if value[key] not in ('', None) and (number(value[key]) is None or abs(number(value[key])) > limit):
                return ['coordinate_value_invalid']
        return []
    if item['category'] == 'bd_values' and isinstance(value, dict):
        permitted = {'mean_value', 'arm_id', 'soil_depth_top_cm', 'soil_depth_bottom_cm', 'measurement_year', 'unit_reported'}
        if not value or not set(value) <= permitted:
            return ['bd_correction_shape']
        for key in ('mean_value', 'soil_depth_top_cm', 'soil_depth_bottom_cm', 'measurement_year'):
            if key in value and value[key] not in ('', None) and number(value[key]) is None:
                return ['bd_correction_not_numeric']
        return []
    if allowed and value not in allowed and value not in ('', None):
        return ['correct_value_invalid_vocabulary']
    if item.get('value_kind') == 'number' and value not in ('', None) and number(value) is None:
        return ['correct_value_not_numeric']
    return []


def answer_errors(answer, item, packet, folder, override=False):
    if not isinstance(answer, dict):
        return ['answer_not_object']
    errors = []
    permitted = {'entity_id' if override else 'item_id', 'status', 'correct_value', 'physical_page', 'location', 'quote', 'sections_searched'}
    if not override:
        permitted.add('member_overrides')
    if set(answer) - permitted:
        errors.append('unknown_answer_fields')
    if answer.get('status') not in STATUSES:
        errors.append('invalid_status')
    if ('correct_value' in answer) != (answer.get('status') == 'wrong'):
        errors.append('correct_value_iff_wrong')
    if 'correct_value' in answer:
        errors.extend(correction_errors(answer['correct_value'], item))
    if 'sections_searched' in answer and (not isinstance(answer['sections_searched'], list) or any(not isinstance(s, str) or not s.strip() for s in answer['sections_searched'])):
        errors.append('sections_searched_invalid')
    if answer.get('status') == 'not_in_paper' and not answer.get('sections_searched'):
        errors.append('sections_searched_missing')
    errors.extend(evidence_errors(answer, packet, folder))
    if not override:
        overrides = answer.get('member_overrides', [])
        if not isinstance(overrides, list):
            errors.append('member_overrides_not_list')
        else:
            member_ids = {m['entity_id'] for m in item['members']}
            seen = set()
            for member in overrides:
                if not isinstance(member, dict):
                    errors.append('override_not_object')
                    continue
                entity_id = member.get('entity_id')
                if not isinstance(entity_id, str):
                    errors.append('override_entity_id_not_string')
                    continue
                if entity_id not in member_ids or entity_id in seen:
                    errors.append('override_unknown_or_duplicate_member')
                seen.add(entity_id)
                errors.extend('override:'+e for e in answer_errors(member, item, packet, folder, True))
    return errors


def validate_answers(data, packet, folder, checker):
    """Never repair. Keep original responses and explicit item/file errors."""
    result = {'file_errors': [], 'items': {}}
    if not isinstance(data, dict):
        result['file_errors'].append('answer_file_missing_or_not_object')
        data = {}
    if data.get('paper_id') != packet['paper_id'] or data.get('checker') != checker:
        result['file_errors'].append('answer_file_identity_mismatch')
    if set(data) - {'paper_id', 'checker', 'answers'}:
        result['file_errors'].append('unknown_file_fields')
    answers = data.get('answers', [])
    if not isinstance(answers, list):
        result['file_errors'].append('answers_not_list')
        answers = []
    indexed = defaultdict(list)
    known = {i['item_id'] for i in packet['items']}
    for answer in answers:
        if not isinstance(answer, dict) or not isinstance(answer.get('item_id'), str):
            result['file_errors'].append('malformed_answer')
            continue
        indexed[answer['item_id']].append(answer)
        if answer['item_id'] not in known:
            result['file_errors'].append('unknown_item:' + answer['item_id'])
    for item in packet['items']:
        rows = indexed[item['item_id']]
        errors = list(result['file_errors'])
        if len(rows) != 1:
            errors.append('missing_answer' if not rows else 'duplicate_answer')
        if len(rows) == 1:
            errors.extend(answer_errors(rows[0], item, packet, folder))
        result['items'][item['item_id']] = {'valid': not errors, 'errors': errors, 'answer': rows[0] if len(rows) == 1 else None, 'original_answers': rows}
    return result


def validate_decisions(data, packet, folder, checker):
    expected = {d['decision_id'] for d in packet.get('decision_prompts', [])}
    results = {}
    if not isinstance(data, dict) or data.get('paper_id') != packet['paper_id'] or data.get('checker') != checker or set(data) - {'paper_id', 'checker', 'evidence'}:
        return {'file_errors': ['missing_or_invalid_evidence_file'], 'decisions': {}}
    entries = data.get('evidence')
    if not isinstance(entries, list):
        return {'file_errors': ['evidence_not_list'], 'decisions': {}}
    file_errors = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get('decision_id') not in expected:
            file_errors.append('unknown_decision')
            continue
        did = entry['decision_id']
        if did in results:
            file_errors.append('duplicate_decision:' + did)
        errors = []
        if set(entry) - {'decision_id', 'quotes', 'sections_searched'}:
            errors.append('non_evidence_fields')
        quotes = entry.get('quotes')
        if not isinstance(quotes, list):
            errors.append('quotes_not_list')
            quotes = []
        for quote in quotes:
            if not isinstance(quote, dict) or set(quote) != {'physical_page', 'location', 'quote'}:
                errors.append('invalid_quote_shape')
            else:
                errors.extend(evidence_errors(quote, packet, folder))
        if not quotes and not entry.get('sections_searched'):
            errors.append('empty_evidence_without_search_scope')
        results[did] = {'valid': not errors, 'errors': errors, 'evidence': entry}
    for did in expected - results.keys():
        results[did] = {'valid': False, 'errors': ['missing_decision_evidence'], 'evidence': None}
    return {'file_errors': file_errors, 'decisions': results}


def decode(data):
    if data is None:
        return None
    try:
        return json.loads(data.decode('utf-8-sig'))
    except (UnicodeError, ValueError):  # except-class: probe
        return None


def lock_checker(root, checker):
    if checker not in CHECKERS:
        raise ValueError('Unknown checker')  # raise-class: config
    root = Path(root)
    packets, _ = load_packets(root)
    lock_path = root/'locks'/f'{checker}.json'
    if lock_path.exists():
        raise ValueError('Lock already exists; never silently replace it')  # raise-class: input_integrity
    files = {}
    for packet in packets:
        for kind in ('answers', 'evidence'):
            rel = f'{kind}/{checker}/{packet["paper_id"]}.json'
            path = root/rel
            # A missing response is explicitly locked as missing, then routed.
            files[rel] = sha256(path) if path.is_file() else None
    lock = {'checker': checker, 'packet_manifest_sha256': sha256(root/'PACKET_MANIFEST.json'),
            'files': files, 'locked_at': datetime.now(timezone.utc).isoformat()}
    write_json(lock_path, lock)
    return lock


def read_locked(root, checker, papers):
    root = Path(root)
    lock_path = root/'locks'/f'{checker}.json'
    if not lock_path.is_file():
        raise ValueError('Unlocked checker: ' + checker)  # raise-class: input_integrity
    lock = read_json(lock_path)
    expected = {f'{kind}/{checker}/{p["paper_id"]}.json' for kind in ('answers', 'evidence') for p in papers}
    if lock.get('checker') != checker or lock.get('packet_manifest_sha256') != sha256(root/'PACKET_MANIFEST.json') or set(lock.get('files', {})) != expected:
        raise ValueError('Wrong lock identity, packet hash or file set')  # raise-class: input_integrity
    loaded = {}
    for rel in sorted(expected):
        path = root/rel
        data = path.read_bytes() if path.is_file() else None
        digest = hashlib.sha256(data).hexdigest() if data is not None else None
        if digest != lock['files'][rel]:
            raise ValueError('Answer/evidence changed after locking: ' + rel)  # raise-class: input_integrity
        loaded[rel] = decode(data)
    return loaded


def confirms(answer, item):
    status = answer['status']
    value = item['extracted_value']
    return status == 'ok' or (status == 'not_in_paper' and value in ('', None)) or (status == 'should_be_unclear' and value in ('', None, 'unclear'))


def answer_agrees(left, right, item):
    if left['status'] != right['status']:
        return False
    if left['status'] == 'wrong' and not equivalent(left['correct_value'], right['correct_value'], item.get('value_kind', 'string')):
        return False
    overrides_left = {m['entity_id']: m for m in left.get('member_overrides', [])}
    overrides_right = {m['entity_id']: m for m in right.get('member_overrides', [])}
    if set(overrides_left) != set(overrides_right):
        return False
    for key in overrides_left:
        if not answer_agrees(overrides_left[key], overrides_right[key], item):
            return False
    return True


def route_one(item, results, fallback_checker=None):
    if fallback_checker is not None and (fallback_checker not in CHECKERS or
                                        not failure_gap(results.get(fallback_checker, {}))):
        raise ValueError('Fallback requires one checker with an unanswered item')  # raise-class: input_integrity
    checkers = [c for c in CHECKERS if c != fallback_checker]
    reasons = []
    answers = [results[c]['answer'] for c in checkers]
    if any(not results[c]['valid'] for c in checkers):
        reasons.append('invalid_or_missing_answer')
    if any(a and a.get('member_overrides') for a in answers):
        reasons.append('member_override')
    if any(a and a.get('status') == 'wrong' for a in answers):
        reasons.append('proposed_correction')
        if all(a and a.get('status') == 'wrong' and 'correct_value' in a for a in answers):
            # Pairwise, not only against the first: tolerance is not transitive.
            same = all(answer_agrees(answers[i], answers[j], item) for i in range(len(answers)) for j in range(i+1, len(answers)))
            reasons.append('unanimous_correction' if same else 'different_corrections')
    if any(a and a.get('status') == 'cannot_tell' for a in answers):
        reasons.append('abstention')
    if not reasons:
        if len({a['status'] for a in answers}) > 1:
            reasons.append('status_split')
        elif not all(confirms(a, item) for a in answers):
            reasons.append('does_not_confirm_extracted_value')
    label = 'to_user' if reasons else 'model_3of3_unverified'
    if fallback_checker is not None:
        if reasons:
            reasons.append('fallback_checker_missing')
        else:
            label = 'two_model_fallback'
            reasons.append('user_authorized_two_model_fallback')
    return {'item_id': item['item_id'], 'paper_id': item['paper_id'], 'category': item['category'],
            'field': item['field'], 'label': label, 'fallback_checker': fallback_checker,
            'reasons': reasons, 'answers': results,
            'action': 'confirm_correction' if 'proposed_correction' in reasons else ('adjudicate' if label == 'to_user' else '')}


def disagreement_stats(items, validations):
    result = {}
    for checker in CHECKERS:
        own = validations[checker]
        peers = [c for c in CHECKERS if c != checker]
        stats = {'items': len(items), 'invalid_or_missing': 0, 'abstentions': 0, 'member_overrides': 0, 'valid_peer_comparisons': 0, 'disagreements_with_peers': 0,
                 'against_user': 'not_assessed_until_human_judgments'}
        for item in items:
            current = own[item['item_id']]
            stats['invalid_or_missing'] += not current['valid']
            answer = current['answer']
            stats['abstentions'] += bool(answer and answer.get('status') == 'cannot_tell')
            stats['member_overrides'] += bool(answer and answer.get('member_overrides'))
            for peer in peers:
                other = validations[peer][item['item_id']]
                if current['valid'] and other['valid']:
                    stats['valid_peer_comparisons'] += 1
                    stats['disagreements_with_peers'] += not answer_agrees(answer, other['answer'], item)
        n = stats['valid_peer_comparisons']
        stats['peer_disagreement_rate'] = stats['disagreements_with_peers']/n if n else None
        result[checker] = stats
    return result


def failure_gap(result):
    """Existing invalid/duplicate answers and abstentions are review, not failure."""
    return result.get('answer') is None and not result.get('original_answers')


def checker_gap_gate(items, validations, decision_path, report_path=None):
    """Enforce the user-owned r2 section 9 pause; never infer a fallback."""
    gaps = {}
    for checker in CHECKERS:
        unresolved = [i for i in items if failure_gap(validations[checker].get(i['item_id'], {}))]
        papers = sorted({i['paper_id'] for i in unresolved})
        gaps[checker] = dict(unresolved_papers=len(papers), unresolved_items=len(unresolved),
            paper_ids=papers, item_ids=[i['item_id'] for i in unresolved],
            exceeds_allowance=len(papers)>2 or len(unresolved)>45)
    report = dict(checkers=gaps, limits=dict(papers=2,items=45), fallback_checkers=[],
                  fallback_item_ids={}, counted_as='unanswered_failure_gaps_only',
                  status='ready', automatic_retry=False)
    over = [c for c in CHECKERS if gaps[c]['exceeds_allowance']]
    if over:
        report['status'] = 'awaiting_user_gap_decision'
    if report_path is not None:
        write_json(report_path,report)
    path = Path(decision_path)
    if not path.is_file():
        if over:
            raise ValueError('Checker gap gate: GAP_DECISION.json required for ' + ', '.join(over))  # raise-class: input_integrity
        return report
    receipt = read_json(path)
    entries = receipt.get('decisions', [receipt]) if isinstance(receipt,dict) else []
    if not isinstance(entries, list) or not entries:
        raise ValueError('Invalid checker gap decision receipt')  # raise-class: input_integrity
    decisions = {}
    paper_ids = {i['paper_id'] for i in items}
    for entry in entries:
        if not isinstance(entry,dict) or entry.get('checker') not in CHECKERS or entry['checker'] in decisions or entry.get('choice') not in ('wait','two_model_fallback'):
            raise ValueError('Invalid checker gap decision receipt')  # raise-class: input_integrity
        try:
            datetime.fromisoformat(entry.get('date',''))
        except (ValueError,TypeError):  # except-class: reraise
            raise ValueError('Checker gap decision requires an ISO date')  # raise-class: input_integrity
        scope = entry.get('paper_ids')
        if 'paper_ids' in entry and (not isinstance(scope,list) or
                any(not isinstance(p,str) or p not in paper_ids for p in scope) or len(set(scope)) != len(scope)):
            raise ValueError('Invalid checker gap paper scope')  # raise-class: input_integrity
        if 'source' in entry and not isinstance(entry['source'],str):
            raise ValueError('Checker gap source must be text')  # raise-class: input_integrity
        decisions[entry['checker']] = entry
    if any(d['choice']=='wait' for d in decisions.values()):
        report['status'] = 'user_chose_wait'
        if report_path is not None:
            write_json(report_path,report)
        raise ValueError('Checker gap gate: user chose wait; routing and workbook remain paused')  # raise-class: config
    if len(over)>1 or len(decisions)>1:
        raise ValueError('Two-model fallback requires two checkers within the gap allowance')  # raise-class: input_integrity
    fallback_items = {c:[i['item_id'] for i in items if i['item_id'] in gaps[c]['item_ids'] and
                        ('paper_ids' not in d or i['paper_id'] in d['paper_ids'])] for c,d in decisions.items()}
    for checker in CHECKERS:
        remaining = [i for i in items if i['item_id'] in gaps[checker]['item_ids'] and
                     i['item_id'] not in fallback_items.get(checker, [])]
        if len({i['paper_id'] for i in remaining})>2 or len(remaining)>45:
            raise ValueError('Checker gap receipt leaves failure gaps above the allowance: ' + checker)  # raise-class: input_integrity
    report.update(status='user_authorized_two_model_fallback', fallback_checkers=list(decisions),
                  fallback_item_ids=fallback_items,
                  decision_path=str(path.resolve()),decision_sha256=sha256(path))
    if report_path is not None:
        write_json(report_path,report)
    return report


def route_with_gap(item, results, gap_gate):
    fallback = next((c for c in gap_gate['fallback_checkers']
                     if item['item_id'] in gap_gate['fallback_item_ids'][c]), None)
    return route_one(item, results, fallback)


def route(root, output):
    root, output = Path(root), Path(output)
    packets, items = load_packets(root)
    validations = {c: {} for c in CHECKERS}
    decision_evidence = {c: {} for c in CHECKERS}
    for checker in CHECKERS:
        loaded = read_locked(root, checker, packets)
        for packet in packets:
            pid = packet['paper_id']
            folder = root/'papers'/pid
            validations[checker].update(validate_answers(loaded[f'answers/{checker}/{pid}.json'], packet, folder, checker)['items'])
            decision_evidence[checker][pid] = validate_decisions(loaded[f'evidence/{checker}/{pid}.json'], packet, folder, checker)
    gap_gate = checker_gap_gate(items,validations,root/'routing/GAP_DECISION.json',output/'checker_gaps.json')
    rows = [route_with_gap(item, {c: validations[c][item['item_id']] for c in CHECKERS}, gap_gate) for item in items]
    output.mkdir(parents=True, exist_ok=True)
    fields = ['item_id', 'paper_id', 'category', 'field', 'label', 'reasons', 'action']
    for name, label in (('accepted', 'model_3of3_unverified'), ('to_user', 'to_user'), ('two_model_fallback', 'two_model_fallback')):
        write_csv(output/(name+'.csv'), [{k: (';'.join(r[k]) if k == 'reasons' else r[k]) for k in fields} for r in rows if r['label'] == label], fields)
    result = {'packet_manifest_sha256': sha256(root/'PACKET_MANIFEST.json'),
              'lock_sha256': {c: sha256(root/'locks'/f'{c}.json') for c in CHECKERS},
              'items': rows, 'decision_evidence': decision_evidence,
              'checker_gap_gate':gap_gate,
              'source_accuracy_verified': False, 'analysis_ready': False}
    write_json(output/'routing.json', result)
    write_json(output/'disagreement_statistics.json', disagreement_stats(items, validations))
    return result


def spread_draw(pool, count, strata_key, rng):
    buckets = defaultdict(list)
    for item in sorted(pool, key=lambda i: i['item_id']):
        buckets[item.get(strata_key, '')].append(item)
    keys = sorted(buckets)
    rng.shuffle(keys)
    for values in buckets.values():
        rng.shuffle(values)
    result = []
    while len(result) < count and any(buckets.values()):
        for key in keys:
            if buckets[key] and len(result) < count:
                result.append(buckets[key].pop())
    return result


def sample_accepted(items, routing, seed):
    rng = random.Random(seed)
    accepted = {r['item_id'] for r in routing['items'] if r['label'] in ACCEPTED_LABELS}
    targets = {'tier1': 15, 'coordinates': 3, 'bd_values': 6, 'soc_presence': 2, 'tier2_sample': 4}
    selected, report = [], []
    for category, target in targets.items():
        pool = [i for i in items if i['item_id'] in accepted and i['category'] == category]
        chosen = spread_draw(pool, target, 'bd_table' if category == 'bd_values' else 'paper_id', rng)
        selected.extend(i['item_id'] for i in chosen)
        report.append({'category': category, 'requested': target, 'available': len(pool), 'selected': len(chosen),
                       'shortfall': max(0, target-len(pool)), 'all_taken': len(chosen) == len(pool),
                       'spread_units_available': len({i.get('bd_table' if category == 'bd_values' else 'paper_id') for i in pool}),
                       'spread_units_selected': len({i.get('bd_table' if category == 'bd_values' else 'paper_id') for i in chosen})})
    return {'seed': seed, 'algorithm': 'Sorted candidates; seeded shuffled round-robin across papers or BD tables; no reallocation of short strata', 'item_ids': selected, 'strata': report,
            'escalation_rule': 'One wrong spot-check sends every accepted item of that field, or of that BD table, to the user.'}


def escalated_items(items, routing, wrong_spot_ids, sample):
    if not set(wrong_spot_ids) <= set(sample['item_ids']):
        raise ValueError('Escalation includes an item outside the blind sample')  # raise-class: input_integrity
    bad = [i for i in items if i['item_id'] in wrong_spot_ids]
    accepted = {r['item_id'] for r in routing['items'] if r['label'] in ACCEPTED_LABELS}
    return sorted(i['item_id'] for i in items if i['item_id'] in accepted and any(
        (b['category'] == 'bd_values' and i.get('bd_table') == b.get('bd_table')) or
        (b['category'] != 'bd_values' and i['field'] == b['field']) for b in bad))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['validate', 'lock', 'route', 'sample'])
    parser.add_argument('--packet', required=True, type=Path)
    parser.add_argument('--checker', choices=CHECKERS)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--seed', type=int, default=20261130)
    args = parser.parse_args()
    if args.command == 'lock':
        lock_checker(args.packet, args.checker)
    elif args.command == 'route':
        route(args.packet, args.output or args.packet/'routing')
    elif args.command == 'sample':
        packets, items = load_packets(args.packet)
        routed = read_json(args.packet/'routing/routing.json')
        # Recheck all locked bytes before using a previously generated routing result.
        for checker in CHECKERS:
            read_locked(args.packet, checker, packets)
            if routed['lock_sha256'][checker] != sha256(args.packet/'locks'/f'{checker}.json'):
                raise ValueError('Routing lock changed')  # raise-class: input_integrity
        if routed['packet_manifest_sha256'] != sha256(args.packet/'PACKET_MANIFEST.json'):
            raise ValueError('Routing packet changed')  # raise-class: input_integrity
        write_json(args.output or args.packet/'routing/spot_check.json', sample_accepted(items, routed, args.seed))
    else:
        packets, _ = load_packets(args.packet)
        results = {}
        for packet in packets:
            path = args.packet/'answers'/args.checker/(packet['paper_id']+'.json')
            results[packet['paper_id']] = validate_answers(decode(path.read_bytes()) if path.is_file() else None, packet, args.packet/'papers'/packet['paper_id'], args.checker)
        write_json(args.output or args.packet/f'validation_{args.checker}.json', results)
