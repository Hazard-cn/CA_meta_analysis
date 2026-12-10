"""Persistent human review data, exact IDs/fingerprints, and queue export."""
from pathlib import Path
import csv
import hashlib
import json
from flag_rules import BASE, FLAGS, emit, validate_codes, config_error

ELIGIBILITY_COLUMNS = ('scope', 'target_id', 'fingerprint', 'decision', 'reason', 'decided_by', 'date')
RECORD_COLUMNS = ('paper_id', 'record_id', 'fingerprint', 'flag_codes', 'decision', 'reason', 'reviewer', 'decision_date')
QUEUE_COLUMNS = ('paper_id', 'record_id', 'flag_codes', 'blocks', 'source_pdf_page', 'table_figure_id',
                 'reason', 'reviewer', 'decision', 'decision_date')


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


def apply_decisions(papers, observations, pairs, folder=BASE / 'decisions', eligibility=None, reviews=None):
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
                                  'decision_source': row}, 'R18', 'Unmatched eligibility target: ' + row['target_id']))
            continue
        resolved[(scope, target['paper_id'], target[scope + '_id'])] = {**row, 'matched_by': method}
    for pair in pairs:
        pair['eligibility_decision'] = ''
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
                                  'decision_source': request}, 'R18', 'Unmatched eligibility review request'))
            continue
        for pair in pairs:
            if pair['paper_id'] == target['paper_id'] and pair.get(scope + '_id') == target[scope + '_id']:
                emit(pair, 'R13', request['reason'])
    records = observations + pairs
    for record in records:
        record['record_id'] = record.get('pair_id', record.get('arm_observation_id'))
        record['fingerprint'] = fingerprint(record, 'pair' if 'pair_id' in record else 'observation')
    for index, row in enumerate(reviews):
        codes = validate_codes(row.get('flag_codes', '').split('|') if row.get('flag_codes') else [])
        if row.get('decision', '') not in ('', 'confirmed', 'corrected', 'excluded'):
            config_error('Invalid record decision configuration')
        pool = [r for r in records if not row.get('paper_id') or row['paper_id'] == r['paper_id']]
        target, method = resolve(row, pool, 'record_id')
        if target is None:
            orphaned.append(emit({'paper_id': row.get('paper_id', ''), 'record_id': 'review:' + str(index + 1),
                                  'decision_source': row}, 'R18', 'Unmatched review target: ' + row['record_id']))
            continue
        for code in codes:
            emit(target, code, row.get('reason', ''))
        target['review_decision'] = row['decision']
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


def default_filter(pair):
    return bool(pair.get('mean_tier_pass') and pair.get('aggregation_level') == 'cell'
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
            provenance = record.get('provenance', record.get('treatment_provenance', []))
            pages = sorted({str(p.get('physical_page', p.get('source_pdf_page', ''))) for p in provenance} - {''})
            result.append(dict(paper_id=record.get('paper_id', ''), record_id=record_id, flag_codes=code,
                               blocks=FLAGS[code]['blocks'], source_pdf_page='|'.join(pages),
                               table_figure_id=record.get('table_figure_id', ''),
                               reason='; '.join(record.get('flag_reasons', {}).get(code, [FLAGS[code]['trigger']])).replace('\n', ' '),
                               reviewer='', decision='', decision_date=''))
    return result
