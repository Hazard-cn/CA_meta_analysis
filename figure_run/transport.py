"""Official Responses SDK transport. Construction requires an explicitly supplied key."""
import base64
import json
import random
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
import httpx
import jsonschema
from openai import OpenAI
from .budget import GateStop, maximum_cost, standard_cost
from .common import FLAGS, MODEL, digest, event, iso, sha256, write
from .schema import validate

HARD_STOP_CODES = {
    'insufficient_quota', 'billing_hard_limit_reached', 'billing_not_active',
    'credit_balance_exhausted', 'expired_key', 'access_terminated',
    'account_deactivated', 'invalid_api_key',
}

def classify_error(exc):
    status = getattr(exc, 'status_code', None)
    status = status if type(status) is int else None
    signals = [getattr(exc, 'code', None), getattr(exc, 'type', None)]
    body = getattr(exc, 'body', None)
    if isinstance(body, dict):
        signals.extend([body.get('code'), body.get('type')])
        if isinstance(body.get('error'), dict):
            signals.extend([body['error'].get('code'), body['error'].get('type')])
    signals = [s for s in signals if isinstance(s, str)]
    code = next((s for s in signals if s in HARD_STOP_CODES), None)
    if code is None:
        code = next((s for s in signals if s in {'rate_limit_exceeded', 'model_not_found'}), None)
    # Inspect only the explicit quota phrase in free text; never persist messages.
    if status in (401, 402, 403, 404) or any(s in HARD_STOP_CODES for s in signals) or 'exceeded your current quota' in str(exc).lower():
        classification = 'hard_stop'
    elif status == 429:
        classification = 'rate_limit'
    elif status in (400, 422):
        classification = 'bad_request'
    elif (status is not None and status >= 500) or any(s in type(exc).__name__.lower() for s in ('timeout', 'connection', 'connecterror')):
        classification = 'transient'
    else:
        classification = 'other'
    return {'error_type': type(exc).__name__, 'status_code': status, 'error_code': code, 'classification': classification}

def safe_id(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,180}', value) else None

def make_client(key, controller, http_transport=None):
    http = httpx.Client(timeout=httpx.Timeout(300), follow_redirects=False,
                        event_hooks={'request': [controller.request_hook]},
                        transport=http_transport or httpx.HTTPTransport(retries=0), trust_env=False)
    return OpenAI(api_key=key, base_url='https://api.openai.com/v1',
                  max_retries=0, timeout=300, http_client=http)

def image_message(text, images):
    content = [{'type': 'input_text', 'text': text}]
    for image in images:
        path = Path(image['path'])
        if sha256(path) != image['sha256']:
            raise ValueError('Image changed before dispatch')
        mime = 'jpeg' if path.suffix.lower() in ('.jpeg', '.jpg') else 'png'
        content.append({'type': 'input_image', 'image_url': 'data:image/' + mime + ';base64,' +
                        base64.b64encode(path.read_bytes()).decode('ascii'), 'detail': 'high'})
    return [{'role': 'user', 'content': content}]

@dataclass
class CallResult:
    status: str
    data: object = None
    receipts: list = field(default_factory=list)
    output_saturated: bool = False
    schema_error: bool = False
    failure: dict | None = None

class Transport:
    def __init__(self, key, budget, controller, policy, semaphore=None, http_transport=None, rng=None):
        self.key, self.budget, self.controller, self.policy = key, budget, controller, policy
        self.mock_only = isinstance(http_transport, httpx.MockTransport)
        self.client = make_client(key, controller, http_transport)
        self.semaphore = semaphore or threading.BoundedSemaphore(policy['paper_slots'] * policy['figure_concurrency'])
        self.rng = rng or random.SystemRandom()
        self.calls = []
        self.calls_lock = threading.Lock()
        self.paper_stops = {}

    def check(self, paper_id):
        self.controller.check()
        with self.calls_lock:
            reason = self.paper_stops.get(paper_id)
        if reason:
            raise GateStop(reason)

    def close(self):
        self.client.close()

    def redact(self, value):
        if isinstance(value, str):
            return value.replace(self.key, '[REDACTED]') if self.key else value
        if isinstance(value, dict):
            return {k: self.redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        return value

    def remember(self, receipt):
        with self.calls_lock:
            self.calls.append(receipt)

    def delay(self, seconds, paper_id):
        end = self.controller.monotonic() + seconds
        while self.controller.monotonic() < end:
            self.check(paper_id)
            self.controller.sleep(min(.5, end - self.controller.monotonic()))

    def call(self, paper_id, folder, phase, instructions, text, images, schema, max_tokens, effort):
        args = {'model': MODEL, 'instructions': instructions, 'input': image_message(text, images),
                'reasoning': {'effort': effort}, 'max_output_tokens': max_tokens,
                'service_tier': 'default', 'store': False,
                'text': {'format': {'type': 'json_schema', 'name': 'figure_inventory' if phase == 'inventory' else 'figure_extraction',
                                     'strict': True, 'schema': schema}}}
        args_hash = digest(args)
        logical = f'{paper_id}/{phase}/{uuid.uuid4().hex}'
        receipts, transient_retries = [], 0
        for attempt in range(1, self.policy['retry']['rate_limit_max_attempts'] + 1):
            self.check(paper_id)
            key = f'{logical}/attempt-{attempt}'
            path = Path(folder) / 'requests' / digest(key)[:24]
            started, stamp = time.monotonic(), iso(self.controller.clock())
            reservation, sent = False, False
            count, maximum = None, None
            try:
                with self.semaphore:
                    self.check(paper_id)
                    # The count endpoint accepts exactly this projection of generation arguments.
                    count_args = {k: args[k] for k in ('model', 'instructions', 'input', 'reasoning', 'text')}
                    with self.controller.dispatch():
                        counted = self.client.responses.input_tokens.count(**count_args)
                    count = counted.input_tokens
                    if type(count) is not int or count < 0:
                        raise ValueError('Invalid input count')
                    if count + max_tokens > 272000:
                        write(path / 'failure.json', {'phase': phase, 'classification': 'context_limit',
                              'input_tokens': count, 'max_output_tokens': max_tokens, **FLAGS})
                        return CallResult('failed', failure={'classification': 'context_limit'})
                    maximum = maximum_cost(count, max_tokens)
                    self.check(paper_id)
                    self.budget.reserve(key, paper_id, phase, attempt, maximum)
                    reservation = True
                    request = {'phase': phase, 'ledger_key': key, 'attempt': attempt, 'model': MODEL, 'effort': effort,
                               'max_output_tokens': max_tokens, 'counted_input_tokens': count, 'maximum_usd': maximum,
                               'instructions': instructions, 'prompt': text, 'schema_name': args['text']['format']['name'],
                               'schema_sha256': digest(schema), 'images': images, 'request_args_sha256': args_hash,
                               'token_count_args_sha256': digest(count_args), 'count_request_id': safe_id(getattr(counted, '_request_id', None)),
                               'started_at': stamp, 'store': False, 'service_tier': 'default', 'mock_only': self.mock_only, **FLAGS}
                    write(path / 'request.json', request)
                    with self.controller.dispatch():
                        self.check(paper_id)
                        self.budget.authorize_dispatch(key)
                        event(self.controller.run, 'dispatch', paper_id=paper_id, phase=phase, ledger_key=key, maximum_usd=maximum)
                        sent = True
                        response = self.client.responses.create(**args)
                raw = response.model_dump()
                usage = raw.get('usage')
                response_id = safe_id(raw.get('id'))
                request_id = safe_id(getattr(response, '_request_id', None))
                receipt = {'ledger_key': key, 'phase': phase, 'attempt': attempt, 'model': MODEL, 'effort': effort,
                           'started_at': stamp, 'ended_at': iso(self.controller.clock()), 'seconds': time.monotonic() - started,
                           'response_id': response_id, 'request_id': request_id, 'usage': usage,
                           'counted_input_tokens': count, 'maximum_usd': maximum, 'images': images,
                           'repair': phase.startswith('repair:'), 'request_artifact': str(path / 'request.json'), 'mock_only': self.mock_only, **FLAGS}
                cost = standard_cost(usage) if usage else None
                self.budget.settle(key, cost, {'usage': usage, 'response_id': response_id, 'request_id': request_id})
                receipt.update(cost_usd=cost, cost_status='measured' if cost is not None else 'uncertain_at_max')
                write(path / 'response.json', {**self.redact(raw), 'mock_only': self.mock_only, **FLAGS})
                write(path / 'receipt.json', receipt)
                receipts.append(receipt)
                self.remember(receipt)
                saturated = (raw.get('incomplete_details') or {}).get('reason') == 'max_output_tokens'
                data, schema_error = None, False
                try:
                    data = json.loads(response.output_text)
                    validate(data, schema)
                except (json.JSONDecodeError, jsonschema.ValidationError, TypeError):
                    schema_error = True
                if not usage:
                    return CallResult('failed', receipts=receipts, failure={'classification': 'missing_usage'})
                if saturated or schema_error:
                    return CallResult('repairable', data, receipts, saturated, schema_error)
                if raw.get('status') != 'completed':
                    return CallResult('failed', data, receipts, failure={'classification': 'incomplete'})
                return CallResult('ok', data, receipts)
            except GateStop as exc:
                if exc.reason == 'budget':
                    with self.calls_lock:
                        self.paper_stops[paper_id] = 'budget'
                if reservation:
                    self.budget.settle(key, None if sent else 0, {'classification': 'gate_after_reservation', 'sent': sent})
                raise
            except Exception as exc:
                failure = classify_error(exc)
                failure.update(phase=phase, attempt=attempt, ledger_key=key, started_at=stamp,
                               ended_at=iso(self.controller.clock()), seconds=time.monotonic() - started,
                               generation_attempted=sent, mock_only=self.mock_only, **FLAGS)
                kind = failure['classification']
                if reservation:
                    # Only a positively identified 429 is released; all uncertain failures retain max.
                    self.budget.settle(key, 0 if not sent or kind == 'rate_limit' else None,
                                       {**failure, 'audit': 'rate_limited_not_processed' if kind == 'rate_limit' else 'failed_or_uncertain'})
                write(path / 'failure.json', failure)
                receipt = {**failure, 'model': MODEL, 'effort': effort, 'repair': phase.startswith('repair:'),
                           'maximum_usd': maximum, 'cost_usd': 0 if not sent or kind == 'rate_limit' else None,
                           'images': images, 'request_artifact': str(path / 'request.json') if reservation else None}
                receipts.append(receipt)
                self.remember(receipt)
                write(path / 'receipt.json', receipt)
                if kind == 'hard_stop':
                    self.controller.stop('provider_hard_stop_' + str(failure['status_code'] or failure['error_code'] or 'billing'), hard=True)
                    raise GateStop('stop') from None
                if kind == 'bad_request':
                    self.controller.bad_request()
                if kind == 'rate_limit' and attempt < 4:
                    self.controller.backoff(self.policy['retry']['rate_limit_backoff_seconds'][attempt - 1] + self.rng.uniform(0, 1))
                    continue
                if kind == 'transient' and transient_retries < 1 and attempt < 4:
                    transient_retries += 1
                    self.delay(self.rng.uniform(10, 30), paper_id)
                    continue
                return CallResult('failed', receipts=receipts, failure=failure)
        return CallResult('failed', receipts=receipts, failure={'classification': 'retry_limit'})
