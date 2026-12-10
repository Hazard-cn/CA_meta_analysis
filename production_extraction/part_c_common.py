"""Offline Part C types, file IO, normalization and reconciliation.

These evaluation tools do not import or modify the extraction pipeline.
"""
import csv
import hashlib
import json
import math
import unicodedata
from collections import Counter
from pathlib import Path

CHECKERS = ('gpt', 'gemini', 'claude')
STATUSES = ('ok', 'wrong', 'not_in_paper', 'should_be_unclear', 'cannot_tell')
TIER1_ARM = tuple('tillage_category residue_management rotation_temporal cover_crop_present intercrop_present n_by_crop cycle_length_years crop_establishment_method'.split())
TIER2_ARM = tuple('tillage_implement tillage_depth_cm tillage_passes_yr soil_inversion residue_retained_pct residue_cover_pct residue_amount_mg_ha weed_control_method mineral_pk_applied organic_amendment_type organic_amendment_mg_ha n_fertilizer_reported'.split())
SOC_TIER1 = tuple('soc_metric_type carbon_pool carbon_form stock_method bd_basis'.split())
COORD_PARTS = tuple('lat_deg lat_min lat_sec lon_deg lon_min lon_sec lat_hemisphere lon_hemisphere coordinates_printed place_name_for_geocoding'.split())
EXPECTED_ROWS = dict(tier1=700, coordinates=12, bd_values=73, soc_presence=25,
                     tier2_sample=124, tier2_not_assessed=753, coordinate_parts=120,
                     evidence_only=107, entity_missing=42, not_applicable=30)
EXPECTED_ITEMS = dict(tier1=209, coordinates=12, bd_values=73, soc_presence=25,
                      tier2_sample=124, season_arm=1)


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_csv(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def write_csv(path, rows, fields):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='raise')
        writer.writeheader()
        writer.writerows(rows)


def alphabetic_wrap(left, right):
    if len(left)<2 or left[-1] not in ('-', '\u00ad') or not right:
        return None
    first, second = '', ''
    for char in reversed(left[:-1]):
        if not char.isalpha():
            break
        first = char + first
    for char in right:
        if not char.isalpha():
            break
        second += char
    # Single-letter subtraction is not a wrapped word.
    return (first,second) if first and second and len(first+second)>2 else None


def normalized(text):
    """Normalize typography; preserve signs, decimals and numeric separators."""
    value = unicodedata.normalize('NFKC', str(text)).casefold()
    for char in '\u2010\u2011\u2212':
        value = value.replace(char, '-')
    value = value.replace('\r\n', '\n').replace('\r', '\n')
    lines = value.split('\n')
    joined = ''
    for line in lines:
        left, right = joined.rstrip(), line.lstrip()
        if alphabetic_wrap(left,right):
            joined = left[:-1] + right
        else:
            joined += ' ' + line
    joined = ''.join(c for i,c in enumerate(joined) if not (
        c=='\u00ad' and i>0 and i+1<len(joined) and joined[i-1].isalpha() and joined[i+1].isalpha()))
    return ' '.join(joined.split())


def quote_found(quote, page_text):
    needle = normalized(quote)
    if not needle:
        return False
    if (' ' + needle + ' ') in (' ' + normalized(page_text) + ' '):
        return True
    # Normalize a compound spelling only when one input actually wraps that
    # alphabetic word across lines. Ordinary arithmetic such as x-y stays intact.
    compounds = set()
    for text in (quote,page_text):
        value = unicodedata.normalize('NFKC',str(text)).casefold().replace('\u2010','-').replace('\u2011','-')
        lines = value.splitlines()
        for left,right in zip(lines,lines[1:]):
            words = alphabetic_wrap(left.rstrip(),right.lstrip())
            if words:
                compounds.add(words)
    haystack = normalized(page_text)
    for first,second in compounds:
        needle = needle.replace(first+'-'+second,first+second)
        haystack = haystack.replace(first+'-'+second,first+second)
    return (' ' + needle + ' ') in (' ' + haystack + ' ')


def equivalent(left, right, kind='string'):
    """r2 section 4; exact tokens, normalized strings, symmetric relative numbers.

    Numeric zero has no relative tolerance. Coordinate bounds are inclusive.
    """
    if kind == 'token':
        return type(left) is type(right) and left == right
    if kind == 'coordinates':
        if not isinstance(left, dict) or not isinstance(right, dict) or set(left) != set(right):
            return False
        if left.get('coordinate_precision') != right.get('coordinate_precision'):
            return False
        for key in left:
            if key in ('latitude', 'longitude') and left[key] not in (None, '') and right[key] not in (None, ''):
                a, b = number(left[key]), number(right[key])
                if a is None or b is None or abs(a-b) > 0.001 + 1e-12:
                    return False
            elif not equivalent(left[key], right[key]):
                return False
        return True
    if isinstance(left, dict) or isinstance(right, dict):
        return (isinstance(left, dict) and isinstance(right, dict) and set(left) == set(right)
                and all(equivalent(left[k], right[k], 'token' if k in ('coordinate_precision', 'status') else 'string') for k in left))
    if isinstance(left, list) or isinstance(right, list):
        return (isinstance(left, list) and isinstance(right, list) and len(left) == len(right)
                and all(equivalent(a, b) for a, b in zip(left, right)))
    if kind == 'number' or (isinstance(left, (int, float)) and not isinstance(left, bool)):
        a, b = number(left), number(right)
        return a is not None and b is not None and abs(a-b) <= 1e-4 * max(abs(a), abs(b))
    return type(left) is type(right) and normalized(left) == normalized(right)


def number(value):
    if isinstance(value, bool) or value is None or value == '':
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):  # except-class: probe
        return None
    return result if math.isfinite(result) else None


def value_from_csv(value):
    if value == '':
        return ''
    try:
        return json.loads(value)
    except (ValueError, TypeError):  # except-class: probe
        return value


def reconcile(crosswalk, items, expected_rows=EXPECTED_ROWS, expected_items=EXPECTED_ITEMS):
    counts = Counter(r['category'] for r in crosswalk)
    item_counts = Counter(r['category'] for r in items)
    if dict(counts) != expected_rows or dict(item_counts) != expected_items:
        raise ValueError(f'Frozen partition mismatch: rows={dict(counts)}, items={dict(item_counts)}')  # raise-class: input_integrity
    row_ids = [r['row_id'] for r in crosswalk]
    item_ids = [i['item_id'] for i in items]
    if len(row_ids) != len(set(row_ids)) or len(item_ids) != len(set(item_ids)):
        raise ValueError('Duplicate crosswalk row or item ID')  # raise-class: input_integrity
    index = {i['item_id']: i for i in items}
    for row in crosswalk:
        target = row['item_id']
        if row['category'] in EXPECTED_ITEMS and not target:
            raise ValueError('Checked row lacks an item ID')  # raise-class: input_integrity
        if target and (target not in index or row['row_id'] not in index[target]['row_ids']):
            raise ValueError('Crosswalk item membership mismatch')  # raise-class: input_integrity
    by_row = {r['row_id']: r for r in crosswalk}
    for item in items:
        if not item['row_ids'] or any(r not in by_row or by_row[r]['item_id'] != item['item_id'] for r in item['row_ids']):
            raise ValueError('Item points outside its crosswalk rows')  # raise-class: input_integrity
    return {'rows': dict(counts), 'items': dict(item_counts), 'total_rows': len(crosswalk), 'total_items': len(items)}


def packet_files(root):
    root = Path(root)
    manifest = read_json(root/'PACKET_MANIFEST.json')
    for rel, digest in manifest['files'].items():
        path = (root/rel).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file() or sha256(path) != digest:
            raise ValueError('Packet integrity failure: ' + rel)  # raise-class: input_integrity
    return manifest


def load_packets(root):
    manifest = packet_files(root)
    packets = [read_json(Path(root)/rel) for rel in manifest['paper_packets']]
    items = [item for packet in packets for item in packet['items']]
    reconcile(read_csv(Path(root)/'CROSSWALK.csv'), items)
    return packets, items
