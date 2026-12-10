"""Atomic v5.11 ledger plus OpenAI per-paper reservations and hard stops."""
import math
import threading
import json
import sqlite3
from contextlib import contextmanager
from .legacy.production_budget import Budget as LegacyBudget, BudgetStop
from .util import write

class HardStop(RuntimeError): pass
class PaperStop(RuntimeError): pass

def classify_error(exc):
    code = getattr(exc,'status_code',None) or getattr(exc,'audit',{}).get('http_status')
    if code in (400,401,402,403,404,422): return 'hard_stop'
    if isinstance(exc, HardStop): return 'hard_stop'
    if isinstance(exc, PaperStop): return 'paper_failure'
    if isinstance(exc, BudgetStop): return 'hard_stop'
    if isinstance(exc,(json.JSONDecodeError,UnicodeError,sqlite3.DatabaseError,AssertionError,FileNotFoundError)):
        return 'hard_stop'
    if any(x in (type(exc).__name__+': '+str(exc)).casefold() for x in ('authentication','permissiondenied','credential','configuration','integrity','corrupt','invalid reservation','invalid or excess settlement')):
        return 'hard_stop'
    return 'paper_failure'

class Budget(LegacyBudget):
    def check_totals(self,rows,items,at):
        # Total-cap refusal takes precedence even if the same request exceeds a paper cap.
        super().check_totals(rows,items,at)
        for pid in {i['paper'] for i in items}:
            upper = sum(r['cost'] if r.get('state')=='settled' else r['reserved']
                        for r in rows+items if r['paper']==pid and r['provider']=='openai')
            if upper>self.policy['per_paper_cap_usd']+1e-10:
                raise PaperStop('Per-paper maximum reservation exceeds configured cap')

class StopController:
    def __init__(self, run):
        self.run = run
        self.event = threading.Event()
        self.lock = threading.RLock()
        self.local = threading.local()
    @contextmanager
    def dispatch(self):
        """Stop and SDK entry share a lock through the actual HTTP send.

        HTTPcore's send-body completion releases it before waiting for response
        headers. Thus four generations may remain in flight concurrently. On a
        send failure or a mocked client without trace, release on context exit.
        """
        self.lock.acquire()
        self.local.held = True
        try:
            self.check()
            yield
        finally:
            self._sent()
    def _sent(self):
        if getattr(self.local,'held',False):
            self.local.held = False
            self.lock.release()
    def request_hook(self, request):
        # A redirect is a fresh HTTP send and must cross the same stop boundary.
        if not getattr(self.local,'held',False):
            self.lock.acquire()
            self.local.held = True
        self.check()
        previous = request.extensions.get('trace')
        def trace(name, info):
            if previous: previous(name,info)
            if name in ('http11.send_request_body.complete','http2.send_request_body.complete'):
                self._sent()
        request.extensions['trace'] = trace
    def stop(self, reason):
        with self.lock:
            self.event.set()
            write(self.run/'hard_stop.json',{'reason':reason})
            (self.run/'STOP_NEW_REQUESTS').write_text(reason,'utf8')
    def check(self):
        if self.event.is_set() or (self.run/'STOP_NEW_REQUESTS').exists():
            raise HardStop('New requests stopped')

def standard_cost(usage):
    d = usage.get('input_tokens_details') or {}
    hit, cache_write = d.get('cached_tokens',0) or 0, d.get('cache_write_tokens',usage.get('cache_write_input_tokens',0)) or 0
    return ((usage['input_tokens']-hit-cache_write)+hit*.05+cache_write*1.25+usage['output_tokens']*5)/1e6

def maximum_cost(input_tokens, output_tokens):
    # All input at the highest Standard input/cache-write rate, no cache discount.
    return ((input_tokens+512)*1.25+output_tokens*5)/1e6
