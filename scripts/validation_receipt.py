"""Fail-closed, in-process reuse of an unchanged complete validator result.

No disk receipt can authorize a new process. Unknown external directories,
missing dependencies, or changing files disable reuse. Final delivery can force
a fresh call. Merge-wide relations are deliberately outside this cache.
"""
from __future__ import annotations
import copy, csv, hashlib, json, os, platform, re, sys, time
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
IGNORE = {"__pycache__", ".pytest_cache"}
ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)

def tree(root):
    root = Path(root).resolve(strict=True)
    result = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not any(x in IGNORE for x in p.relative_to(root).parts):
            resolved = p.resolve(strict=True)
            result[p.relative_to(root).as_posix()] = {
                "resolved": str(resolved), "sha256": sha(resolved)}
    return result

def input_identity(folder, schema, config=None):
    folder, schema = Path(folder).resolve(strict=True), Path(schema).resolve(strict=True)
    files, rules = tree(folder), tree(PACKAGE)
    external, uncertainty = {}, []
    # Overcapture absolute references rather than assume unseen dependencies do
    # not matter. Unresolved paths cause a miss, never a cached approval.
    for name in files:
        p = folder / name
        try:
            if p.suffix == ".json":
                values = strings(json.loads(p.read_text(encoding="utf-8-sig")))
            elif p.suffix == ".csv":
                with p.open(encoding="utf-8-sig", newline="") as f:
                    values = [v for row in csv.DictReader(f) for v in row.values() if isinstance(v, str)]
            else:
                continue
            for value in values:
                if not ABSOLUTE.match(value) or "\n" in value or len(value) > 1024:
                    continue
                q = Path(value).resolve()
                if q.is_relative_to(folder) or q.is_relative_to(PACKAGE):
                    if not q.exists():
                        uncertainty.append(str(q))
                    continue
                if q.is_file():
                    external[str(q)] = sha(q)
                else:
                    uncertainty.append(str(q))
        except (OSError, ValueError, csv.Error, TypeError):
            uncertainty.append(str(p))
    identity = {"format": "in_process_validation_receipt_1",
                "folder": str(folder), "schema": str(schema), "inputs": files,
                "schema_files": tree(schema), "rules": rules,
                "external_file_dependencies": external,
                "configuration": config or {}, "python": sys.version,
                "platform": platform.platform(),
                "unconfirmed_dependencies": sorted(set(uncertainty))}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return digest, identity

class ValidationCache:
    def __init__(self):
        self._items = {}
        self.events = []

    def validate(self, folder, schema, validator, *, config=None, force=False):
        started = time.perf_counter()
        key, identity = input_identity(folder, schema, config)
        can_reuse = not identity["unconfirmed_dependencies"]
        if can_reuse and not force and key in self._items:
            result = copy.deepcopy(self._items[key])
            reused = True
        else:
            result = validator(Path(folder), Path(schema))
            reused = False
            after_key, after = input_identity(folder, schema, config)
            if key == after_key and can_reuse and not after["unconfirmed_dependencies"]:
                self._items[key] = copy.deepcopy(result)
            else:
                can_reuse = False
        self.events.append({
            "input_fingerprint": key, "folder": str(Path(folder).resolve()),
            "reused": reused, "force_fresh": force, "cache_eligible": can_reuse,
            "unconfirmed_dependencies": identity["unconfirmed_dependencies"],
            "seconds": time.perf_counter() - started,
            "issue_counts": {k: len(result.get(k, [])) for k in ("errors", "blockers", "warnings")},
            "extraction_complete": result.get("extraction_complete", False),
            "source_accuracy_verified": result.get("source_accuracy_verified", False),
            "analysis_ready": result.get("analysis_ready", False)})
        return result

