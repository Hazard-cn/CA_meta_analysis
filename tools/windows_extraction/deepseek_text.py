"""Authenticated text-only stages for the local Windows extraction flow."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from openai import OpenAI


def client():
    key=os.environ.get('DEEPSEEK_API_KEY')
    if not key:
        settings=json.loads((Path.home()/'.claude/settings.json').read_text('utf-8-sig'))['env']
        if urlsplit(settings['ANTHROPIC_BASE_URL']).hostname!='api.deepseek.com':
            raise ValueError('Local provider configuration does not name DeepSeek')
        key=settings['ANTHROPIC_AUTH_TOKEN']
    return OpenAI(api_key=key,base_url='https://api.deepseek.com',max_retries=0,timeout=1200)


def read_text(prompt,sources,receipt):
    if not sources or any(s['type']!='input_text' for s in sources):
        raise ValueError('DeepSeek text stages require local PDF text')
    with client() as ds:
        answer=ds.chat.completions.create(model=receipt['model'],messages=[{
            'role':'user','content':'Return JSON.\n'+prompt+'\n'+'\n'.join(s['text'] for s in sources)}],
            response_format={'type':'json_object'},extra_body={'thinking':{'type':'disabled'}},max_tokens=64000)
    usage=answer.usage.model_dump();choice=answer.choices[0]
    when=datetime.fromtimestamp(receipt['start'],timezone.utc)
    peak=when.weekday()<5 and (1<=when.hour<4 or 6<=when.hour<10)
    # At peak-window weekday times the exact price also depends on Chinese public holidays.
    # Retain a range when that calendar has not been supplied.
    upper=(usage['prompt_cache_hit_tokens']*.006+usage['prompt_cache_miss_tokens']*.3+usage['completion_tokens']*1.2)/1e6
    return dict(provider='deepseek',returned_model=answer.model,response_id=answer.id,
        request_id=getattr(answer,'_request_id',None),status='completed' if choice.finish_reason=='stop' else choice.finish_reason,
        text=choice.message.content,service_tier='deepseek-standard',usage=dict(usage,input_tokens=usage['prompt_tokens'],output_tokens=usage['completion_tokens']),
        cost_usd=None if peak else upper/2,cost_usd_range=[upper/2,upper if peak else upper/2])
