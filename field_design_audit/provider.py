"""A text-only reasoning call sharing the extraction project's CNY reservations."""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from field_extract.library import digest,read_json
from field_extract.provider import CAP, ENDPOINT, database, key_value, off_peak


def complete(pid,system,payload,model):
    if model not in ("deepseek-v4-pro","deepseek-flash"):
        raise ValueError("Unsupported text audit model")
    max_out=24000
    args=dict(model=model,messages=[dict(role="system",content=system),dict(role="user",content=payload)],
              max_tokens=max_out,thinking={"type":"enabled"},reasoning_effort="low",
              response_format={"type":"json_object"},stream=False)
    body=json.dumps(args,ensure_ascii=False,separators=(",",":")).encode()
    key=digest(body)
    hit,miss,out=(.30,9,27) if model=="deepseek-v4-pro" else (.04,2,8)
    hold=(len(body)+2048)*miss+max_out*out
    now=datetime.now(timezone.utc)
    peak=not off_peak(now) or not off_peak(now+timedelta(minutes=6))
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        prior=db.execute("SELECT state,receipt FROM calls WHERE key=?",(key,)).fetchone()
        if prior:
            if prior[0]=="done":return json.loads(json.loads(prior[1])["content"])
            raise RuntimeError("Unsettled or incomplete design review; receipt retained")
        manifest=os.getenv("CA_BLIND_TEST_PEAK_MANIFEST")
        if peak and (not manifest or pid not in read_json(Path(manifest))["ids"]):
            raise RuntimeError("Peak use is restricted to the authorized blind cohort")
        total=db.execute("SELECT coalesce(sum(coalesce(spent,held)),0) FROM calls").fetchone()[0]
        if total+hold>CAP:raise RuntimeError("Cumulative CNY 400 cap")
        credential=key_value()
        db.execute("INSERT INTO calls VALUES(?,?,?,?,?,NULL,?,NULL,NULL)",
                   (key,pid,"management_evidence_"+model,"pending",hold,now.isoformat()))
    begin=time.monotonic()
    response=requests.post(ENDPOINT,data=body,headers={"Content-Type":"application/json","Authorization":"Bearer "+credential},
                           timeout=(20,300),allow_redirects=False)
    if response.status_code!=200:
        with database() as db:db.execute("UPDATE calls SET state=?,elapsed=? WHERE key=?",
            ("http_"+str(response.status_code),time.monotonic()-begin,key))
        raise RuntimeError(f"Text design review HTTP {response.status_code}")
    packet=response.json();choice=packet["choices"][0];usage=packet.get("usage") or {}
    content=choice["message"].get("content")
    spent=None
    if all(isinstance(usage.get(k),int) for k in ("prompt_tokens","completion_tokens")):
        cached=usage.get("prompt_cache_hit_tokens") or 0
        multiplier=1 if peak or not off_peak(datetime.now(timezone.utc)) else .5
        spent=round(multiplier*(cached*hit+(usage["prompt_tokens"]-cached)*miss+usage["completion_tokens"]*out))
    try:result=json.loads(content)
    except (TypeError,ValueError):result=None
    valid=choice.get("finish_reason")=="stop" and isinstance(result,dict)
    receipt=dict(content=content,usage=usage,id=packet.get("id"),model=packet.get("model"),
                 finish_reason=choice.get("finish_reason"),request_sha256=key)
    with database() as db:
        db.execute("UPDATE calls SET state=?,spent=?,elapsed=?,receipt=? WHERE key=?",
                   ("done" if valid else "incomplete",spent,time.monotonic()-begin,json.dumps(receipt,ensure_ascii=False),key))
    if not valid:raise ValueError("Incomplete design audit")
    return result
