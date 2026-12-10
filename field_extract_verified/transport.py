"""Keep failed-stream reservations and safely resume the same image request once."""
import json
from openai import APIStatusError
from field_extract_visual import api
from field_extract.gpt_vision import complete_image
from field_extract.library import digest


def request(pid,stage,model,prompt,items,cap,limit=16000):
    # Derive the same scientific payload identity used by the shared image ledger.
    args=dict(model=model,instructions=prompt,input=[dict(role="user",content=[
        dict(type="input_text",text="Read original images and return JSON."),*items])],
        reasoning={"effort":"high"},text={"format":{"type":"json_object"}},
        max_output_tokens=limit,store=False,service_tier="default")
    key=digest(json.dumps(args,ensure_ascii=False,separators=(",",":")).encode())
    retry_key=digest((key+":retry1").encode())
    def recorded_interruption(which):
        with api.ledger() as db:
            db.execute("UPDATE calls SET state='stream_interrupted' WHERE key=? AND paper=? AND stage=? AND state='pending'",
                       (which,pid,stage))
    def alternate_transport():
        blocks=[dict(type="text",text=i["text"]) if i["type"]=="input_text" else
                dict(type="image_url",image_url=dict(url=i["image_url"])) for i in items]
        return complete_image(pid,stage+"_nonstream_original",prompt,blocks,cap)
    def direct_retry():
        with api.ledger() as db:
            prior=db.execute("SELECT state FROM calls WHERE key=?",(retry_key,)).fetchone()
        if prior==("stream_interrupted",):return alternate_transport()
        try:return api._once(pid,stage,model,prompt,items,cap,limit,1)
        except RuntimeError as exc:
            if "Didn't receive a `response.completed` event" not in str(exc):raise
            recorded_interruption(retry_key)
            return alternate_transport()
    with api.ledger() as db:
        existing=db.execute("SELECT state FROM calls WHERE key=?",(key,)).fetchone()
    if existing==("stream_interrupted",):
        return direct_retry()
    try:
        return api.request(pid,stage,model,prompt,items,cap,limit)
    except RuntimeError as err:
        if "Didn't receive a `response.completed` event" not in str(err):raise
        with api.ledger() as db:
            changed=db.execute("UPDATE calls SET state='stream_interrupted' WHERE key=? AND paper=? AND stage=? AND state='pending'",
                               (key,pid,stage)).rowcount
        if changed!=1:raise
        return direct_retry()
    except APIStatusError as err:
        # A token-count request can fail before a billable request is reserved.
        with api.ledger() as db:
            existing=db.execute("SELECT state FROM calls WHERE key=?",(key,)).fetchone()
        if existing or err.status_code not in (429,500,502,503,504,520):raise
        return api.request(pid,stage,model,prompt,items,cap,limit)
