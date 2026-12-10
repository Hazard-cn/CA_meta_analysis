"""Registry loading and exact, auditable legacy translation. No tier policy here."""
from pathlib import Path
import csv
import logging
import yaml
from functools import lru_cache

BASE = Path(__file__).resolve().parents[2] / 'production_extraction'
LOGGER = logging.getLogger('extraction.flags')


def config_error(message):
    raise ValueError(message)


def load_registry(path=BASE / 'config/flag_registry.yaml'):
    data = yaml.safe_load(Path(path).read_text(encoding='utf-8-sig'))
    flags = {item['code']: item for item in data['flags']}
    if len(flags) != len(data['flags']):
        config_error('Invalid registry: duplicate flag code')
    resolved = set()
    for name, tier in data['tiers'].items():
        if tier['requires'] and tier['requires'] not in resolved:
            config_error('Invalid registry: tier dependency order')
        if set(tier['blocked_by_codes']) - flags.keys():
            config_error('Invalid registry: unregistered tier blocker')
        resolved.add(name)
    return data, flags


REGISTRY, FLAGS = load_registry()
LEGACY = {}
for _flag in FLAGS.values():
    for _name in _flag.get('legacy', []):
        LEGACY.setdefault(_name, []).append(_flag['code'])


def validate_codes(codes):
    unknown = set(codes) - FLAGS.keys()
    if unknown:
        config_error('Unregistered flag codes: ' + ', '.join(sorted(unknown)))
    return sorted(set(codes))


def emit(record, code, reason=''):
    validate_codes([code])
    record['flag_codes'] = sorted(set(record.get('flag_codes', [])) | {code})
    if reason:
        record.setdefault('flag_reasons', {}).setdefault(code, [])
        if reason not in record['flag_reasons'][code]:
            record['flag_reasons'][code].append(reason)
    return record


def exception_flag(record, code, exc):
    emit(record, code, str(exc))
    LOGGER.warning('%s record=%s %s', code,
                   record.get('arm_observation_id', record.get('record_id', '')), exc)


def legacy_codes(name, record=None):
    record = record or {}
    if name == 'dispersion_missing_or_unclear':
        return ['W04' if record.get('uncertainty_value') is None else 'W02']
    return LEGACY.get(name, [])[:]


@lru_cache(maxsize=4)
def exact_quality_lookup(path=BASE / 'config/quality_flag_lookup.csv'):
    if not path.exists():
        return {}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    result = {}
    for row in rows:
        if row['quality_flag'] in result:
            config_error('Duplicate quality lookup string: ' + row['quality_flag'])
        result[row['quality_flag']] = validate_codes(row['flag_codes'].split('|') if row['flag_codes'] else [])
    return result


def apply_quality_lookup(record):
    lookup = exact_quality_lookup()
    for text in record.get('quality_flags', []):
        for code in lookup.get(text, []):
            emit(record, code, 'Exact quality lookup: ' + text)
        if text not in lookup:
            notes = record.setdefault('unmapped_quality_notes', [])
            if text not in notes:
                notes.append(text)
    return record


def row_validation_flag(record):
    if record.get('local_validation_errors'):
        emit(record, 'H12', '; '.join(map(str, record['local_validation_errors'])))
    return record


def unmapped_notes(records):
    lookup = exact_quality_lookup()
    groups = {}
    for record in records:
        for note in set(record.get('quality_flags', [])) - lookup.keys():
            group = groups.setdefault(note, {'papers': set(), 'rows': set()})
            group['papers'].add(record.get('paper_id', ''))
            group['rows'].add(record.get('record_id', record.get('arm_observation_id', '')))
    return [dict(quality_flag=note, papers='|'.join(sorted(group['papers'])), rows=len(group['rows']),
                 example_record_id=min(group['rows'])) for note, group in sorted(groups.items())]
