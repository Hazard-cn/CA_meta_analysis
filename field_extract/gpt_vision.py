"""OpenAI Standard vision receipts; use only on requested source images."""
import json
import os
import sqlite3
import time
from contextlib import closing,contextmanager
from datetime import datetime,timezone
from pathlib import Path

from openai import OpenAI, APIStatusError
from .library import REPORT,digest

MODEL="gpt-6.1-terra"


def read_credential():
    if os.environ.get("OPENAI_API_KEY"):return os.environ["OPENAI_API_KEY"]
    path=os.environ.get("CA_OPENAI_ENV_FILE")
    if path:
        for row in Path(path).read_text(encoding="utf-8-sig").splitlines():
            name,sep,value=row.strip().partition("=")
            if sep and name.strip()=="OPENAI_API_KEY":return value.strip().strip('"').strip("'")
    raise RuntimeError("No authorized OpenAI credential available")


def complete_image(paper,stage,instructions,blocks,max_usd):
    inputs=[dict(type="input_text",text=b["text"]) if b["type"]=="text" else
            dict(type="input_image",image_url=b["image_url"]["url"],detail="high") for b in blocks]
    inputs.insert(0,dict(type="input_text",text="Return the requested digitization as a JSON object."))
    if not any(x["type"]=="input_image" for x in inputs):raise ValueError("Vision requests require original images")
    args=dict(model=MODEL,instructions=instructions,input=[dict(role="user",content=inputs)],
              reasoning={"effort":"high"},text={"format":{"type":"json_object"}},service_tier="default",
              store=False,max_output_tokens=12000)
    key=digest(json.dumps(args,ensure_ascii=False).encode())
    @contextmanager
    def db():
        cn=sqlite3.connect(REPORT/"gpt_vision.sqlite3",timeout=30)
        with closing(cn),cn:
            yield cn
    with db() as cn:
        cn.execute("CREATE TABLE IF NOT EXISTS calls(key TEXT PRIMARY KEY,paper TEXT,stage TEXT,state TEXT,held REAL,spent REAL,started TEXT,elapsed REAL,receipt TEXT)")
        prior=cn.execute("SELECT state,receipt FROM calls WHERE key=?",(key,)).fetchone()
        if prior:
            if prior[0]=="done":return json.loads(json.loads(prior[1])["content"])
            raise RuntimeError("Unresolved prior vision request; reservation retained")
    with OpenAI(api_key=read_credential(),base_url="https://api.openai.com/v1",max_retries=0,timeout=240) as client:
        count=client.responses.input_tokens.count(model=MODEL,instructions=instructions,input=args["input"]).input_tokens
        if count+args["max_output_tokens"]>272000:raise ValueError("Long-context vision request excluded")
        held=((count+512)*1.25+args["max_output_tokens"]*5)/1e6
        with db() as cn:
            cn.execute("BEGIN IMMEDIATE")
            total=cn.execute("SELECT COALESCE(SUM(COALESCE(spent,held)),0) FROM calls").fetchone()[0]
            if total+held>min(160.11,max_usd):raise RuntimeError("GPT vision trial cap reached")
            cn.execute("INSERT INTO calls VALUES(?,?,?,'pending',?,NULL,?,NULL,NULL)",
                       (key,paper,stage,held,datetime.now(timezone.utc).isoformat()))
        start=time.monotonic()
        try:
            r=client.responses.create(**args)
        except APIStatusError as exc:
            with db() as cn:
                cn.execute("UPDATE calls SET state=?,spent=?,elapsed=?,receipt=? WHERE key=?",
                           ("http_"+str(exc.status_code),0 if exc.status_code in {400,401,403} else None,
                            time.monotonic()-start,json.dumps({"status":exc.status_code,"request_id":exc.request_id}),key))
            raise
    usage=r.usage.model_dump() if r.usage else {}
    inp=usage.get("input_tokens");out=usage.get("output_tokens")
    cached=(usage.get("input_tokens_details") or {}).get("cached_tokens",0)
    written=(usage.get("input_tokens_details") or {}).get("cache_write_tokens",0) or 0
    spent=(inp-cached-written+cached*.05+written*1.25+out*5)/1e6 if inp is not None and out is not None else None
    receipt=dict(model=r.model,id=r.id,status=r.status,usage=usage,content=r.output_text,request_sha256=key)
    valid=False
    if r.status=="completed":
        try:valid=isinstance(json.loads(r.output_text),dict)
        except ValueError:pass
    with db() as cn:
        cn.execute("UPDATE calls SET state=?,spent=?,elapsed=?,receipt=? WHERE key=?",
                   ("done" if valid else "incomplete",spent,time.monotonic()-start,json.dumps(receipt,ensure_ascii=False),key))
    if not valid:raise ValueError("Incomplete vision result retained")
    return json.loads(r.output_text)
