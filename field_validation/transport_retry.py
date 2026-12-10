"""Resume one documented interrupted image request with the original idempotency key."""
import contextlib
import json
import re
import time
from datetime import datetime,timezone
from unittest.mock import patch
from field_extract.library import digest,read_json,save
from field_extract_visual import api


def interrupted(message):
    return any(v in message for v in ("response.completed","incomplete chunked read","Connection error."))


def payload(model,prompt,items,limit):
    return dict(model=model,instructions=prompt,input=[dict(role="user",content=[
        dict(type="input_text",text="Read original images and return JSON."),*items])],
        reasoning={"effort":"high"},text={"format":{"type":"json_object"}},
        max_output_tokens=limit,store=False,service_tier="default")


def nonstream(pid,stage,model,prompt,items,cap,limit,original_key):
    raise PermissionError("Historical mixed-use requests cannot be retried.")


@contextlib.contextmanager
def resume(folder,selected):
    if len(selected)!=1:raise ValueError("Resume a single recorded interruption")
    pid=selected[0]
    failure=read_json(folder/"prediction_errors"/(pid+".json"))
    archived={read_json(p)["original_request"] for p in (folder/"transport_recoveries").glob(pid+"_*.json")}
    history=list((folder/"prior_prediction_errors"/pid).glob("*.json"))
    earlier_interrupted=any(interrupted(read_json(p).get("message","")) for p in history)
    if not interrupted(failure.get("message","")) and not archived:
        raise ValueError("No recorded interruption of a completion event")
    verified=read_json(folder/"lock.json").get("engine")=="verified_sources"
    if verified:
        from field_extract_verified.transport import request as original
    else:
        original=api.request
    def recover(paper,stage,model,prompt,items,cap,limit=16000):
        try:return original(paper,stage,model,prompt,items,cap,limit)
        except Exception as exc:
            if paper!=pid:raise
            base=digest(json.dumps(payload(model,prompt,items,limit),ensure_ascii=False,separators=(",",":")).encode())
            retry_key=digest((base+":retry1").encode())
            found=re.fullmatch(r"Unsettled prior request ([0-9a-f]{64})",str(exc))
            if found:
                key=found[1]
                if key not in archived and not interrupted(failure.get("message","")) and not earlier_interrupted:raise
                why=failure
            elif interrupted(str(exc)):
                why=dict(kind=type(exc).__name__,message=str(exc)[:250])
                with api.ledger() as db:
                    keys=[row[0] for row in db.execute("SELECT key FROM calls WHERE key in (?,?) AND paper=? AND stage=? AND state='pending' ORDER BY started DESC",(base,retry_key,pid,stage))]
                if not keys:raise
                key=keys[0]
            else:raise
            with api.ledger() as db:
                entry=db.execute("SELECT paper,stage,state FROM calls WHERE key=?",(key,)).fetchone()
            if entry!=(pid,stage,"pending"):raise
            # The first hold remains intact. The provider sees the identical scientific
            # payload and idempotency key. The retry has its own reservation and receipt.
            record=folder/"transport_recoveries"/(pid+"_"+key[:12]+".json")
            if not record.is_file():
                save(record,dict(paper=pid,stage=stage,original_request=key,error=why,prior_cost_hold_preserved=True))
            args=(pid,stage,model,prompt,items,cap,limit)
            if key==retry_key:
                return nonstream(*args,base)
            if key!=base:raise ValueError("Ledger request does not match either recorded attempt")
            try:return api._once(*args,1)
            except Exception as retry_error:
                if not (str(retry_error)=="Unsettled prior request "+retry_key or interrupted(str(retry_error))):
                    raise
                return nonstream(*args,base)
    target="field_extract_verified.read.request" if verified else "field_extract_visual.read.request"
    with patch(target,recover):yield
