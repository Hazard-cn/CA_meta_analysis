"""Single request per screening stage; no silent retry or provider fallback."""
from __future__ import annotations

import json
import time
import threading
import copy
from datetime import datetime, timezone
import requests
from credentials import read_key, redact

ENDPOINT = "https://api.deepseek.com/chat/completions"


class ProviderError(RuntimeError):
    def __init__(self, message, audit=None, content=None):
        super().__init__(message)
        self.audit = audit or {}
        self.content = content


def make_payload(config, system, content):
    p = config["provider"]
    if p["endpoint"] != ENDPOINT or p["model"] != "deepseek-flash":
        raise ValueError("本版仅允许 DeepSeek 官方 Flash 接口")
    if p["reasoning_effort"] not in {"low", "high", "max"} or p["thinking"] not in ({"type":"enabled"},{"type":"disabled"}):
        raise ValueError("Invalid explicit reasoning policy")
    payload = {"model": p["model"], "messages": [{"role": "system", "content": system},
            {"role": "user", "content": content}], "thinking": p["thinking"],
            "reasoning_effort": p["reasoning_effort"], "max_tokens": p["max_tokens"],
            "response_format": {"type": "json_object"}, "stream": False}
    if p.get("cache_partition"):
        payload["user_id"] = p["cache_partition"]
    return payload


class DeepSeekClient:
    def __init__(self, config, api_key=None):
        self.config = config
        self.key = api_key or read_key()
        self.local = threading.local()
        self.sessions = []
        self.session_lock = threading.Lock()

    def session(self):
        if not hasattr(self.local, "session"):
            session = requests.Session()
            session.trust_env = False
            self.local.session = session
            with self.session_lock:
                self.sessions.append(session)
        return self.local.session

    def close(self):
        for session in self.sessions:
            session.close()

    def complete(self, system, content, request_options=None, receipt_callback=None):
        config=copy.deepcopy(self.config)
        options=request_options or {}
        if set(options)-{'reasoning_effort','thinking','max_tokens'}:raise ValueError('Unknown per-call option')
        config['provider'].update(options)
        payload = make_payload(config, system, content)
        start = time.monotonic()
        audit = {"request_model": payload["model"], "requested_effort": payload["reasoning_effort"],
                 "documented_effective_effort": payload["reasoning_effort"], "thinking": payload['thinking']['type'],
                 "cache_partition": payload.get("user_id", ""),
                 "request_started_utc": datetime.now(timezone.utc).isoformat(),
                 "usage_available": False, "automatic_retries": 0}
        try:
            # Each worker owns its connection pool. Never share mutable sessions across threads.
            response = self.session().post(ENDPOINT, json=payload,
                headers={"Authorization": "Bearer " + self.key},
                timeout=(25, self.config["provider"]["timeout_seconds"]), allow_redirects=False)
            audit["http_status"] = response.status_code
            if response.status_code != 200:
                raise ProviderError(f"DeepSeek HTTP {response.status_code}; 请检查账户、限流或网络", audit)
            body = response.json()
            audit.update(response_id=body.get("id"), response_model=body.get("model"),
                         usage=body.get("usage", {}), usage_available=isinstance(body.get("usage"), dict))
            choice = body["choices"][0]
            audit["finish_reason"] = choice.get("finish_reason")
            # Persist returned answer verbatim before any finish/schema validation.
            # Authentication and hidden reasoning are deliberately excluded.
            partial=choice.get('message',{}).get('content')
            if receipt_callback:
                receipt_callback(dict(id=body.get('id'),model=body.get('model'),usage=body.get('usage'),finish_reason=choice.get('finish_reason'),content=partial))
            if choice.get("finish_reason") != "stop":
                raise ProviderError("模型输出未完整结束；不把截断结果当作筛选决定", audit, partial)
            # Deliberately omit reasoning_content and authentication from artifacts.
            return choice["message"]["content"], audit
        except ProviderError:  # except-class: reraise
            raise
        except Exception as exc:  # except-class: reraise
            raise ProviderError("DeepSeek 请求/响应失败：" + redact(type(exc).__name__), audit) from None
        finally:
            audit["duration_seconds"] = round(time.monotonic() - start, 3)
            audit["request_completed_utc"] = datetime.now(timezone.utc).isoformat()
