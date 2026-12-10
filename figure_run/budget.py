"""Integer-nanodollar reservations and shared stop/deadline/dispatch boundaries."""
import json
import math
import sqlite3
import threading
import time
from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from .common import FLAGS, allowed, event, iso, parse_time, utcnow, write, textfile, read

NANO = 1_000_000_000

class GateStop(RuntimeError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)

def units(amount):
    value = Decimal(str(amount))
    if not value.is_finite() or value < 0:
        raise ValueError('Invalid money amount')
    return int((value * NANO).to_integral_value(rounding=ROUND_CEILING))

def maximum_cost(input_tokens, output_tokens):
    return ((input_tokens + 512) * 1.25 + output_tokens * 5) / 1e6

def standard_cost(usage):
    details = usage.get('input_tokens_details') or {}
    inputs, outputs = usage['input_tokens'], usage['output_tokens']
    hit = details.get('cached_tokens', 0) or 0
    cache_write = details.get('cache_write_tokens', usage.get('cache_write_input_tokens', 0)) or 0
    if any(type(v) is not int or v < 0 for v in (inputs, outputs, hit, cache_write)) or hit + cache_write > inputs:
        raise ValueError('Invalid provider usage')
    return ((inputs - hit - cache_write) + hit * .05 + cache_write * 1.25 + outputs * 5) / 1e6

class Budget:
    def __init__(self, run, cap=107.0):
        self.run, self.cap = Path(run), units(cap)
        self.path = allowed(self.run / 'ledger/budget.sqlite')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value TEXT)')
            db.execute('INSERT OR IGNORE INTO metadata VALUES (?,?)', ('cap_nano', str(self.cap)))
            if db.execute('SELECT value FROM metadata WHERE name=?', ('cap_nano',)).fetchone()[0] != str(self.cap):
                raise ValueError('Existing ledger cap mismatch')
            db.execute('''CREATE TABLE IF NOT EXISTS calls (
                key TEXT PRIMARY KEY, paper TEXT, phase TEXT, attempt INTEGER, state TEXT,
                reserved_nano INTEGER, cost_nano INTEGER, started TEXT, ended TEXT, audit TEXT)''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=60)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def committed_db(db):
        return db.execute("SELECT COALESCE(SUM(CASE WHEN state='settled' THEN cost_nano ELSE reserved_nano END),0) FROM calls").fetchone()[0]

    def reserve(self, key, paper, phase, attempt, maximum):
        amount = units(maximum)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if self.committed_db(db) + amount > self.cap:
                raise GateStop('budget')
            db.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (key, paper, phase, attempt, 'reserved', amount, None, iso(), None, None))

    def authorize_dispatch(self, key):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM calls WHERE key=?', (key,)).fetchone()
            if row is None or row['state'] != 'reserved':
                raise GateStop('invalid_reservation')
            if self.committed_db(db) > self.cap:
                raise GateStop('budget')
            db.execute("UPDATE calls SET state='sent' WHERE key=?", (key,))

    def settle(self, key, cost, audit):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM calls WHERE key=?', (key,)).fetchone()
            if row is None:
                raise ValueError('Missing reservation')
            if row['state'] in ('settled', 'unknown'):
                return  # Never overwrite a measured settlement or release an uncertain attempt.
            amount = None if cost is None else units(cost)
            if amount is not None and amount > row['reserved_nano']:
                raise ValueError('Usage exceeds reservation')
            db.execute('UPDATE calls SET state=?,cost_nano=?,ended=?,audit=? WHERE key=?',
                       ('unknown' if cost is None else 'settled', amount, iso(), json.dumps(audit), key))
        event(self.run, 'settle', ledger_key=key, cost_usd=cost, state='unknown' if cost is None else 'settled')

    def records(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT * FROM calls ORDER BY started,key')]

    def totals(self):
        return totals_from_records(self.records())

def totals_from_records(rows):
    measured = sum(r['cost_nano'] or 0 for r in rows if r['state'] == 'settled')
    unknown = sum(r['reserved_nano'] for r in rows if r['state'] == 'unknown')
    outstanding = sum(r['reserved_nano'] for r in rows if r['state'] in ('reserved', 'sent'))
    usages = [(json.loads(r['audit'] or '{}').get('usage') or {}) for r in rows]
    return {'measured_settled_usd': measured / NANO, 'uncertain_at_max_usd': unknown / NANO,
            'outstanding_reservations_usd': outstanding / NANO,
            'committed_usd': (measured + unknown + outstanding) / NANO,
            'attempts': len(rows), 'uncertain_attempts': sum(r['state'] == 'unknown' for r in rows),
            'input_tokens': sum(u.get('input_tokens', 0) for u in usages),
            'output_tokens': sum(u.get('output_tokens', 0) for u in usages),
            'cached_input_tokens': sum((u.get('input_tokens_details') or {}).get('cached_tokens', 0) or 0 for u in usages),
            'reasoning_output_tokens': sum((u.get('output_tokens_details') or {}).get('reasoning_tokens', 0) or 0 for u in usages)}

def read_totals(run, started_after=None):
    path = Path(run) / 'ledger/budget.sqlite'
    if not path.exists():
        return totals_from_records([])
    # Read-only reporting never creates a ledger.
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=60)
    try:
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute('SELECT * FROM calls')]
        if started_after is not None:
            boundary = parse_time(started_after)
            rows = [r for r in rows if parse_time(r['started']) > boundary]
        return totals_from_records(rows)
    finally:
        db.close()

class StopController:
    def __init__(self, run, policy, clock=utcnow, sleeper=time.sleep, monotonic=time.monotonic):
        self.run, self.policy, self.clock = Path(run), policy, clock
        self.sleep, self.monotonic = sleeper, monotonic
        self.event = threading.Event()
        self.lock = threading.RLock()
        self.local = threading.local()
        self.pause_until = 0.0
        counter = self.run / 'request_error_counters.json'
        self.bad_requests = read(counter).get('bad_requests_400_422', 0) if counter.exists() else 0
        self.reason = None

    def check(self, kind='request', budget=None):
        if self.event.is_set() or (self.run / 'STOP_NEW_REQUESTS').exists():
            raise GateStop('stop')
        now = self.clock()
        deadline = self.policy['paper_admission_deadline' if kind == 'paper' else 'request_dispatch_deadline']
        if now >= parse_time(deadline) or now >= parse_time(self.policy['operational_cutoff']):
            raise GateStop('deadline')
        if kind == 'paper' and budget is not None:
            if units(budget.totals()['committed_usd']) + units(self.policy['new_paper_min_remaining_usd']) > budget.cap:
                raise GateStop('budget')

    def wait_ready(self):
        while True:
            self.check()
            with self.lock:
                remaining = self.pause_until - self.monotonic()
            if remaining <= 0:
                return
            self.sleep(min(remaining, .5))

    def backoff(self, seconds):
        with self.lock:
            self.pause_until = max(self.pause_until, self.monotonic() + seconds)
        event(self.run, 'global_backoff', seconds=seconds)
        self.wait_ready()

    @contextmanager
    def dispatch(self):
        while True:
            self.wait_ready()
            self.lock.acquire()
            if self.pause_until <= self.monotonic():
                break
            self.lock.release()
        self.local.held = True
        try:
            self.check()
            yield
        finally:
            self._sent()

    def _sent(self):
        if getattr(self.local, 'held', False):
            self.local.held = False
            self.lock.release()

    def request_hook(self, request):
        if not getattr(self.local, 'held', False):
            self.lock.acquire()
            self.local.held = True
        self.check()
        previous = request.extensions.get('trace')
        def trace(name, info):
            if previous:
                previous(name, info)
            if name in ('http11.send_request_body.complete', 'http2.send_request_body.complete'):
                self._sent()
        request.extensions['trace'] = trace

    def stop(self, reason, hard=False):
        with self.lock:
            self.event.set()
            self.reason = self.reason or reason
            textfile(self.run / 'STOP_NEW_REQUESTS', self.reason + '\n')
            if hard:
                write(self.run / 'hard_stop.json', {'reason': self.reason, 'at': iso(self.clock()), **FLAGS})
        event(self.run, 'stop', reason=self.reason, hard=hard)

    def bad_request(self):
        with self.lock:
            self.bad_requests += 1
            write(self.run / 'request_error_counters.json', {'bad_requests_400_422': self.bad_requests, **FLAGS})
            if self.bad_requests >= 5:
                self.stop('systematic_400_422', hard=True)
