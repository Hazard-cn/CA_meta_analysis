"""Local-only Step 2 infrastructure. Every output is confined to this tools tree."""
import csv
import hashlib
import json
import math
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parents[2]
TAG = 'refs/tags/v5.11'
CODE = REPO / 'production_extraction'
sys.path.insert(0, str(CODE))
from part_c_common import equivalent, normalized, number, quote_found, sha256

CHECKERS = ('gpt', 'gemini')
SEED = 20261130
LABELS = ('model_2of2_unverified', 'rule_resolved', 'spot_checked', 'not_assessed', 'single_checker_enumeration', 'per_checker_descriptive')
EVIDENCE = ('physical_page', 'location', 'quote')
COMPARISON_FIELDS = ('outcome', 'treatment_label', 'control_label', 'year_or_season',
                     'depth', 'table_figure', 'experiment', 'site', 'crop', 'timepoint', 'measurement_basis')
CORE = ('treatment_mean_standard', 'control_mean_standard', 'treatment_n', 'control_n',
        'treatment_sd_standard', 'control_sd_standard')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def writable(path):
    path = Path(path).resolve()
    require(path.is_relative_to(TOOLS) and path != TOOLS, 'Writes must stay under tools/: ' + str(path))
    return path


def write(path, data):
    path = writable(path)
    require(not path.exists(), 'Refusing to replace existing file: ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def textfile(path, text):
    path = writable(path)
    require(not path.exists(), 'Refusing to replace existing file: ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8', newline='')


def csvfile(path, rows, fields=None):
    fields = fields or list(dict.fromkeys(k for r in rows for k in r)) or ['paper_id']
    path = writable(path)
    require(not path.exists(), 'Refusing to replace existing file: ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='raise')
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v for k, v in row.items()})


def fresh(path):
    path = writable(path)
    require(not path.exists(), 'Output directory exists; choose a new path: ' + str(path))
    path.mkdir(parents=True)
    return path


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def ref(path):
    path = Path(path).resolve()
    return {'path': str(path), 'sha256': sha256(path)}


def check_ref(reference):
    path = Path(reference['path'])
    require(path.is_file() and sha256(path) == reference['sha256'], 'Frozen input changed: ' + str(path))
    return path


def seal(folder, **metadata):
    folder = Path(folder)
    files = {p.relative_to(folder).as_posix(): sha256(p) for p in sorted(folder.rglob('*')) if p.is_file()}
    write(folder / 'manifest.json', dict(schema_version=1, files=files, **metadata))


def checked_manifest(folder):
    folder = Path(folder).resolve()
    manifest = read(folder / 'manifest.json')
    for rel, value in manifest['files'].items():
        p = (folder / rel).resolve()
        require(p.is_relative_to(folder) and p.is_file() and sha256(p) == value, 'Packet integrity failure: ' + rel)
    for item in manifest.get('inputs', []):
        check_ref(item)
    return manifest


def tagged_identity():
    """Check all tracked Python dependencies and codebooks without changing the tag."""
    def git(*args):
        return subprocess.check_output(['git', '-C', str(REPO), *args])
    commit = git('rev-parse', TAG + '^{commit}').decode().strip()
    files = git('ls-tree', '-r', '--name-only', TAG, 'production_extraction').decode().splitlines()
    checked = {}
    names = [name for name in files if name.endswith('.py') or '/codebook/' in name or name.endswith('CODING_MANUAL.md')]
    # One read-only Git process provides exactly the same tagged blobs. Starting
    # Git once per dependency dominated the 120 local lock/build invocations.
    request = ''.join(TAG + ':' + name + '\n' for name in names).encode('utf-8')
    blobs = subprocess.check_output(['git', '-C', str(REPO), 'cat-file', '--batch'], input=request)
    offset = 0
    for name in names:
        end = blobs.index(b'\n', offset)
        header = blobs[offset:end].split()
        require(len(header) == 3 and header[1] == b'blob', 'Tagged object is not a blob: ' + name)
        size = int(header[2])
        raw = blobs[end + 1:end + 1 + size]
        require(len(raw) == size and blobs[end + 1 + size:end + 2 + size] == b'\n', 'Truncated Git object')
        offset = end + 2 + size
        # Git working trees can use CRLF while tag blobs use LF.
        actual = (REPO / name).read_bytes().replace(b'\r\n', b'\n')
        require(actual == raw.replace(b'\r\n', b'\n'), 'Tagged dependency differs: ' + name)
        checked[name] = hashlib.sha256(raw).hexdigest()
    require(offset == len(blobs), 'Unexpected Git batch output')
    return {'tag': TAG, 'commit': commit, 'dependencies': checked}


def safe_id(value):
    require(isinstance(value, str) and value and all(c.isalnum() or c in '_-.' for c in value)
            and value not in ('.', '..'), 'Unsafe paper/checker identifier')
    return value


def comparison_key(row):
    require(all(k in row for k in COMPARISON_FIELDS[:6]), 'Expected comparison missing dimensions')
    def canon(value):
        if isinstance(value, dict):
            return {k: canon(v) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [canon(v) for v in value]
        return normalized('' if value is None else value)
    return digest({k: canon(row.get(k)) for k in COMPARISON_FIELDS})[:24]


def evidence_errors(claim, packet, folder):
    if not isinstance(claim, dict):
        return ['claim_not_object']
    errors = []
    page = claim.get('physical_page')
    if type(page) is not int or not 1 <= page <= packet['page_count']:
        errors.append('page_out_of_range_or_missing')
    if not isinstance(claim.get('location'), str) or not claim['location'].strip():
        errors.append('location_missing')
    quote = claim.get('quote')
    if not isinstance(quote, str) or not quote.strip():
        errors.append('quote_missing')
    elif len(quote.split()) > 40:
        errors.append('quote_over_40_words')
    elif type(page) is int and 1 <= page <= packet['page_count']:
        if not quote_matches(claim, packet, folder):
            errors.append('quote_not_on_page')
    return errors


def quote_matches(claim, packet, folder):
    """Return actual matching layers on the cited page, using tagged normalization."""
    if not isinstance(claim, dict):
        return []
    page, quote = claim.get('physical_page'), claim.get('quote')
    if (type(page) is not int or not 1 <= page <= packet['page_count']
            or not isinstance(quote, str) or not quote.strip() or len(quote.split()) > 40):
        return []
    info = packet['pages'][page - 1]
    require(info['physical_page'] == page, 'Packet page ordering mismatch')
    folder = Path(folder).resolve()
    matches = []
    for layer, key in (('native', 'text_file'), ('ocr', 'ocr_text_file')):
        if not info.get(key):
            continue
        path = (folder / info[key]).resolve()
        require(path.is_relative_to(folder), 'Source text path escapes packet')
        if quote_found(quote, path.read_text(encoding='utf-8-sig')):
            matches.append(dict(text_source=layer, text_file=info[key], sha256=sha256(path)))
    return matches


def evidence(row):
    return {k: row[k] for k in EVIDENCE if k in row}


def semantic(value):
    if isinstance(value, dict):
        return {k: semantic(v) for k, v in value.items() if k not in (*EVIDENCE, 'sections_searched', 'checker', 'completed_at', 'minutes')}
    if isinstance(value, list):
        return [semantic(v) for v in value]
    return value


TOKEN_FIELDS = {'status', 'eligibility', 'effect_defect', 'tillage_category', 'residue_management',
                'rotation_temporal', 'cover_crop_present', 'intercrop_present', 'mineral_pk_applied',
                'cointerventions_balanced', 'crop_establishment_method', 'coordinate_precision', 'missing_reason'}


def same(a, b, field=''):
    if isinstance(a, dict) or isinstance(b, dict):
        return isinstance(a, dict) and isinstance(b, dict) and set(a) == set(b) and all(same(a[k], b[k], field if k == 'value' else k) for k in a)
    if isinstance(a, list) or isinstance(b, list):
        return isinstance(a, list) and isinstance(b, list) and len(a) == len(b) and all(same(x, y, field) for x, y in zip(a, b))
    if field in TOKEN_FIELDS:
        return type(a) is type(b) and a == b
    if field in ('latitude', 'longitude'):
        if a in (None, '') or b in (None, ''):
            return a == b
        return number(a) is not None and number(b) is not None and abs(float(a)-float(b)) <= .001 + 1e-12
    if number(a) is not None and number(b) is not None:
        return equivalent(a, b, 'number')
    return equivalent(a, b)


def metric(values):
    from part_c_score import metric as tagged_metric
    return tagged_metric(values)
