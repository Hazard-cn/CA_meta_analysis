"""Read each original source, with a bounded continuation for a confirmed truncated answer."""
import json

from field_extract.gpt_vision import MODEL
from field_extract.library import digest, revise
from field_extract.plan import SCOPE,policy
from field_extract.provider import complete,IncompleteAnswer
from field_extract_scoped.read import (CELLS,GRID,DESIGN,VALUES,apply_n_evidence,encoded,
    get_groups,image_item,normalized_inventory,prose_inputs,source_inputs,table_region,
    target_count,text_blocks,text_item,visual_request)
from field_extract_visual.api import ledger,request


def checked_image(pid,stage,prompt,items,cap):
    try:return visual_request(pid,stage,prompt,items,cap)
    except (ValueError,RuntimeError) as exc:
        if str(exc) not in ("Incomplete vision result retained","Unresolved prior vision request; reservation retained"):
            raise
        # The primary reader's ledger distinguishes a delivered but truncated response
        # from a request whose delivery is unknown. Only the first permits this fallback.
        inputs=[dict(type="input_text",text="Return the requested digitization as a JSON object.")]
        for item in items:
            if item["type"]=="input_text":inputs.append(dict(type="input_text",text=item["text"]))
            else:inputs.append(dict(type="input_image",image_url=item["image_url"],detail="high"))
        payload=dict(model=MODEL,instructions=prompt,input=[dict(role="user",content=inputs)],
            reasoning={"effort":"high"},text={"format":{"type":"json_object"}},service_tier="default",
            store=False,max_output_tokens=12000)
        key=digest(json.dumps(payload,ensure_ascii=False).encode())
        with ledger() as db:
            origin=db.execute("SELECT state FROM calls WHERE key=? AND paper=?",(key,pid)).fetchone()
        if origin!=("incomplete",):raise
    return request(pid,"checked_extended_"+stage,"gpt-6.2-sol",prompt,items,cap,24000)


def read(p,evidence,issues,cap,folder):
    blocks=text_blocks(evidence);index=[]
    for key,source in evidence.items():
        label=f"Physical source {key}; {source['locator']}\n"
        body="\n".join(f"block {i}: {b['text']}" for i,b in blocks[key].items()) if key in blocks else source["text"]
        index.append(text_item(label+body))
        index.extend(image_item(path) for path in source["images"])
    pid=p["id"]
    raw=checked_image(pid,"scoped_inventory",SCOPE+"\n"+DESIGN+"\n"+GRID+"\n"+policy(),index,cap)
    inv=normalized_inventory(raw,evidence);revise(folder/"inventory.json",inv)
    design={k:inv.get(k) for k in ("experiments","arms","decision_rules")}
    methods={k:evidence[k]["text"] for k in inv.get("methods_keys",[]) if isinstance(k,str) and k in evidence}
    primary={s["label"] for s in inv["sources"] if s.get("label") and s.get("decision")!="exclude" and not s.get("repeat_of")}
    answers={}
    for i,s in enumerate(inv["sources"]):
        if s.get("decision")=="exclude":continue
        if isinstance(s.get("repeat_of"),str) and s["repeat_of"] in primary:
            answers[i]=dict(groups=[],outcome_status="duplicate",issues=[s["repeat_of"]]);continue
        key=s["key"];keys=[key,*s["continuation_keys"]];available={k:evidence[k] for k in keys}
        page=evidence[key];visual=any(v["images"] for v in available.values())
        items=prose_inputs(key,s,page,blocks,folder) if s.get("kind")=="prose" and key in blocks else None
        if not items and s.get("kind")=="table":
            crop=table_region(p,s,page,folder)
            if crop:items=crop[0]
        if not items:
            items=source_inputs(evidence,keys) if visual else [text_item(k+" "+v["locator"]+"\n"+v["text"]) for k,v in available.items()]
        def transcribe(stage,prompt,inputs):
            if visual:result=checked_image(pid,stage,prompt,inputs,cap)
            else:
                text="\n".join(v["text"] for v in inputs)
                try:result=complete(pid,stage+"_native",prompt,text,14000)
                except IncompleteAnswer:result=complete(pid,"checked_extended_"+stage+"_native",prompt,text,24000)
            return get_groups(result,i,key,available)
        parts=s.get("parts") or [dict(name=s.get("label"),actual_axes=s.get("what"))]
        groups=[];notes=[];statuses=[]
        for j,part in enumerate(parts):
            if part.get("scope")=="exclude":continue
            spec=dict(source_index=i,source_key=key,locator=s.get("label"),kind=s.get("kind"),
                partition=part,other_partitions=[v.get("name") for k,v in enumerate(parts) if k!=j])
            inputs=[text_item(encoded(dict(requested=spec,design=design,methods=methods))),*items]
            task=SCOPE+"\n"+VALUES+"\n"+CELLS
            section=transcribe(f"scoped_source_{i}_{j}",task,inputs)
            bounds=part.get("expected_cells")
            if (part.get("scope",s.get("decision"))=="target" and isinstance(bounds,list) and len(bounds)==2 and
                    type(bounds[0]) is int and (bounds[1] is None or type(bounds[1]) is int)):
                count=target_count(section)
                if count<bounds[0] or (bounds[1] is not None and count>bounds[1]):
                    repair=[*inputs,text_item(encoded(dict(first_reading=section,actual_cells=count,inventory_interval=bounds)))]
                    corrected=transcribe(f"scoped_source_recheck_{i}_{j}",task+
                        "\nCount differs from the original inventory. Compare the axes to the original. Fix omitted or repeated positions, or explain an erroneous inventory. Return the complete correct source partition. Never force numbers to fit a quota.",repair)
                    revise(folder/"count_reviews"/f"{i}_{j}.json",dict(first=section,expected=bounds,final_count=target_count(corrected)))
                    section=corrected
            apply_n_evidence(section,evidence)
            revise(folder/"sources"/f"{i}_{j}.json",dict(source=spec,source_sha=page["sha"],result=section))
            groups.extend(section["groups"]);notes.extend(section.get("issues") or []);statuses.append(section.get("outcome_status"))
        answers[i]=dict(groups=groups,issues=notes,outcome_status="partial" if "partial" in statuses else "read" if groups else "negative")
    return inv,answers
