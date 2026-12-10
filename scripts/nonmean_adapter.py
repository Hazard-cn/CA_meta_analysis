"""Lossless adapters for legacy non-mean evidence, never arm mean/SD inputs.

Typed values describe the already retained text. They do not certify source
identity, a probability convention, independent replication, or analysis use.
"""
import json
import re
from decimal import Decimal
from pathlib import Path
from automation_contract import csv_rows, digest, safe_file

FILES = {'root_distribution_source_results.csv': 'source_occurrence_id',
         'root_absolute_contrast_results.csv': 'result_id'}
NUM = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)'


def number(text):
    value = Decimal(text)
    if not value.is_finite():
        raise ValueError('finite scalar required')
    return str(value)


def quantity(raw):
    """Full matches only: partial numeric substrings never count as a value."""
    text = raw.strip().replace('−', '-')
    m = re.fullmatch(fr'({NUM})\s*(?:to|–)\s*({NUM})', text)
    if m:
        if Decimal(m[1]) > Decimal(m[2]):
            return None
        return {'kind': 'range', 'lower': number(m[1]), 'upper': number(m[2])}
    m = re.fullmatch(fr'(∼|~|about\s+|around\s+|more than\s+|below\s+|>|<|≥|≤)?\s*({NUM})(%)?', text)
    if not m:
        return None
    marker = (m[1] or '').strip()
    result = {'kind': 'scalar', 'value': number(m[2]),
              'approximate': marker in {'∼', '~', 'about', 'around'}}
    if marker in {'more than', 'below', '>', '<', '≥', '≤'}:
        result['operator'] = {'more than': '>', 'below': '<'}.get(marker, marker)
    if m[3]:
        if not 0 <= Decimal(m[2]) <= 100:
            return None
        result['unit'] = 'percent'
        result['fraction'] = str(Decimal(m[2]) / 100)
    return result


def parse_record(row, filename):
    raw = row.get('value_raw', '')
    if filename == 'root_absolute_contrast_results.csv':
        # value_reported is a retained explicit field, not a substring guess.
        q = quantity(row.get('value_reported', ''))
        declared = row.get('faithful_result_type') or row.get('result_type')
        if declared not in {'absolute_contrast', 'range_of_absolute_contrasts'}:
            return None
        if q is None:
            # Strip a currency prefix only when the retained unit explicitly
            # names that same currency. Preserve range endpoints, never midpoint.
            candidate = raw
            if candidate.startswith('US$ ') and row.get('unit_reported', '').startswith('US$ '):
                candidate = candidate[4:]
            q = quantity(candidate)
        if q is None or q.get('unit') == 'percent':
            return None
        if declared == 'range_of_absolute_contrasts' and q['kind'] != 'range':
            return None
        if row.get('statistic_shape') == 'reported_range':
            if q['kind'] != 'range' or (q['lower'], q['upper']) != (row.get('value_lower'), row.get('value_upper')):
                return None
        q['approximate'] = row.get('approximate') == 'yes'
        return {'result_type': 'range_of_absolute_differences' if q['kind'] == 'range' else 'absolute_difference', 'quantity': q,
                'unit_reported': row.get('unit_reported', ''),
                'reference_raw': row.get('comparison_reference', ''),
                'treatment_scope_raw': row.get('treatment_scope_id', ''),
                'identity_status': 'retained_unresolved_no_arm_assignment'}
    label = row.get('statistic', '')
    q = quantity(raw)
    result = {'quantity': q, 'unit_reported': row.get('unit_reported', ''),
              'conditioning': None, 'probability_convention': 'not_inferred'}
    if label == 'IQR' and q and q['kind'] == 'scalar' and Decimal(q['value']) >= 0:
        result['result_type'] = 'interquartile_range'
    elif label == 'profit range' and q and q['kind'] == 'range':
        result['result_type'] = 'range'
    elif (m := re.fullmatch(r'profit at (\d+(?:\.\d+)?)% probability', label)) and q:
        condition = quantity(m[1] + '%')
        if condition is None:
            return None
        result.update(result_type='conditional_profit', conditioning={'variable': 'reported_probability', **condition})
    elif (m := re.fullmatch(r'profit at probability (≤|<|>|≥)(\d+(?:\.\d+)?)%', label)) and q:
        condition = quantity(m[1] + m[2] + '%')
        if condition is None:
            return None
        result.update(result_type='conditional_profit', conditioning={'variable': 'reported_probability', **condition})
    elif (m := re.fullmatch(fr'probability at (?:(?P<a>{NUM}) profit|profit (?P<op>[<>≤≥])(?P<b>{NUM}))', label)) and q and q.get('unit') == 'percent':
        result.update(result_type='conditional_probability', conditioning={'variable': 'profit', 'value': number(m['a'] or m['b']), 'operator': m['op'] or '='})
    elif label in {'higher profit frequency', 'similar profit frequency'} and q and q.get('unit') == 'percent':
        result.update(result_type='frequency', comparison_raw=label)
    elif label == 'probability threshold' and (m := re.fullmatch(fr'below ({NUM})% around US\$({NUM})', raw)):
        q = quantity('below ' + m[1] + '%')
        if q is None:
            return None
        result.update(result_type='conditional_probability', quantity=q,
                      conditioning={'variable': 'profit', 'value': number(m[2]), 'approximate': True, 'currency': 'US$'})
    else:
        return None
    return result


def build_registry(folder):
    records = []
    for filename, key in FILES.items():
        path = Path(folder) / filename
        if not path.exists():
            continue
        seen = set()
        for row in csv_rows(path):
            identifier = row.get(key)
            if not identifier or identifier in seen:
                raise ValueError(filename + ': missing or duplicate source ID')
            seen.add(identifier)
            parsed = parse_record(row, filename)
            records.append({'source_file': filename, 'source_file_sha256': digest(path),
                            'source_record_id': identifier, 'source_record': row,
                            'typed_result': parsed,
                            'representation_status': 'structured' if parsed else 'unparsed_retained',
                            'source_accuracy_verified': False, 'analysis_ready': False,
                            'core_link': None})
    return {'format': 'ca_nonmean_adapter_1', 'records': records,
            'scope': 'Lossless representation only; no mean, SD, identity or probability convention inferred.'}


def validate_registry(folder):
    path = Path(folder) / 'structured_nonmean_results.json'
    if not path.exists():
        return []
    try:
        saved = json.loads(path.read_text(encoding='utf-8-sig'))
        for row in saved['records']:
            safe_file(folder, row['source_file'])
        return [] if saved == build_registry(folder) else ['structured nonmean registry differs from retained source records or deterministic parsing']
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return ['structured nonmean registry invalid: ' + str(exc)]
