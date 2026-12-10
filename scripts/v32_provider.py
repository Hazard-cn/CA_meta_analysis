"""One explicit DeepSeek HTTP request; streamed accounting; no hidden retries."""
from __future__ import annotations
import json
import os
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path
from v32_common import save, utc, fingerprint

BASE_URL = 'https://api.deepseek.com'
MODEL = 'deepseek-flash'
# Frozen official CNY rates observed 2026-11-14. Billing estimates, not invoices.
RATES = {'cache_hit': 0.02, 'cache_miss': 1.0, 'output': 4.0}

def cost(usage, multiplier=1):
    if not usage:
        return None
    hit, miss, out = (usage.get('prompt_cache_hit_tokens'), usage.get('prompt_cache_miss_tokens'), usage.get('completion_tokens'))
    if any(type(v) is not int or v < 0 for v in (hit, miss, out)):
        return None
    return multiplier * (hit * RATES['cache_hit'] + miss * RATES['cache_miss'] + out * RATES['output']) / 1_000_000

def rate_multiplier(when):
    beijing = when.astimezone(timezone(timedelta(hours=8)))
    return 2 if beijing.weekday() < 5 and (9 <= beijing.hour < 12 or 14 <= beijing.hour < 18) else 1

def request(messages, effort, output, max_tokens=32768):
    if effort not in ('high', 'max'):
        raise ValueError('Paired pilot supports genuine high/max only')
    key = os.environ.get('DEEPSEEK_API_KEY')
    if not key:
        raise ValueError('DEEPSEEK_API_KEY is required in process environment')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    body = {'model': MODEL, 'messages': messages, 'reasoning_effort': effort,
            'thinking': {'type': 'enabled'}, 'response_format': {'type': 'json_object'},
            'max_tokens': max_tokens, 'stream': True}
    meta = {'started_at': utc(), 'model_requested': MODEL, 'effort_requested': effort,
            'max_tokens': max_tokens, 'request_sha256': fingerprint(body),
            'http_attempts': 1, 'automatic_retries': 0, 'price_cny_per_million': RATES,
            'pricing_source': 'https://api-docs.deepseek.com/quick_start/pricing',
            'rate_multiplier': rate_multiplier(datetime.now(timezone.utc))}
    save(output / 'invocation.json', meta)
    start = time.monotonic()
    req = urllib.request.Request(BASE_URL + '/chat/completions',
            data=json.dumps(body, ensure_ascii=False).encode(),
            headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
    content, usage, finish, returned_model, request_id, error = [], None, None, None, None, None
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            for raw in response:
                if time.monotonic() - start > 1500:
                    raise TimeoutError('Per-request 25 minute wall limit')
                if not raw.startswith(b'data:'):
                    continue
                value = raw[5:].strip()
                if value == b'[DONE]':
                    break
                item = json.loads(value)
                if item.get('error'):
                    raise ValueError(str(item['error'])[:500])
                usage = item.get('usage') or usage
                returned_model = item.get('model') or returned_model
                request_id = item.get('id') or request_id
                for choice in item.get('choices', []):
                    if choice.get('delta', {}).get('content'):
                        content.append(choice['delta']['content'])
                    finish = choice.get('finish_reason') or finish
                # Do not persist chain of thought; usage includes its tokens.
    except urllib.error.HTTPError as exc:
        # Never log request headers/key; retain bounded response message only.
        error = {'type': 'http', 'status': exc.code, 'message': exc.read(1500).decode('utf-8', errors='replace').replace(key, '[REDACTED]')}
    except Exception as exc:
        error = {'type': type(exc).__name__, 'message': str(exc).replace(key, '[REDACTED]')[:1500]}
    rawtext = ''.join(content)
    (output / 'response_content.txt').write_text(rawtext, encoding='utf-8')
    result = None
    syntax_recovery = None
    if error is None:
        try:
            if finish != 'stop':
                raise ValueError('Incomplete output finish_reason=' + str(finish))
            result = json.loads(rawtext)
            if not isinstance(result, dict):
                raise ValueError('Expected JSON object')
            save(output / 'response.json', result)
        except Exception as exc:
            error = {'type': 'invalid_output', 'message': str(exc)[:1000]}
            if finish == 'stop':
                from v32_json_recovery import recover
                recovered,edits=recover(rawtext)
                if recovered is not None and edits:
                    syntax_recovery={'original_error':error,'edits':edits,'decoded_scientific_strings_and_numbers_changed':False}
                    save(output/'syntax_recovery.json',syntax_recovery)
                    save(output/'response.json',recovered)
                    result,error=recovered,None
    summary = {**meta, 'ended_at': utc(), 'seconds': time.monotonic()-start,
               'model_returned': returned_model, 'request_id': request_id, 'usage': usage,
               'finish_reason': finish, 'error': error,
               'estimated_cost_cny': cost(usage, meta['rate_multiplier']),
               'usage_complete': usage is not None, 'cost_is_invoice': False,
               'reasoning_tokens_are_subset_of_completion_tokens': True}
    summary['syntax_recovery']=syntax_recovery
    save(output / 'usage.json', summary)
    return result, summary
