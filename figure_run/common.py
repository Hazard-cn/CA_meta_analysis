import hashlib
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = ROOT
RUN = Path('D:/CA_meta_analysis/reports/gpt_remaining_figures_20261201')
DRY = Path('D:/CA_meta_analysis/reports/gpt_remaining_figures_20261201_offline_dry_run')
REPORTS = ROOT / 'reports/gpt_remaining_figures_20261201'
MODEL = 'gpt-6.1-terra'
FLAGS = {'source_accuracy_verified': False, 'analysis_ready': False}
TERMINAL = {'complete', 'partial', 'no_figures', 'no_figures_disputed', 'inventory_failed', 'source_mismatch', 'failed'}
_event_lock = threading.RLock()

def utcnow():
    return datetime.now(timezone.utc)

def iso(at=None):
    return (at or utcnow()).isoformat()

def parse_time(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))

def packed(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)

def digest(obj):
    return hashlib.sha256(packed(obj).encode('utf-8')).hexdigest()

def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()

def allowed(path):
    path = Path(path).resolve()
    roots = (ROOT / 'figure_run', REPORTS, ROOT / '.orca-team', RUN, DRY)
    if not any(path.is_relative_to(r.resolve()) for r in roots):
        raise ValueError('Write outside allowed roots')
    if path.is_relative_to((REPORTS / 'coverage_audit').resolve()):
        raise ValueError('Other worker owns coverage audit')
    return path

def textfile(path, text):
    path = allowed(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(text, encoding='utf-8')
    os.replace(temp, path)

def write(path, obj):
    textfile(path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + '\n')

def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def event(run, kind, **data):
    with _event_lock:
        path = allowed(Path(run) / 'events.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as f:
            f.write(packed({'at': iso(), 'event': kind, **data, **FLAGS}) + '\n')

def safe_component(value):
    import re
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', value) or value in ('.', '..'):
        raise ValueError('Unsafe identifier')
    return value
