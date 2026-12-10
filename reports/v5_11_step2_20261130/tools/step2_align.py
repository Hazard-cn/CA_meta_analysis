"""CHK3 deterministic cross-checker alignment; local data only, no provider calls."""
import argparse
import copy
import random
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from step2_common import CHECKERS, EVIDENCE, SEED, csvfile, digest, equivalent, number, read, write
from step2_normalize import DIMENSIONS, canon, effective_expected, outcome_scope, outcome_identity, measurement

VERSION = 'chk3-shared-comparison-v2-coordinator-ag'


def outcome_id(row):
    normalized = dict(row, outcome=str(row.get('outcome') or '').replace('_', ' '))
    _, code, _ = outcome_scope(normalized)
    return outcome_identity(normalized, code)


def years(row):
    value = canon(row.get('year_or_season'))
    found = sorted(set(re.findall(r'\b\d{4}\b', value)))
    return ('years', tuple(found)) if found else ('season', value)


def depth_cm(value):
    if value is None or not re.search(r'\d', str(value)):
        return ()
    text = canon(value).replace('\u2212', '-')
    point = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(cm|m)', text)
    if point:
        value = Decimal(point[1]) * (100 if point[2] == 'm' else 1)
        return value, value
    match = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(cm|m)?\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*(cm|m)?', text)
    if not match:
        return None  # An unparsed nonblank depth is never an equality anchor.
    top, u1, bottom, u2 = match.groups()
    u1, u2 = u1 or u2 or 'cm', u2 or u1 or 'cm'
    pair = tuple(Decimal(v) * (100 if u == 'm' else 1) for v, u in ((top, u1), (bottom, u2)))
    return pair if pair[0] <= pair[1] else None


def basis_tags(row):
    normalized = dict(row, outcome=str(row.get('outcome') or '').replace('_', ' '),
        measurement_basis=str(row.get('measurement_basis') or '').replace('_', ' '))
    return tuple(sorted(set(measurement(normalized, outcome_id(row)).split('|'))))


ARM_STOPWORDS = set('and with the plot plots main sub subplot marginal mean averaged across treatment vs of under system'.split())


def arm_identity(label, crop):
    text = str(label or '')
    signs = tuple('+' if m.group() == '+' else '-' for m in re.finditer(r'\+|\u2212|(?<=\s)-', text))
    dropped = ARM_STOPWORDS | {w.casefold() for w in re.findall(r'[A-Za-z0-9]+', str(crop or ''))}
    text = re.sub(r'[A-Za-z0-9]+', lambda m: '' if m.group().casefold() in dropped else m.group(), text.replace('_', ' '))
    tokens = frozenset(w.casefold() for w in re.findall(r'[A-Za-z0-9]+', text))
    caps = r'(?<![A-Za-z0-9])[A-Z0-9]*[A-Z][A-Z0-9]*(?![A-Za-z0-9])'
    parenthesized = {w.casefold() for block in re.findall(r'\(([^)]*)\)', text) for w in re.findall(caps, block)}
    abbreviations = parenthesized or {w.casefold() for w in re.findall(caps, text)}
    return tokens, frozenset(abbreviations), signs


def arms_match(left, right, field):
    a, aa, signs_a = arm_identity(left.get(field), left.get('crop'))
    b, ab, signs_b = arm_identity(right.get(field), right.get('crop'))
    return bool(a and b and signs_a == signs_b and
        (a == b or ((a <= b or b <= a) and aa and aa == ab)))


def means_scale(left, right):
    """Only alignment uses scale equivalence; original reference values stay intact."""
    if not all(number(v) is not None for v in (*left, *right)):
        return None
    for power in (0, -1, 1, -2, 2, -3, 3):
        if all(equivalent(float(x) * 10**power, y, 'number') for x, y in zip(left, right)):
            return power
    return None


def source_identifier(row):
    found = re.findall(r'\b(table|tab\.?|figure|fig\.?)\s*([A-Za-z]?\d+[A-Za-z]?)\b', str(row.get('location', '')), re.I)
    ids = {('table' if kind.lower().startswith('tab') else 'figure', value.casefold()) for kind, value in found}
    return next(iter(ids)) if len(ids) == 1 else None


def reference_values(row, packet, answer):
    if isinstance(row.get('reference_values'), dict):
        return copy.deepcopy(row['reference_values'])
    key = row['expected_key']
    missed = next((r for r in answer.get('missed_pairs', []) if r.get('expected_key') == key), None)
    if missed:
        return copy.deepcopy(missed.get('reference_values', {}))
    pair = next((r for r in answer.get('pairs', []) if r.get('expected_key') == key and r.get('status') in ('correct', 'wrong')), None)
    if pair:
        candidate = next((r for r in packet.get('candidates', []) if r['candidate_id'] == pair['candidate_id']), None)
        values = copy.deepcopy(candidate.get('values', {})) if candidate else {}
        values.update(pair.get('correct_values', {}))
        return values
    return {}


def printed_mean(values, side):
    # Prefer explicitly reported values; candidate standardized means are the
    # contract's fallback. A nonnumeric printed token does not count as absent.
    for key in (side + '_mean_reported', side + '_mean', side + '_mean_value'):
        if key in values and values[key] not in (None, ''):
            return values[key]
    observation = values.get(side + '_observation', {})
    if isinstance(observation, dict) and observation.get('mean_value') not in (None, ''):
        return observation['mean_value']
    nested = values.get(side, {})
    if isinstance(nested, dict):
        for key in ('mean', 'mean_value'):
            if nested.get(key) not in (None, ''):
                return nested[key]
    return values.get(side + '_mean_standard')


def descriptors(packet, answer):
    out = {}
    for row in effective_expected(packet, answer):
        ref = reference_values(row, packet, answer)
        means = [printed_mean(ref, s) for s in ('treatment', 'control')]
        pair = next((p for p in answer.get('pairs', []) if p.get('expected_key') == row['expected_key']), {})
        for i, side in enumerate(('treatment', 'control')):
            field = side + '_mean_standard'
            if field in pair.get('correct_values', {}):
                means[i] = pair['correct_values'][field]
        out[row['expected_key']] = dict(comparison=copy.deepcopy(row), reference_values=ref,
            means=tuple(means), signature=dimension_signature(row))
    return out


def dimension_signature(row):
    depth = depth_cm(row.get('depth'))
    if depth is None:
        return None
    return outcome_id(row), basis_tags(row), years(row), depth, canon(row.get('aggregation_basis'))


def anchor_basis(left, right):
    a, b = left['comparison'], right['comparison']
    dims_a = left['signature'] if 'signature' in left else dimension_signature(a)
    dims_b = right['signature'] if 'signature' in right else dimension_signature(b)
    if dims_a is None or dims_a != dims_b:
        return None
    ma, mb = left['means'], right['means']
    if all(number(v) is not None for v in (*ma, *mb)):
        return 'values' if means_scale(ma, mb) is not None else None
    source_a, source_b = source_identifier(a), source_identifier(b)
    if (a.get('physical_page') is not None and str(a['physical_page']) == str(b.get('physical_page'))
            and source_a is not None and source_a == source_b
            and all(arms_match(a, b, field) for field in ('treatment_label', 'control_label'))):
        return 'page_figure_arms'
    return None


def align_paper(pid, packets, answers):
    desc = {c: descriptors(packets[c], answers[c]) for c in CHECKERS}
    nodes = {(c, key) for c in CHECKERS for key in desc[c]}
    graph = defaultdict(set)
    candidate_maps = {c: {a['candidate_id']: a['expected_key'] for a in answers[c].get('pairs', [])
        if a.get('status') in ('correct', 'wrong') and a.get('expected_key') in desc[c]} for c in CHECKERS}
    for candidate in sorted(set(candidate_maps['gpt']) & set(candidate_maps['gemini'])):
        a, b = (('gpt', candidate_maps['gpt'][candidate]), ('gemini', candidate_maps['gemini'][candidate]))
        graph[a].add(b)
        graph[b].add(a)
    records, assigned = [], set()

    def add(members, basis, **extra):
        members = sorted(members)
        shared = 'sc_' + digest({'paper_id': pid, 'members': members})[:24]
        records.append(dict(shared_id=shared, member_keys={c: [k for cc, k in members if cc == c] for c in CHECKERS},
                            link_basis=basis, **extra))
        assigned.update(members)

    for node in sorted(graph):
        if node in assigned:
            continue
        component, pending = set(), [node]
        while pending:
            current = pending.pop()
            if current not in component:
                component.add(current)
                pending.extend(graph[current] - component)
        if any(sum(c == checker for c, _ in component) > 1 for checker in CHECKERS):
            conflict_id = 'conflict_' + digest(sorted(component))[:20]
            # Do not merge any keys in a conflict, even across checkers.
            for member in sorted(component):
                add([member], 'conflict', conflict_group=conflict_id, alignment_flag='alignment_conflict')
        else:
            add(component, 'candidate')

    remaining = {c: sorted(k for cc, k in nodes - assigned if cc == c) for c in CHECKERS}
    possibilities = defaultdict(list)
    edges = {}
    by_dimensions = defaultdict(list)
    for gb in remaining['gemini']:
        signature = desc['gemini'][gb]['signature']
        if signature is not None:
            by_dimensions[signature].append(gb)
    for ga in remaining['gpt']:
        for gb in by_dimensions.get(desc['gpt'][ga]['signature'], []):
            basis = anchor_basis(desc['gpt'][ga], desc['gemini'][gb])
            if basis:
                a, b = ('gpt', ga), ('gemini', gb)
                possibilities[a].append(b)
                possibilities[b].append(a)
                edges[(a, b)] = basis
    # Mutual uniqueness is assessed on the full graph, never by greedy removal.
    for (a, b), basis in sorted(edges.items()):
        if len(possibilities[a]) == len(possibilities[b]) == 1:
            extra = dict(value_scale_power_gpt_to_gemini=means_scale(desc[a[0]][a[1]]['means'], desc[b[0]][b[1]]['means'])) if basis == 'values' else {}
            add([a, b], basis, **extra)
    for node in sorted(nodes - assigned):
        ambiguous = bool(possibilities[node])
        add([node], 'ambiguous' if ambiguous else 'unlinked',
            **({'alignment_flag': 'ambiguous_alignment',
                'possible_partners': [dict(checker=c, expected_key=k) for c, k in sorted(possibilities[node])]}
               if ambiguous else {}))
    records.sort(key=lambda r: r['shared_id'])
    lookup = {c: {} for c in CHECKERS}
    for row in records:
        for c in CHECKERS:
            for key in row['member_keys'][c]:
                lookup[c][key] = row['shared_id']
    return dict(paper_id=pid, comparisons=records, key_to_shared=lookup)


def alignment_counts(paper):
    counts = Counter()
    for row in paper['comparisons']:
        basis = row['link_basis']
        if basis == 'unlinked':
            basis += '_gpt_only' if row['member_keys']['gpt'] else '_gemini_only'
        counts[basis] += 1
    return {k: counts[k] for k in ('candidate', 'values', 'page_figure_arms', 'unlinked_gpt_only', 'unlinked_gemini_only', 'conflict', 'ambiguous')}


def write_alignment(papers, packets, answers, output):
    output = Path(output)
    write(output / 'crosswalk.json', dict(version=VERSION, seed=SEED, papers=papers,
        id_unit='One shared ID per linked pair of keys; conflict and ambiguous keys remain separate singletons.'))
    descriptions = {pid: {c: descriptors(packets[pid][c], answers[pid][c]) for c in CHECKERS} for pid in sorted(papers)}
    strata = defaultdict(list)
    for pid, paper in sorted(papers.items()):
        for row in paper['comparisons']:
            if row['link_basis'] == 'values':
                strata['values'].append((pid, row))
            elif row['link_basis'] in ('unlinked', 'ambiguous'):
                side = 'gpt' if row['member_keys']['gpt'] else 'gemini'
                strata[side + '_only'].append((pid, row))
    rng = random.Random(SEED)
    audit = []
    for stratum in ('values', 'gpt_only', 'gemini_only'):
        pool = sorted(strata[stratum], key=lambda p: (p[0], p[1]['shared_id']))
        rng.shuffle(pool)
        for pid, record in pool[:10]:
            chosen, nearest_side = {}, None
            for c in CHECKERS:
                keys = record['member_keys'][c]
                chosen[c] = descriptions[pid][c][keys[0]] if keys else None
            if not all(chosen.values()):
                own = next(c for c in CHECKERS if chosen[c])
                other = next(c for c in CHECKERS if c != own)
                base = chosen[own]['comparison']
                candidates = [r for r in descriptions[pid][other].values()
                    if outcome_id(r['comparison']) == outcome_id(base) and years(r['comparison']) == years(base)]
                def distance(row):
                    comp = row['comparison']
                    differences = sum(canon(base.get(k)) != canon(comp.get(k)) for k in DIMENSIONS)
                    page_distance = abs((base.get('physical_page') or 0) - (comp.get('physical_page') or 0))
                    return differences, page_distance, comp['expected_key']
                if candidates:
                    chosen[other] = min(candidates, key=distance)
                    nearest_side = other
            entry = dict(stratum=stratum, paper_id=pid, shared_id=record['shared_id'], link_basis=record['link_basis'],
                         value_scale_power_gpt_to_gemini=record.get('value_scale_power_gpt_to_gemini'),
                         nearest_only_checker=nearest_side,
                         nearest_rule='same outcome/year; fewest unequal canonical dimensions, then page distance, then key')
            for c in CHECKERS:
                descriptor = chosen[c] or {}
                comp = descriptor.get('comparison', {})
                for field in ('expected_key', 'ontology_id', *DIMENSIONS, *EVIDENCE):
                    entry[c + '_' + field] = comp.get(field)
                entry[c + '_reference_values'] = descriptor.get('reference_values')
            audit.append(entry)
    csvfile(output / 'alignment_audit.csv', audit)
    write(output / 'summary.json', dict(total=dict(sum((Counter(alignment_counts(p)) for p in papers.values()), Counter())),
        per_paper={pid: alignment_counts(p) for pid, p in papers.items()}, audit_rows=len(audit)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--route-root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    from step2_common import checked_manifest
    checked_manifest(args.route_root)
    routed = read(args.route_root / 'routing.json')
    aligned = {pid: align_paper(pid, routed['packets'][pid], routed['answers'][pid]) for pid in routed['selected_paper_ids']}
    if 'alignment' in routed and aligned != routed['alignment']:
        raise ValueError('Alignment changed since routing')
    write_alignment(aligned, routed['packets'], routed['answers'], args.output)


if __name__ == '__main__':
    main()
