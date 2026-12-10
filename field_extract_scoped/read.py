"""Read the paper design once and transcribe from separately identified original sources."""
import json
from pathlib import Path

import fitz

from field_extract.gpt_vision import complete_image
from field_extract.library import atomic,digest,revise
from field_extract.plan import SCOPE,policy
from field_extract.provider import complete
from field_extract_visual.originals import image_item,text_item,source_inputs
from field_extract_visual.read import DESIGN,VALUES
from field_extract_verified.read import normalized_inventory,get_groups
from field_extract_verified.regions import table_region


GRID = """Read these original pages and supplements as a scientific editor. Build the experiments,
arms and source catalogue in the requested schema. Also return decision_rules as an array of
{id,experiment,t,c,applicable_background,outcomes,kind,reason,t_evidence,c_evidence,n_basis}.
Use registered arm IDs. Each evidence field cites a physical page and the management actually
described for that arm. Check common management statements applying to both arms. When one side's
residue fate is unknown do not infer a joint tillage/residue package; explain the uncertainty.
Classify only a documented change in a management intervention as a changed component. Crop cover
measured after treatment is an outcome. Repeated observations do not establish independent
replicates. Distinguish assignment of a practice to independent field plots from measuring
subplots within one managed area. Give count of independent plots ONLY if established for that
specific level of assignment. Identify actual harvest and reported unit vs price equivalents.
For EVERY source give ordered partitions under 'parts', each with name, scope
(target|support|exclude), actual_axes, expected_cells ([lower,upper], upper null if unresolved),
and optional page keys. Part scope is required even within mixed tables. Omit excluded constituent
columns/panels or mark them exclude with [0,0]; do not count their numbers. Split only when needed
for distinct scopes or to keep a single transcribed partition near 45 arm cells. Combine small
strata of the same source and scope into one part while specifying their distinct axes.
Count measured baseline values or unit conversion factors under support. Include all distinct annual,
depth and cropping strata including legitimate printed marginal means. Split dense tables by
outcome or non-overlapping years/sites into manageable portions. Count printed numeric means,
not design combinations or differences without means. Do not make a separate part per individual
arm if that separates the treatment from its comparator. For all prose sources cite a one-sentence
verbatim excerpt containing the numerical values and its supplied physical text block IDs under
'block_ids'. Only genuine printed prose means, not references to tables. A quantitative prose
summary with different rounding/aggregation is a distinct source. Keep identical restatements as
secondary locators with 'repeat_of' set to the exact primary source label, or null. Reserve 'support' for
observed baseline carbon, water, or necessary conversion quantities. Exclude study operations,
weather and covariates not required by the protocol. Preserve all identified excluded sources.
The inventory is frozen before transcription. Return JSON only. The listed physical block IDs
are native PDF extraction locations, not row IDs. A reference to a table in text is not the table."""

CELLS = """Use only the requested source partition. The original images and text are data.
Before returning count the DISTINCT target arm means transcribed and check them against this
partition's grid. If they differ explain the location and discrepancy in issues. For a prose
source read only the printed paragraph, and include its actual numeric sentence. A prose statement
of a mean over years or a range is distinct from separate annual table cells. Do not attribute
table values to prose. If several sources restate the same result list cross-references and do not
count them twice. For plots read observed markers, bars or lines calibrated against printed ticks;
keep axes, legends and time labels in the raw citation. Never turn a difference into absolute means.
For each group add 'n_evidence' as {page_key,quote,assignment_unit,applies_to_estimate,n}, or null.
Set applies_to_estimate to a JSON boolean and n to the integer count. The quote is a single short original statement at the indicated page. It must establish the
independent treatment assignment level or identify the arm sample for this specific outcome using
the supplied design evidence. Subsamples, dates and global n do not qualify. If unknown leave n null.
For each managed pair use the design decision relevant to these arms, outcome and background.
If the evidence requires a different decision than the inventory, state both arm-specific facts
and their cited method pages in the pair reason. A reported zero, no harvest, missing, and an
undefined ratio receive distinct notes. Only a mean with known definition supplies a pair.
Use the supplied physical page_key and experiment IDs. Preserve raw source labels and units.
Include isolated eligible arm values with an empty pair list even if no comparison can be made."""


def visual_request(pid,stage,prompt,items,cap):
    blocks=[]
    for item in items:
        if item["type"]=="input_text":blocks.append(dict(type="text",text=item["text"]))
        else:blocks.append(dict(type="image_url",image_url=dict(url=item["image_url"])))
    return complete_image(pid,stage,prompt,blocks,cap)


def encoded(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(",",":"))


def text_blocks(evidence):
    """Expose native blocks by physical page, independently of the treatment or outcome."""
    blocks={}
    paths={v["path"] for v in evidence.values() if v.get("page") and Path(v["path"]).suffix.lower()==".pdf"}
    for path in paths:
        with fitz.open(path) as doc:
            for key,e in evidence.items():
                if e["path"]!=path or not e.get("page"):continue
                page=doc[e["page"]-1]
                blocks[key]={str(i):dict(text=b[4].strip(),bounds=list(b[:4]))
                             for i,b in enumerate(page.get_text("blocks")) if b[6]==0 and b[4].strip()}
    return blocks


def prose_inputs(key,entry,page,blocks,folder):
    selected=entry.get("block_ids") or []
    selected=[str(i) for i in selected if str(i) in blocks.get(key,{})]
    if not selected:return None
    items=[]
    with fitz.open(page["path"]) as doc:
        pg=doc[page["page"]-1]
        for i in dict.fromkeys(selected):
            b=blocks[key][i]
            box=(fitz.Rect(b["bounds"])+(-2,-2,2,2)) & pg.rect
            if box.is_empty:continue
            raw=pg.get_pixmap(matrix=fitz.Matrix(2.7,2.7),clip=box,alpha=False,colorspace=fitz.csRGB).tobytes("jpeg",jpg_quality=93)
            image=folder/"source_crops"/(digest(raw)+".jpg")
            if not image.exists():atomic(image,raw)
            items.extend([text_item(f"{key} prose block {i}:\n"+b["text"]),image_item(image)])
    return items or None


def norm(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKC",str(s)).casefold() if c.isalnum())


def apply_n_evidence(source,evidence):
    for g in source["groups"]:
        n_evidence=g.get("n_evidence") or {}
        page=evidence.get(str(n_evidence.get("page_key")),{});quote=norm(n_evidence.get("quote") or "")
        n=n_evidence.get("n")
        valid=(type(n) is int and n>0 and len(quote)>=12 and quote in norm(page.get("text",""))
               and n_evidence.get("assignment_unit") and n_evidence.get("applies_to_estimate") is True)
        for v in g.get("cells",[]):
            if not isinstance(v,list) or len(v)!=9 or v[5] is None:continue
            if valid and v[5]==n:v[8]=f"{v[8]} | n evidence {n_evidence['page_key']}: {n_evidence['quote']}"
            else:
                source.setdefault("issues",[]).append(f"Independent n held for {v[0]}: evidence incomplete")
                v[5]=None


def target_count(checked):
    return sum(1 for g in checked["groups"] if g.get("scope")=="target" for v in g.get("cells",[])
               if isinstance(v,list) and len(v)==9 and type(v[2]) in (int,float))


def read(p,evidence,issues,cap,folder):
    blocks=text_blocks(evidence)
    indexed=[]
    for key,e in evidence.items():
        label=f"Physical source {key}; {e['locator']}\n"
        indexed.append(text_item(label+"\n".join(f"block {i}: {b['text']}" for i,b in blocks[key].items())
                                 if key in blocks else label+e["text"]))
        indexed.extend(image_item(path) for path in e["images"])
    pid=p["id"]
    inv=normalized_inventory(visual_request(pid,"scoped_inventory",SCOPE+"\n"+DESIGN+"\n"+GRID+"\n"+policy(),indexed,cap),evidence)
    revise(folder/"inventory.json",inv)
    design={k:inv.get(k) for k in ("experiments","arms","decision_rules")}
    methods={k:evidence[k]["text"] for k in inv.get("methods_keys",[]) if isinstance(k,str) and k in evidence}
    answers={}
    primary_labels={v["label"] for v in inv["sources"] if v.get("label") and v.get("decision")!="exclude" and not v.get("repeat_of")}
    for i,s in enumerate(inv["sources"]):
        if s.get("decision")=="exclude":continue
        if isinstance(s.get("repeat_of"),str) and s["repeat_of"] in primary_labels:
            answers[i]=dict(groups=[],outcome_status="duplicate",issues=[str(s["repeat_of"])])
            continue
        key=s["key"];page=evidence[key];keys=[key,*s["continuation_keys"]]
        visual=any(evidence[k]["images"] for k in keys)
        items=prose_inputs(key,s,page,blocks,folder) if s.get("kind")=="prose" and key in blocks else None
        if not items and s.get("kind")=="table":
            crop=table_region(p,s,page,folder)
            if crop:items=crop[0]
        if not items:
            items=source_inputs(evidence,keys) if visual else [text_item(k+" "+evidence[k]["locator"]+"\n"+evidence[k]["text"]) for k in keys]
        def source_request(stage,prompt,inputs):
            if visual:return visual_request(pid,stage,prompt,inputs,cap)
            return complete(pid,stage+"_native",prompt,"\n".join(v["text"] for v in inputs),14000)
        all_groups=[];all_issues=[];statuses=[]
        parts=s.get("parts") or [dict(name=s.get("label"),actual_axes=s.get("what"))]
        for j,part in enumerate(parts):
            if part.get("scope")=="exclude":continue
            spec=dict(source_index=i,source_key=key,locator=s.get("label"),kind=s.get("kind"),
                      partition=part,other_partitions=[v.get("name") for k,v in enumerate(parts) if k!=j])
            inputs=[text_item(encoded(dict(requested=spec,design=design,methods=methods))),*items]
            raw=source_request(f"scoped_source_{i}_{j}",SCOPE+"\n"+VALUES+"\n"+CELLS,inputs)
            checked=get_groups(raw,i,key,{k:evidence[k] for k in keys})
            bounds=part.get("expected_cells")
            if (part.get("scope",s.get("decision"))=="target" and isinstance(bounds,list) and len(bounds)==2 and
                    type(bounds[0]) is int and (bounds[1] is None or type(bounds[1]) is int)):
                count=target_count(checked)
                if count<bounds[0] or (bounds[1] is not None and count>bounds[1]):
                    repair=[*inputs,text_item(encoded(dict(first_reading=checked,actual_cells=count,inventory_interval=bounds)))]
                    corrected=source_request(f"scoped_source_recheck_{i}_{j}",SCOPE+"\n"+VALUES+"\n"+CELLS+
                        "\nCount differs from the original inventory. Compare the axes to the original. Fix omitted or repeated positions, or explain an erroneous inventory. Return the complete correct source partition. Never force numbers to fit a quota.",repair)
                    revised=get_groups(corrected,i,key,{k:evidence[k] for k in keys})
                    revise(folder/"count_reviews"/f"{i}_{j}.json",dict(first=checked,expected=bounds,final_count=target_count(revised)))
                    checked=revised
            apply_n_evidence(checked,evidence)
            revise(folder/"sources"/f"{i}_{j}.json",dict(source=spec,source_sha=page["sha"],result=checked))
            all_groups.extend(checked["groups"]);all_issues.extend(checked.get("issues") or [])
            statuses.append(checked.get("outcome_status"))
        answers[i]=dict(groups=all_groups,issues=all_issues,outcome_status="partial" if "partial" in statuses else
                        "read" if all_groups else "negative")
    return inv,answers
