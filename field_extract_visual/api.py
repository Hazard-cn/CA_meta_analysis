"""Image-only requests for the original-page extraction path, sharing the project USD ledger."""
import json
import sqlite3
import time
from contextlib import closing,contextmanager
from datetime import datetime,timezone
from openai import OpenAI,APIStatusError
from field_extract.gpt_vision import read_credential
from field_extract.library import REPORT,digest

RATES={"gpt-6-luna":(.10,.01,.125,.50),"gpt-6.2-sol":(2,.10,2.5,10)}
class IncompleteVisual(ValueError):pass
class TransientHTTP(RuntimeError):pass

@contextmanager
def ledger():
    with closing(sqlite3.connect(REPORT/"gpt_vision.sqlite3",timeout=45)) as db,db:
        db.execute("CREATE TABLE IF NOT EXISTS calls(key TEXT PRIMARY KEY,paper TEXT,stage TEXT,state TEXT,held REAL,spent REAL,started TEXT,elapsed REAL,receipt TEXT)")
        yield db

def request(pid,stage,model,prompt,items,cap,limit=16000):
    for attempt in range(2):
        try:return _once(pid,stage,model,prompt,items,cap,limit,attempt)
        except TransientHTTP:
            if attempt:raise
            time.sleep(2)

def _once(pid,stage,model,prompt,items,cap,limit,attempt):
    if not any(x["type"]=="input_image" for x in items):raise ValueError("Original image required")
    args=dict(model=model,instructions=prompt,input=[dict(role="user",content=[dict(type="input_text",text="Read original images and return JSON."),*items])],
        reasoning={"effort":"high"},text={"format":{"type":"json_object"}},max_output_tokens=limit,store=False,service_tier="default")
    fingerprint=digest(json.dumps(args,ensure_ascii=False,separators=(",",":")).encode())
    key=fingerprint if not attempt else digest((fingerprint+":retry1").encode())
    with ledger() as db:
        row=db.execute("SELECT state,receipt FROM calls WHERE key=?",(key,)).fetchone()
        if row:
            if row[0]=="done":return json.loads(json.loads(row[1])["content"])
            if row[0]=="incomplete":raise IncompleteVisual("Cached incomplete visual request")
            if row[0] in {"http_429","http_500","http_502","http_503","http_504","http_520"}:raise TransientHTTP(row[0])
            raise RuntimeError("Unsettled prior request "+key)
    inp,hit,write,out=RATES[model]
    with OpenAI(api_key=read_credential(),base_url="https://api.openai.com/v1",max_retries=0,timeout=300) as api:
        count=api.responses.input_tokens.count(model=model,instructions=prompt,input=args["input"]).input_tokens
        if count+limit>272000:raise ValueError("Split long visual input")
        held=((count+512)*write+limit*out)/1e6
        with ledger() as db:
            db.execute("BEGIN IMMEDIATE")
            total=db.execute("SELECT coalesce(sum(coalesce(spent,held)),0) FROM calls").fetchone()[0]
            if total+held>min(cap,160.11):raise RuntimeError("Cumulative USD budget guard")
            db.execute("INSERT INTO calls VALUES(?,?,?,'pending',?,NULL,?,NULL,NULL)",(key,pid,stage,held,datetime.now(timezone.utc).isoformat()))
        start=time.monotonic()
        try:
            with api.responses.stream(**args,extra_headers={"Idempotency-Key":fingerprint}) as stream:
                r=stream.get_final_response()
        except APIStatusError as exc:
            with ledger() as db:
                db.execute("UPDATE calls SET state=?,spent=?,elapsed=?,receipt=? WHERE key=?",("http_"+str(exc.status_code),0 if exc.status_code in (400,401,403,429) else None,time.monotonic()-start,json.dumps({"status":exc.status_code}),key))
            if exc.status_code in {429,500,502,503,504,520}:raise TransientHTTP(str(exc.status_code)) from None
            raise RuntimeError(f"OpenAI status {exc.status_code}") from None
    u=r.usage.model_dump() if r.usage else {}
    details=u.get("input_tokens_details") or {}
    cached=details.get("cached_tokens",0) or 0;written=details.get("cache_write_tokens",0) or 0
    spent=None if "input_tokens" not in u or "output_tokens" not in u else ((u["input_tokens"]-cached-written)*inp+cached*hit+written*write+u["output_tokens"]*out)/1e6
    try:content=json.loads(r.output_text)
    except (TypeError,ValueError):content=None
    valid=r.status=="completed" and isinstance(content,dict)
    receipt=dict(id=r.id,model=r.model,status=r.status,usage=u,content=r.output_text,request_sha256=key)
    with ledger() as db:db.execute("UPDATE calls SET state=?,spent=?,elapsed=?,receipt=? WHERE key=?",("done" if valid else "incomplete",spent,time.monotonic()-start,json.dumps(receipt,ensure_ascii=False),key))
    if not valid:raise IncompleteVisual("Incomplete visual response saved")
    return content
