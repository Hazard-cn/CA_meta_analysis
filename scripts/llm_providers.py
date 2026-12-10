"""Provider-neutral LLM calls for direct API extraction (v3).

One request = system text + ordered user/assistant turns made of text and
image parts.  Every adapter returns the same ``LLMResult`` with normalised
usage so that cost, speed and quality can be compared across vendors.

Usage normalisation (all adapters):
  input_tokens         all prompt tokens, INCLUDING cached / cache-write tokens
  cached_input_tokens  subset of input read from a provider cache
  cache_write_tokens   subset of input written to a provider cache (Anthropic)
  output_tokens        all generated tokens, INCLUDING reasoning/thinking
  reasoning_tokens     subset of output used for reasoning/thinking

Supported adapter types (``type`` in config/providers.yaml):
  openai_responses   OpenAI Responses API
  openai_chat        any OpenAI-compatible Chat Completions endpoint
                     (DeepSeek, Qwen/DashScope, Kimi, GLM, OpenRouter,
                     Gemini OpenAI-compat, local vLLM ...) via base_url
  anthropic          Anthropic Messages API (streaming, prompt caching)
  gemini             Google Gemini generateContent REST API
  replay             offline: returns a saved response file, zero usage
"""
from __future__ import annotations

import base64
import io
import json
import os
import random
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path


# --------------------------------------------------------------------------
# data classes
# --------------------------------------------------------------------------
@dataclass
class Part:
    kind: str                      # "text" | "image"
    text: str = ""
    path: str = ""                 # image file path
    cache: bool = False            # request provider caching up to this part

    @staticmethod
    def t(text, cache=False):
        return Part("text", text=text, cache=cache)

    @staticmethod
    def img(path, cache=False):
        return Part("image", path=str(path), cache=cache)


@dataclass
class Turn:
    role: str                      # "user" | "assistant"
    parts: list


@dataclass
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    @property
    def throughput(self):
        return self.input_tokens + self.output_tokens

    def add(self, other):
        for k in asdict(self):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        return self


@dataclass
class LLMResult:
    text: str
    usage: Usage
    provider: str
    model: str
    latency_s: float
    stop_reason: str = ""
    raw: dict = field(default_factory=dict)


class ProviderError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _image_bytes(path, max_edge):
    """PNG bytes, downscaled so the long edge <= max_edge (0 = unchanged)."""
    data = Path(path).read_bytes()
    if not max_edge:
        return data
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        w, h = im.size
        scale = max_edge / max(w, h)
        if scale >= 1:
            return data
        im = im.convert("RGB").resize((round(w * scale), round(h * scale)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def _b64(path, max_edge):
    return base64.b64encode(_image_bytes(path, max_edge)).decode("ascii")


def _get(obj, *names, default=0):
    """Read nested attribute/dict values; tolerant of SDK object shapes."""
    cur = obj
    for n in names:
        if cur is None:
            return default
        cur = cur.get(n) if isinstance(cur, dict) else getattr(cur, n, None)
    return default if cur is None else cur


def _retry(fn, attempts, base_delay=4.0):
    last = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - SDK-specific classes vary
            status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
            retriable = status in (408, 409, 429, 500, 502, 503, 504, 529) or status is None and \
                any(s in type(exc).__name__ for s in ("Timeout", "Connection", "Overloaded", "RateLimit"))
            last = exc
            if not retriable or i == attempts - 1:
                raise
            time.sleep(base_delay * (2 ** i) + random.uniform(0, 1))
    raise last  # pragma: no cover


# --------------------------------------------------------------------------
# base
# --------------------------------------------------------------------------
class Provider:
    type = "base"

    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg
        self.model = cfg.get("model", "")
        self.max_image_edge = int(cfg.get("max_image_edge", 1600))
        self.max_output_tokens = int(cfg.get("max_output_tokens", 64000))
        self.reasoning = cfg.get("reasoning_effort", "")       # low/medium/high or ""
        self.thinking_budget = cfg.get("thinking_budget")      # int tokens or None
        self.temperature = cfg.get("temperature")
        self.json_mode = bool(cfg.get("json_mode", True))
        self.timeout = float(cfg.get("timeout_s", 1800))
        self.retries = int(cfg.get("retries", 4))
        if self.type != "replay" and not self.model:
            raise ProviderError(f"provider {name}: model is empty in config")

    def api_key(self):
        env = self.cfg.get("api_key_env", "")
        key = os.environ.get(env, "") if env else ""
        if not key:
            raise ProviderError(f"provider {self.name}: environment variable {env or '<api_key_env>'} is not set")
        return key

    def generate(self, system, turns) -> LLMResult:
        raise NotImplementedError


# --------------------------------------------------------------------------
# OpenAI Responses API
# --------------------------------------------------------------------------
class OpenAIResponses(Provider):
    type = "openai_responses"

    def generate(self, system, turns):
        from openai import OpenAI
        client = OpenAI(api_key=self.api_key(), base_url=self.cfg.get("base_url") or None, timeout=self.timeout)
        items = []
        for turn in turns:
            content = []
            for p in turn.parts:
                if p.kind == "text":
                    content.append({"type": "input_text" if turn.role == "user" else "output_text", "text": p.text})
                else:
                    content.append({"type": "input_image", "detail": self.cfg.get("image_detail", "high"),
                                    "image_url": "data:image/png;base64," + _b64(p.path, self.max_image_edge)})
            items.append({"role": turn.role, "content": content})
        kwargs = dict(model=self.model, instructions=system, input=items, max_output_tokens=self.max_output_tokens)
        if self.reasoning:
            kwargs["reasoning"] = {"effort": self.reasoning}
        if self.json_mode:
            kwargs["text"] = {"format": {"type": "json_object"}}
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if self.cfg.get("service_tier"):
            kwargs["service_tier"] = self.cfg["service_tier"]
        start = time.monotonic()
        resp = _retry(lambda: client.responses.create(**kwargs), self.retries)
        latency = time.monotonic() - start
        u = resp.usage
        usage = Usage(input_tokens=_get(u, "input_tokens"),
                      cached_input_tokens=_get(u, "input_tokens_details", "cached_tokens"),
                      output_tokens=_get(u, "output_tokens"),
                      reasoning_tokens=_get(u, "output_tokens_details", "reasoning_tokens"))
        return LLMResult(resp.output_text or "", usage, self.name, getattr(resp, "model", self.model), latency,
                         stop_reason=str(getattr(resp, "status", "")),
                         raw={"id": getattr(resp, "id", ""), "incomplete_details": str(getattr(resp, "incomplete_details", ""))})


# --------------------------------------------------------------------------
# OpenAI-compatible Chat Completions
# --------------------------------------------------------------------------
class OpenAIChat(Provider):
    type = "openai_chat"

    def generate(self, system, turns):
        from openai import OpenAI
        client = OpenAI(api_key=self.api_key(), base_url=self.cfg.get("base_url") or None, timeout=self.timeout)
        messages = [{"role": self.cfg.get("system_role", "system"), "content": system}]
        for turn in turns:
            if turn.role == "assistant" or all(p.kind == "text" for p in turn.parts):
                messages.append({"role": turn.role, "content": "\n\n".join(p.text for p in turn.parts)})
                continue
            content = []
            for p in turn.parts:
                if p.kind == "text":
                    content.append({"type": "text", "text": p.text})
                else:
                    content.append({"type": "image_url", "image_url": {
                        "url": "data:image/png;base64," + _b64(p.path, self.max_image_edge)}})
            messages.append({"role": turn.role, "content": content})
        kwargs = dict(model=self.model, messages=messages)
        kwargs[self.cfg.get("max_tokens_param", "max_tokens")] = self.max_output_tokens
        if self.json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self.reasoning:
            kwargs["reasoning_effort"] = self.reasoning
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if self.cfg.get("extra_body"):
            kwargs["extra_body"] = self.cfg["extra_body"]
        start = time.monotonic()
        resp = _retry(lambda: client.chat.completions.create(**kwargs), self.retries)
        latency = time.monotonic() - start
        u = resp.usage
        cached = _get(u, "prompt_tokens_details", "cached_tokens") or _get(u, "prompt_cache_hit_tokens")
        usage = Usage(input_tokens=_get(u, "prompt_tokens"), cached_input_tokens=cached,
                      output_tokens=_get(u, "completion_tokens"),
                      reasoning_tokens=_get(u, "completion_tokens_details", "reasoning_tokens"))
        choice = resp.choices[0]
        return LLMResult(choice.message.content or "", usage, self.name, getattr(resp, "model", self.model), latency,
                         stop_reason=str(choice.finish_reason), raw={"id": getattr(resp, "id", "")})


# --------------------------------------------------------------------------
# Anthropic Messages
# --------------------------------------------------------------------------
class Anthropic(Provider):
    type = "anthropic"

    def generate(self, system, turns):
        import anthropic
        client = anthropic.Anthropic(api_key=self.api_key(), timeout=self.timeout)
        messages = []
        for turn in turns:
            content = []
            for p in turn.parts:
                if p.kind == "text":
                    block = {"type": "text", "text": p.text}
                else:
                    block = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                         "data": _b64(p.path, self.max_image_edge)}}
                if p.cache:
                    block["cache_control"] = {"type": "ephemeral"}
                content.append(block)
            messages.append({"role": turn.role, "content": content})
        kwargs = dict(model=self.model, max_tokens=self.max_output_tokens, messages=messages,
                      system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}])
        if self.thinking_budget:
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": int(self.thinking_budget)}
        elif self.temperature is not None:
            kwargs["temperature"] = self.temperature

        def call():
            with client.messages.stream(**kwargs) as stream:
                return stream.get_final_message()

        start = time.monotonic()
        msg = _retry(call, self.retries)
        latency = time.monotonic() - start
        u = msg.usage
        read, write = _get(u, "cache_read_input_tokens"), _get(u, "cache_creation_input_tokens")
        text = "".join(getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text")
        thinking_chars = sum(len(getattr(b, "thinking", "") or "") for b in msg.content if getattr(b, "type", "") == "thinking")
        usage = Usage(input_tokens=_get(u, "input_tokens") + read + write, cached_input_tokens=read,
                      cache_write_tokens=write, output_tokens=_get(u, "output_tokens"))
        return LLMResult(text, usage, self.name, msg.model, latency, stop_reason=str(msg.stop_reason),
                         raw={"id": msg.id, "thinking_chars": thinking_chars})


# --------------------------------------------------------------------------
# Google Gemini REST
# --------------------------------------------------------------------------
class Gemini(Provider):
    type = "gemini"

    def generate(self, system, turns):
        import httpx
        base = self.cfg.get("base_url", "https://generativelanguage.googleapis.com/v1beta")
        contents = []
        for turn in turns:
            parts = []
            for p in turn.parts:
                if p.kind == "text":
                    parts.append({"text": p.text})
                else:
                    parts.append({"inline_data": {"mime_type": "image/png", "data": _b64(p.path, self.max_image_edge)}})
            contents.append({"role": "model" if turn.role == "assistant" else "user", "parts": parts})
        gen = {"maxOutputTokens": self.max_output_tokens}
        if self.json_mode:
            gen["responseMimeType"] = "application/json"
        if self.thinking_budget is not None:
            gen["thinkingConfig"] = {"thinkingBudget": int(self.thinking_budget)}
        if self.temperature is not None:
            gen["temperature"] = self.temperature
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents, "generationConfig": gen}
        url = f"{base}/models/{self.model}:generateContent"

        def call():
            r = httpx.post(url, json=body, headers={"x-goog-api-key": self.api_key()}, timeout=self.timeout)
            if r.status_code >= 400:
                err = ProviderError(f"Gemini HTTP {r.status_code}: {r.text[:500]}")
                err.status_code = r.status_code
                raise err
            return r.json()

        start = time.monotonic()
        data = _retry(call, self.retries)
        latency = time.monotonic() - start
        cand = (data.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []) if not p.get("thought"))
        um = data.get("usageMetadata", {})
        thoughts = um.get("thoughtsTokenCount", 0)
        usage = Usage(input_tokens=um.get("promptTokenCount", 0), cached_input_tokens=um.get("cachedContentTokenCount", 0),
                      output_tokens=um.get("candidatesTokenCount", 0) + thoughts, reasoning_tokens=thoughts)
        return LLMResult(text, usage, self.name, data.get("modelVersion", self.model), latency,
                         stop_reason=str(cand.get("finishReason", "")), raw={"responseId": data.get("responseId", "")})


# --------------------------------------------------------------------------
# offline replay (tests / pipeline dry runs)
# --------------------------------------------------------------------------
class Replay(Provider):
    type = "replay"

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.responses = [Path(p) for p in cfg.get("responses", [])]
        self.calls = 0

    def generate(self, system, turns):
        if self.calls >= len(self.responses):
            raise ProviderError("replay provider has no more saved responses")
        text = self.responses[self.calls].read_text(encoding="utf-8-sig")
        self.calls += 1
        return LLMResult(text, Usage(), self.name, "replay", 0.0, stop_reason="replay")


ADAPTERS = {c.type: c for c in (OpenAIResponses, OpenAIChat, Anthropic, Gemini, Replay)}


# --------------------------------------------------------------------------
# config + cost
# --------------------------------------------------------------------------
def load_config(path):
    import yaml
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return data.get("providers", {})


def make_provider(name, config_path=None, overrides=None):
    cfgs = load_config(config_path) if config_path else {}
    if name not in cfgs and not overrides:
        raise ProviderError(f"provider {name!r} not found in {config_path}")
    cfg = dict(cfgs.get(name, {}))
    cfg.update(overrides or {})
    kind = cfg.get("type")
    if kind not in ADAPTERS:
        raise ProviderError(f"provider {name}: unknown type {kind!r}; choose from {sorted(ADAPTERS)}")
    return ADAPTERS[kind](name, cfg)


def cost_usd(usage, prices):
    """Prices are USD per 1M tokens: input, cached_input, cache_write, output.

    Returns None when prices are not configured, never a fake zero.
    """
    if not prices or prices.get("input") is None or prices.get("output") is None:
        return None
    fresh = usage.input_tokens - usage.cached_input_tokens - usage.cache_write_tokens
    total = (fresh * prices["input"]
             + usage.cached_input_tokens * prices.get("cached_input", prices["input"])
             + usage.cache_write_tokens * prices.get("cache_write", prices["input"])
             + usage.output_tokens * prices["output"])
    return round(total / 1e6, 6)
