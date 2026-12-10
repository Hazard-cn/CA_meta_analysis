"""Paid calls with a shared reservation ledger and content-addressed receipts."""
import json
import os
import sqlite3
import time
from contextlib import closing,contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .library import REPORT, digest

ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
CAP = 400_000_000  # micro-yuan, shared across invocations and run directories
LEDGER = REPORT / "usage.sqlite3"
CST = timezone(timedelta(hours=8))


class IncompleteAnswer(ValueError):
    """A paid answer was retained but could not be consumed as complete JSON."""


def off_peak(now):
    local = now.astimezone(CST)
    return local.weekday() >= 5 or not (9 <= local.hour < 12 or 14 <= local.hour < 18)


def key_value():
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key and os.environ.get("CA_DEEPSEEK_ENV_FILE"):
        for line in Path(os.environ["CA_DEEPSEEK_ENV_FILE"]).read_text(encoding="utf-8-sig").splitlines():
            name, sep, val = line.strip().partition("=")
            if sep and name.strip() == "DEEPSEEK_API_KEY":
                key = val.strip().strip('"').strip("'")
    if not key:
        raise RuntimeError("Set DEEPSEEK_API_KEY or CA_DEEPSEEK_ENV_FILE")
    return key


@contextmanager
def database():
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(LEDGER, timeout=30)
    conn.execute("""CREATE TABLE IF NOT EXISTS calls
                 (key TEXT PRIMARY KEY, paper TEXT, stage TEXT, state TEXT, held INTEGER,
                  spent INTEGER, started TEXT, elapsed REAL, receipt TEXT)""")
    with closing(conn),conn:
        yield conn


def complete(paper, stage, system, user, max_tokens, cap_cny=400):
    payload = dict(model=MODEL, messages=[dict(role="system",content=system),dict(role="user",content=user)],
                   max_tokens=max_tokens, thinking={"type":"disabled"}, response_format={"type":"json_object"},
                   stream=False, temperature=0)
    body = json.dumps(payload, ensure_ascii=False, separators=(",",":")).encode()
    key = digest(body)
    # Bound text tokens by UTF-8 bytes, including the base64 representation for any images.
    # Reserve peak rates even while dispatch is restricted to off-peak.
    reserve = (len(body) + 2048) * 2 + max_tokens * 8
    now = datetime.now(timezone.utc)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT state,receipt FROM calls WHERE key=?", (key,)).fetchone()
        if prior:
            if prior[0] == "done":
                return json.loads(json.loads(prior[1])["content"])
            if prior[0]=="incomplete":raise IncompleteAnswer("Cached incomplete answer "+key)
            raise RuntimeError("Request already reserved or unresolved: " + key)
        peak_guard = not off_peak(now) or not off_peak(now+timedelta(minutes=6))
        if peak_guard:
            allowed = os.environ.get("CA_BLIND_TEST_PEAK_MANIFEST")
            if not allowed or paper not in json.loads(Path(allowed).read_text(encoding="utf-8-sig"))["ids"]:
                raise RuntimeError("DeepSeek peak window. Resume in an off-peak window.")
        credential = key_value()
        total = db.execute("SELECT COALESCE(SUM(COALESCE(spent,held)),0) FROM calls").fetchone()[0]
        if total + reserve > min(CAP, int(cap_cny * 1e6)):
            raise RuntimeError("Cumulative budget including reservations would be exceeded")
        db.execute("INSERT INTO calls VALUES(?,?,?,?,?,NULL,?,NULL,NULL)",
                   (key,paper,stage,"pending",reserve,now.isoformat()))
    start = time.monotonic()
    try:
        response = requests.post(ENDPOINT, data=body, headers={"Content-Type":"application/json",
                                 "Authorization":"Bearer "+credential},timeout=(20,240),allow_redirects=False)
    except (requests.ConnectionError, requests.Timeout) as exc:
        # Leave a durable reservation on ambiguous transport failures.
        if isinstance(exc, requests.ConnectionError) and any(s in str(exc) for s in ("10013","11001","Failed to resolve","Failed to establish a new connection","actively refused")):
            # Socket creation or DNS failed before dispatch.
            with database() as db:
                db.execute("DELETE FROM calls WHERE key=? AND state='pending'",(key,))
        raise RuntimeError("DeepSeek network transport: "+type(exc).__name__) from None
    if response.status_code != 200:
        with database() as db:
            db.execute("UPDATE calls SET state=?,elapsed=? WHERE key=?",("http_"+str(response.status_code),time.monotonic()-start,key))
        raise RuntimeError("DeepSeek HTTP "+str(response.status_code))
    raw = response.json()
    choice = raw["choices"][0]
    usage = raw.get("usage") or {}
    content = choice["message"].get("content")
    cost = None
    if all(type(usage.get(k)) is int and usage[k]>=0 for k in ("prompt_tokens","completion_tokens")):
        hit = usage.get("prompt_cache_hit_tokens",0)
        multiplier = 2 if peak_guard or not off_peak(datetime.now(timezone.utc)) else 1
        cost = round(multiplier*(hit*.02 + (usage["prompt_tokens"]-hit) + usage["completion_tokens"]*4))
    receipt = dict(id=raw.get("id"),model=raw.get("model"),usage=usage,content=content,
                   finish=choice.get("finish_reason"),request_sha256=key,peak_or_boundary=peak_guard)
    valid = False
    if choice.get("finish_reason")=="stop" and isinstance(content,str):
        try:
            valid = isinstance(json.loads(content),dict)
        except ValueError:
            pass
    with database() as db:
        db.execute("UPDATE calls SET state=?,spent=?,elapsed=?,receipt=? WHERE key=?",
                   ("done" if valid else "incomplete",cost,time.monotonic()-start,json.dumps(receipt,ensure_ascii=False),key))
    if not valid:
        raise IncompleteAnswer("Incomplete provider response saved to the usage ledger")
    return json.loads(content)
