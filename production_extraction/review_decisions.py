"""Persistent human review data, exact IDs/fingerprints, and queue export."""
from pathlib import Path
import csv
import hashlib
import json
from flag_rules import BASE, FLAGS, emit, validate_codes, config_error

ELIGIBILITY_COLUMNS = ('scope', 'target_id', 'fingerprint', 'decision', 'reason', 'decided_by', 'date')
RECORD_COLUMNS = ('paper_id', 'record_id', 'fingerprint', 'flag_codes', 'decision', 'reason', 'reviewer', 'decision_date')
RECORD_QUEUE_COLUMNS = ('group_id', 'paper_id', 'record_id', 'fingerprint', 'flag_codes', 'blocks', 'scope', 'source_id', 'source_pdf_page', 'table_figure_id',
                 'reason', 'reviewer', 'decision', 'decision_date')
QUEUE_COLUMNS = ('group_id', 'paper_id', 'flag_code', 'blocks', 'scope', 'source_id', 'source_pdf_pages',
                 'n_records', 'example_reason', 'reviewer', 'decision', 'decision_date')


def read_csv(path):
    path = Path(path)
    if not path.exists():
        return []
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def fingerprint(record, scope):
    if scope in ('observation', 'pair'):
        keys = ('source_pdf_sha256', 'table_figure_id', 'source_row_index', 'source_column_index', 'source_region_id',
                'site_name_reported', 'measurement_basis', 'crop_name', 'crop', 'arm_label_reported',
                'treatment_arm_label', 'control_arm_label',
                'outcome_domain', 'outcome_metric', 'measurement_year', 'year', 'season_label', 'season',
                'soil_depth_top_cm', 'soil_depth_bottom_cm', 'mean_value', 'treatment_mean_raw', 'control_mean_raw')
        text = json.dumps([record.get(key) for key in keys], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(text.encode('utf8')).hexdigest()
    return '|'.join(str(record.get(key, '') or '') for key in ('site_name', 'start_year', 'design_type'))


def initialize_decisions(folder=BASE / 'decisions'):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for name, columns in (('eligibility_decisions.csv', ELIGIBILITY_COLUMNS), ('record_decisions.csv', RECORD_COLUMNS)):
        path = folder / name
        if not path.exists():
            with path.open('w', encoding='utf-8-sig', newline='') as stream:
                csv.writer(stream).writerow(columns)


def resolve(row, records, id_key):
    matches = [r for r in records if r.get(id_key) == row.get('target_id', row.get('record_id'))]
    if len(matches) == 1:
        return matches[0], 'id'
    matches = [r for r in records if row.get('fingerprint') and r.get('fingerprint') == row['fingerprint']]
    return (matches[0], 'fingerprint') if len(matches) == 1 else (None, 'orphaned')


def apply_decisions(papers, observations, pairs, folder=BASE / 'decisions', eligibility=None, reviews=None, requests_out=None):
    """Batch-wide matching avoids declaring another paper's decision orphaned."""
    initialize_decisions(folder)
    eligibility = read_csv(Path(folder) / 'eligibility_decisions.csv') if eligibility is None else eligibility
    reviews = read_csv(Path(folder) / 'record_decisions.csv') if reviews is None else reviews
    targets = {'paper': [], 'experiment': [], 'comparison': []}
    for pid, inv in papers.items():
        targets['paper'].append({'paper_id': pid, 'fingerprint': inv.get('paper', {}).get('source_pdf_sha256', '')})
        for scope, key in (('experiment', 'experiments'), ('comparison', 'comparisons')):
            for record in inv.get(key, []):
                targets[scope].append({**record, 'paper_id': pid, 'fingerprint': fingerprint(record, scope)})
    resolved, orphaned = {}, []
    for index, row in enumerate(eligibility):
        scope = row['scope']
        if scope not in targets or row['decision'] not in ('include', 'exclude', 'secondary'):
            config_error('Invalid eligibility decision configuration')
        target, method = resolve(row, targets[scope], scope + '_id')
        if target is None:
            orphaned.append(emit({'paper_id': '', 'record_id': 'eligibility:' + str(index + 1),
                                  'scope': scope, 'source_id': row['target_id'], 'decision_source': row}, 'R18', 'Unmatched eligibility target: ' + row['target_id']))
            continue
        resolved[(scope, target['paper_id'], target[scope + '_id'])] = {**row, 'matched_by': method}
    for pair in pairs:
        pair['flag_codes'] = [code for code in pair.get('flag_codes', []) if code != 'R13']
        pair['eligibility_decision'] = ''
        pair.pop('eligibility_decision_source', None)
        for scope in ('paper', 'experiment', 'comparison'):
            decision = resolved.get((scope, pair['paper_id'], pair.get(scope + '_id')))
            if decision:
                pair['eligibility_decision'] = decision['decision']
                pair['eligibility_decision_source'] = decision
    for request in read_csv(Path(folder) / 'eligibility_review.csv'):
        scope = request['scope']
        if scope not in targets: config_error('Invalid eligibility review scope')
        target, method = resolve(request, targets[scope], scope + '_id')
        if target is None:
            orphaned.append(emit({'paper_id': '', 'record_id': 'eligibility_review:' + request['target_id'],
                                  'scope': scope, 'source_id': request['target_id'], 'decision_source': request}, 'R18', 'Unmatched eligibility review request'))
            continue
        if (scope, target['paper_id'], target[scope + '_id']) in resolved:
            continue
        review = emit(dict(paper_id=target['paper_id'], record_id=target[scope + '_id'],
                           scope=scope, source_id=target[scope + '_id'], fingerprint=target['fingerprint']), 'R13', request['reason'])
        if requests_out is not None and not any(r['paper_id'] == review['paper_id'] and r['scope'] == scope and r['source_id'] == review['source_id'] for r in requests_out):
            requests_out.append(review)
        for pair in pairs:
            if pair['paper_id'] == target['paper_id'] and pair.get(scope + '_id') == target[scope + '_id']:
                if not pair['eligibility_decision']: pair['eligibility_decision'] = 'pending'
    records = observations + pairs
    for record in records:
        record['record_id'] = record.get('pair_id', record.get('arm_observation_id'))
        record['fingerprint'] = fingerprint(record, 'pair' if 'pair_id' in record else 'observation')
        record.pop('review_decision', None)
        record.pop('observation_review_excluded', None)
        record['review_decisions_by_flag'] = {}
    for index, row in enumerate(reviews):
        codes = validate_codes(row.get('flag_codes', '').split('|') if row.get('flag_codes') else [])
        if row.get('decision', '') not in ('', 'confirmed', 'corrected', 'excluded'):
            config_error('Invalid record decision configuration')
        pool = [r for r in records if not row.get('paper_id') or row['paper_id'] == r['paper_id']]
        target, method = resolve(row, pool, 'record_id')
        if target is None:
            orphaned.append(emit({'paper_id': row.get('paper_id', ''), 'record_id': 'review:' + str(index + 1),
                                  'scope': 'record', 'source_id': row['record_id'], 'decision_source': row}, 'R18', 'Unmatched review target: ' + row['record_id']))
            continue
        for code in codes:
            emit(target, code, row.get('reason', ''))
        for code in codes or ['record']:
            target['review_decisions_by_flag'][code] = {**row, 'matched_by': method}
        states = [r['decision'] for r in target['review_decisions_by_flag'].values()]
        target['review_decision'] = next((state for state in ('excluded', 'corrected', 'confirmed') if state in states), '')
        target['review_decision_source'] = {**row, 'matched_by': method}
        # A "corrected" decision does not erase a condition. The source tables
        # must contain the correction and the gate must be rebuilt from them.
    index = {r.get('arm_observation_id'): r for r in observations}
    for pair in pairs:
        for key in ('treatment_observation_id', 'control_observation_id'):
            row = index.get(pair.get(key), {})
            for code in row.get('flag_codes', []): emit(pair, code)
            if row.get('review_decision') == 'excluded':
                pair['observation_review_excluded'] = True
    return orphaned


def default_filter(pair, peers=()):
    allowed = pair.get('aggregation_level') == 'cell'
    level = pair.get('aggregation_level')
    if level in ('marginal', 'multi_year_mean'):
        def key(p):
            trace = p.get('contrast_route_inputs', {})
            return tuple(p.get(k) for k in ('paper_id', 'experiment_id', 'outcome_metric', 'crop', 'soil_depth_top_cm', 'soil_depth_bottom_cm')) + tuple(
                trace.get(side, {}).get('tillage_category') for side in ('treatment', 'control'))
        def same_time(other):
            # Structured year/season only. Empty values denote no single period.
            year, season = pair.get('year'), pair.get('season')
            if not year and not season: return True
            return bool((not year or year == other.get('year')) and (not season or season == other.get('season')))
        allowed = not any(other.get('mean_tier_pass') and key(other) == key(pair)
                          and other.get('aggregation_level') in (('cell',) if level == 'marginal' else ('cell', 'marginal'))
                          and (level == 'multi_year_mean' or same_time(other)) for other in peers)
    return bool(pair.get('mean_tier_pass') and allowed
                and 'R01' not in pair.get('flag_codes', [])
                and pair.get('eligibility_decision') not in ('exclude', 'secondary')
                and not pair.get('observation_review_excluded')
                and pair.get('review_decision') != 'excluded')


def review_queue(records):
    result = []
    for record in records:
        record_id = record.get('record_id', record.get('pair_id', record.get('arm_observation_id', '')))
        for code in validate_codes(record.get('flag_codes', [])):
            if not FLAGS[code]['queue']:
                continue
            reasons = record.get('flag_reasons', {}).get(code, [])
            if code == 'R17' and reasons == ['schema_pending']:
                continue
            provenance = record.get('provenance', record.get('treatment_provenance', [])) + record.get('control_provenance', [])
            pages = sorted({str(p.get('physical_page', p.get('source_pdf_page', ''))) for p in provenance} - {''})
            source = record.get('source_id', record_id) if code in ('R13', 'R18') else record.get('table_figure_id') or 'paper'
            scope = record.get('scope', 'record') if code in ('R13', 'R18') else 'source' if source != 'paper' else 'paper'
            gid = hashlib.sha256(json.dumps([record.get('paper_id', ''), code, source], ensure_ascii=False).encode()).hexdigest()[:20]
            by_flag = record.get('review_decisions_by_flag', {})
            decision = by_flag.get(code, by_flag.get('record', {}))
            result.append(dict(group_id=gid, paper_id=record.get('paper_id', ''), record_id=record_id,
                               fingerprint=record.get('fingerprint', fingerprint(record, 'pair' if 'pair_id' in record else 'observation')),
                               flag_codes=code, scope=scope, source_id=source,
                               blocks=FLAGS[code]['blocks'], source_pdf_page='|'.join(pages),
                               table_figure_id=record.get('table_figure_id', ''),
                               reason='; '.join(record.get('flag_reasons', {}).get(code, [FLAGS[code]['trigger']])).replace('\n', ' '),
                               reviewer=decision.get('reviewer',''), decision=decision.get('decision',''), decision_date=decision.get('decision_date','')))
    return result


def grouped_review_queue(record_rows):
    groups = {}
    for row in record_rows:
        group = groups.setdefault(row['group_id'], dict(group_id=row['group_id'], paper_id=row['paper_id'],
            flag_code=row['flag_codes'], blocks=row['blocks'], scope=row['scope'], source_id=row['source_id'],
            source_pdf_pages=set(), n_records=0, example_reason=row['reason'], reviewer='', decision='', decision_date=''))
        group['n_records'] += 1
        group['source_pdf_pages'].update(filter(None, row['source_pdf_page'].split('|')))
    for group in groups.values(): group['source_pdf_pages'] = '|'.join(sorted(group['source_pdf_pages']))
    return list(groups.values())


def write_decision_rows(path, rows, columns):
    with Path(path).open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader(); writer.writerows({key: row.get(key, '') for key in columns} for row in rows)


def expand_queue_decisions(delivery, folder=BASE / 'decisions'):
    """Expand the saved, fingerprinted review snapshot before rebuilding it."""
    initialize_decisions(folder)
    groups = {r['group_id']: r for r in read_csv(Path(delivery) / 'review_queue.csv')}
    existing = read_csv(Path(folder) / 'record_decisions.csv')
    eligibility = read_csv(Path(folder) / 'eligibility_decisions.csv')
    decisions = {(r['paper_id'], r['record_id'], r['flag_codes']): r for r in existing}
    eligibility_index = {(r['scope'], r['target_id']): r for r in eligibility}
    for row in read_csv(Path(delivery) / 'review_queue_records.csv'):
        group = groups.get(row['group_id'], {})
        action = group.get('decision', '')
        if action not in ('', 'accept_all', 'exclude_all', 'per_record'):
            config_error('Invalid group decision: ' + action)
        decision = {'accept_all': 'confirmed', 'exclude_all': 'excluded'}.get(action, row.get('decision', '') if action in ('', 'per_record') else '')
        if not decision: continue
        actor = group if action in ('accept_all', 'exclude_all') else row
        if row['flag_codes'] == 'R18':
            config_error('R18 has no resolved target: correct the original decision ID or fingerprint before applying it')
        if row['flag_codes'] == 'R13':
            if decision not in ('confirmed', 'excluded'):
                config_error('R13 correction belongs in eligibility_decisions.csv')
            eligibility_index[(row['scope'], row['source_id'])] = dict(scope=row['scope'], target_id=row['source_id'],
                fingerprint=row['fingerprint'], decision='include' if decision == 'confirmed' else 'exclude',
                reason='Reviewed eligibility group ' + row['group_id'], decided_by=actor.get('reviewer', ''), date=actor.get('decision_date', ''))
            continue
        key = row['paper_id'], row['record_id'], row['flag_codes']
        decisions[key] = dict(paper_id=row['paper_id'], record_id=row['record_id'], fingerprint=row['fingerprint'],
            flag_codes=row['flag_codes'], decision=decision, reason='Review group ' + row['group_id'],
            reviewer=actor.get('reviewer', ''), decision_date=actor.get('decision_date', ''))
    if list(decisions.values()) != existing:
        write_decision_rows(Path(folder) / 'record_decisions.csv', decisions.values(), RECORD_COLUMNS)
    if list(eligibility_index.values()) != eligibility:
        write_decision_rows(Path(folder) / 'eligibility_decisions.csv', eligibility_index.values(), ELIGIBILITY_COLUMNS)
