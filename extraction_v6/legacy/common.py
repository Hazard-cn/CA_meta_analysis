"""Credential-free utilities for isolated deterministic legacy copies."""
import hashlib
import json
import os
import uuid
from pathlib import Path

def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

def hashtext(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()

def read(path):
    return json.loads(Path(path).read_text('utf-8-sig'))

def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n', 'utf8')
    os.replace(temp, path)
