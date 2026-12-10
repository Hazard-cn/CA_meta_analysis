"""V3.2 immutable artifacts and accounting helpers (no credentials in artifacts)."""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

VERSION = '3.2.0-pilot'

def utc():
    return datetime.now(timezone.utc).isoformat()

def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

def fingerprint(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()

def save(path, value, overwrite=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w' if overwrite else 'x', encoding='utf-8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2)

def known_sum(values):
    values = list(values)
    return sum(values) if all(v is not None for v in values) else None

def append(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(canonical(value) + '\n')
