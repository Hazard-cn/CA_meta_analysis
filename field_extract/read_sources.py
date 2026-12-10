"""Read source values by printed stratum, retaining raw evidence for unresolved cells."""
import argparse
import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fitz

from .library import FIG_INDEX, REPORT, digest, read_json, revise
from .plan import SCOPE, sources
from .provider import complete, IncompleteAnswer

READ = """Read only the specified source, using the actual page(s), table axes, notes and frozen design.
Your response must be a JSON object with 'groups' and 'issues'. Return ALL raw reported arm means
in scope, even if no eligible pair; never invent marginal values or copy a marginal value across cells.
An observed mean and a simulation in adjacent columns differ. Crop means differ from system yield.
For prose, bind each mean on its actual physical page. Prefer the printed table over repeated prose.
For OCR errors use the original evidence and flag the conflict. If the graphic is a regression, omit fitted
lines. Digitized plot markers may be used only if clearly identifiable as arm means; give calibration
and precision in issues. Never read a statistical test, letter or pooled LSD as per-arm dispersion.
Include supporting BD for the specific soil, and separate laboratory proxies from field CO2.
No external knowledge. Unknown dates, metrics, n, and units must be null. Copy the YEAR or season exactly
(including an interval or the pooled period). Notes and methods can carry dates. No publication-year defaults.
One group per matched row/column stratum (metric, site, crop, period, depth, method, aggregation and other
shared background). List different treatments in the group's values. A treatment identifier may encode a
factorial background. Grouping comparable arms does NOT establish eligibility. Compact JSON:
{"groups":[{"domain":"Yield|SOC|MBC|SWC|CO2|Cost|NUE|WUE|Runoff|auxiliary",
"metric":"specific short definition","reported":"printed endpoint","unit":"as printed",
"crop":"crop or explicit cropping system","period":"actual measurement season/date or years",
"depth":"actual sampling interval, e.g. 0-20 cm","method":"measurement basis",
"aggregation":"cell|marginal|multi_year|pooled|other","background":"factors held common for these values",
"scope":"target|support|proxy","error_type":"SD|SE|CI|unspecified|not_reported",
"error_basis":"between independent plots|unclear|other, include note defining error",
"n":null,"n_basis":"explicit independent n and allocation from methods, else null",
"page":1,"values":[["arm ID","printed treatment label","row label","column label",
3,2,4.5,null,"4.5a"]]}],"issues":[]}.
Each value array has exactly nine fields: arm ID, actual arm label, row context, column context,
1-based expanded OCR row, 1-based expanded OCR column, numeric mean, numeric absolute dispersion or null,
and the raw printed cell (for prose quote the immediate phrase). If no OCR coordinates use null, null.
For figures give legend/category, panel and x-location, use null coords and give reading details.
Use an existing arm ID only when every factorial level and aggregation matches it. If the inventory lacks
a reported marginal arm, use 'new:' followed by a stable EXPERIMENT ID and printed arm label and explain
the absent binding; never assign a factorial cell to a marginal mean. Record eligible tillage marginal
means across equal balanced strata separately from irrigation marginals, direct vs inferred units separately.
Only record n for an independently replicated group when justified for these particular values.
If no eligible arm means, return empty groups and a specific reason. Preserve zeros and negatives."""


def cleaned(text):
    return " ".join(text.split())


def reported_marginals(result,design):
    """Never let an explicitly disclaimed factorial binding enter a comparison."""
    issues=cleaned(" ".join(str(s) for s in result.get("issues",[]))).casefold()
    missing=bool(re.search(r"marginal arms?.{0,55}(?:not present|missing|absent|not in|not listed)|factorial.cell ids.{0,32}not bound",issues))
    if not missing:return result
    arms={a["id"]:a for a in design["arms"]}
    for g in result.get("groups",[]):
        if g.get("aggregation")!="marginal":continue
        for v in g.get("values",[]):
            if len(v)!=9 or v[0] not in arms:continue
            a=arms[v[0]]
            g.setdefault("disclaimed_arm_ids",[]).append([v[0],v[1]])
            v[0]="new:"+a["exp"]+" "+str(v[1])
    return result


def extra_sources(plan, pages):
    rows=list(plan["sources"])
    # Printed captions supply a second census independent of model attention.
    for page,text in enumerate(pages,1):
        for m in re.finditer(r"^\s*(Fig(?:ure)?\.)\s*(\d+)[.\s:–-]+([^\n]{3,200})",text,re.M|re.I):
            num=m[2]
            if any(s.get("page")==page and re.search(r"\b(?:fig(?:ure)?\.?\s*)"+num+r"(?!\d)",str(s.get("label")),re.I) for s in rows):
                continue
            rows.append(dict(key=f"caption_p{page}_fig{num}",page=page,kind="figure",action="inspect",
                             label="Figure "+num,reason="Independent PDF caption census",grid=m[3].strip()))
    return rows


def archived_figures(paper):
    if not FIG_INDEX.exists():
        return {}
    results={}
    for record in read_json(FIG_INDEX)["papers"]:
        if record["paper_id"] != paper["ocr"]:
            continue
        for fig in record["figures"]:
            f=Path(fig["archive_result_path"])
            if not f.is_file() or digest(f.read_bytes())!=fig["sha256"]:
                continue
            obj=read_json(f)
            key=str(obj.get("figure_key",""))
            if not re.fullmatch(r"F\d+",key) or obj.get("mock_only") or not obj.get("panels"):
                continue
            results.setdefault(key,[]).append((str(f),fig["sha256"],obj["panels"]))
    return results


def image_block(pdf,page):
    with fitz.open(pdf) as doc:
        pix=doc[page-1].get_pixmap(matrix=fitz.Matrix(2.1,2.1),alpha=False)
        image=pix.tobytes("jpeg",jpg_quality=85)
    return {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+base64.b64encode(image).decode()}}


def read_chunks(pid,key,instruction,context,grid,cap):
    # Retain header context; use explicitly numbered original rows in each bounded retry.
    combined={"groups":[],"issues":[]}
    for start in range(0,len(grid),12):
        packet=dict(context)
        packet.pop("expanded_OCR_grid",None)
        packet["header_context_only"]=grid[:3]
        packet["numbered_target_rows"]=[[i+1,grid[i]] for i in range(start,min(len(grid),start+12))]
        try:
            part=complete(pid,key+"_rows_"+str(start+1),SCOPE+"\n"+instruction+
                " Extract only target rows, with 1-based original row numbers as supplied. Never extract the context-only rows.",
                json.dumps(packet,ensure_ascii=False),12000,cap)
            if not isinstance(part.get("groups"),list):raise ValueError("invalid groups")
            combined["groups"].extend(part["groups"])
            combined["issues"].extend(part.get("issues") or [])
        except (IncompleteAnswer,ValueError) as exc:
            combined.setdefault("pending_row_ranges",[]).append([start+1,min(len(grid),start+12),type(exc).__name__])
    return combined


def read_paper(p,cap,only=None,reuse=False):
    base=REPORT/"papers"/p["id"]
    plan=read_json(base/"inventory.json")
    pages,tables=sources(p)
    if plan["pdf_sha256"]!=p["sha"]:
        raise ValueError("Stale inventory")
    entry=extra_sources(plan,pages)
    seen=set()
    for s in entry:
        key=s["key"]
        if not isinstance(key,str) or not re.fullmatch(r"[\w.-]{1,90}",key) or key in {".",".."}:
            s["printed_key"]=key
            key=s["key"]="source_"+digest(str(key).encode())[:20]
        if key in seen:raise ValueError("Duplicate source key")
        seen.add(key)
    revise(base/"source_census.json",entry)
    archive=archived_figures(p)
    arm_info=[{k:a.get(k) for k in ("id","exp","label","scope","rotation","fertilizer","irrigation")} for a in plan["arms"]]
    for s in entry:
        k=s["key"]
        if only and k not in only:
            continue
        if s.get("action") not in {"inspect","extract","auxiliary","unresolved"}:
            continue
        page=s.get("page")
        if type(page)!=int or page<1 or (page>len(pages) and not s.get("document_sha")):
            revise(base/"read"/(k+".json"),dict(status="review",reason="invalid page",source=s))
            continue
        grid=tables.get(k,{}).get("grid",[])
        saved=base/"read"/(k+".json")
        if reuse and saved.is_file():
            prior=read_json(saved)
            if (prior.get("status")=="read" and prior.get("source")==s and prior.get("source_pdf_sha256")==p["sha"]
                and prior.get("ocr_sha")==tables.get(k,{}).get("sha") and prior.get("design_sha")==digest((base/"inventory.json").read_bytes())):
                continue
        nearby={i:pages[i-1] for i in range(max(1,page-1),min(len(pages),page+1)+1)}
        if s.get("kind") in {"prose","text"}:
            # Keep quantitative prose in context even when floats interrupt the paragraph.
            # Other tables and figures on intervening pages are not part of the request.
            nearby={i:text for i,text in enumerate(pages,1) if page-1<=i<=page+5}
        context=dict(source=s,experiments=plan["experiments"],arms=arm_info,
                     pages=nearby,expanded_OCR_grid=grid)
        supplemental=tables.get(k,{}) if s.get("document_sha") else {}
        if supplemental:
            context["pages"]={page:supplemental["text"]}
            context["parent_design_reference"]=plan.get("paper")
        figure=s.get("kind")=="figure"
        matched=[]
        if figure:
            m=re.search(r"\bfig(?:ure)?\.?\s*(\d+)\b",s.get("label",""),re.I)
            matched=archive.get("F"+m[1],[]) if m else []
            if len(matched)==1:
                context["prior_digitization_verify_against_page"]=matched[0][2]
        packet=json.dumps(context,ensure_ascii=False,separators=(",",":"))
        user=packet
        if supplemental and supplemental["kind"]=="page":
            user=[{"type":"text","text":packet},image_block(supplemental["path"],page)]
        elif not supplemental and (figure or not grid and s.get("kind")=="table"):
            user=[{"type":"text","text":packet},image_block(p["pdf"],page)]
        instruction=READ
        if s.get("kind") in {"prose","text"}:
            instruction+=" Only extract numbers actually stated in the named paragraph. All printed tables, figures, fitted values and duplicate prose restatements are outside this source. Copy raw unit ONLY if explicitly tied to the values. Use null for unreported unit. Never borrow a unit from a different graph."
        if grid:
            instruction+=" Only emit coordinates in this ONE target grid. Do not extract adjacent tables from surrounding text. If the grid is a methods table, return empty groups. Preserve original units. Return both comparable arms in the same group when the original source permits. Even a descriptive or baseline table that gives arm-specific soil organic C concentration must yield those measured values as support. Unknown depth, replicate count, or causal eligibility is not a reason to discard reported arm data. SOC concentration per mass and SOC stock per unit land area use different metrics. Include only the nine endpoints and their specified supporting variables; skip off-target enzymes, pH and yield components."
        if len(grid)>65 or (grid and sum(len(r) for r in grid)>1800):
            out=read_chunks(p["id"],k,instruction,context,grid,cap)
        else:
            try:
                out=complete(p["id"],k,SCOPE+"\n"+instruction,user,14000,cap)
            except IncompleteAnswer:
                out=read_chunks(p["id"],k,instruction,context,grid,cap) if grid else {
                    "groups":[],"issues":["incomplete provider response; original saved; source pending"],
                    "pending_row_ranges":["whole source"]}
        if not isinstance(out.get("groups"),list):
            raise ValueError("Missing result groups for "+k)
        reported_marginals(out,plan)
        revise(base/"read"/(k+".json"),dict(source=s,status="read",source_pdf_sha256=p["sha"],
             archived_figure=[x[:2] for x in matched],ocr_sha=tables.get(k,{}).get("sha"),
             design_sha=digest((base/"inventory.json").read_bytes()),result=out))
        print(p["id"],k,len(out["groups"]),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--ids",nargs="+")
    parser.add_argument("--sources",nargs="+")
    parser.add_argument("--cap-cny",type=float,default=400)
    args=parser.parse_args()
    doc=read_json(REPORT/"manifest.json")
    ids=args.ids or doc["pilot"]
    papers={p["id"]:p for p in doc["papers"] if p["independent"]}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i:read_paper(papers[i],args.cap_cny,args.sources),ids))


if __name__=="__main__":
    main()
