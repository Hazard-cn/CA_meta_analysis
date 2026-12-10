"""Recover quantitative figure points using explicitly calibrated image coordinates."""
import argparse
import base64
import json
import re
from pathlib import Path

import fitz
from .library import OCR,REPORT,digest,read_json,revise
from .plan import SCOPE,sources
from .provider import complete

PROMPT="""You are digitizing empirical data from a published graphic, not transcribing a table.
The first image is the full page for captions and legend. The second image is the area to measure.
Locate point centers on the SECOND image. Coordinates are relative to that image, 0 to 1000 left to right,
0 to 1000 top to bottom. Per panel identify which axis measures the endpoint; if horizontal, supply x
positions, if vertical supply y positions. For two widely spaced printed tick centers give [coordinate,
printed numeric value] pairs. Allow only linear axes here. Supply the actual visible centers for each
identifiable series and stratum, even if the number is not typeset. For bars read the top, for lines read
the original symbol, not interpolated or regression lines. Read available SD/SE bar endpoint coordinates
only where visually attributable; never invent error when bars overlap. Preserve reported crop, depth,
period, marker/legend label and panel treatment. Do not infer an unknown season or missing data.
Do not use slope fits, environmental observations or secondary diagrams as arm outcomes. If crop does not
depict requested figure or has no valid arm means, return panels=[] and explain. In simple rows use the
exact arm ID from design when the margin/stratum matches; otherwise 'unbound'. Return compact JSON:
{"panels":[{"label":"panel and shared management factors","domain":"SOC|Yield|MBC|SWC|CO2|WUE|NUE|Runoff|Cost",
"metric":"specific endpoint (stock/concentration etc.)","crop":"", "unit":"","axis":"x|y",
"calibration":[[100,0],[900,100]],"error_type":"SD|SE|not_reported|unspecified",
"scope":"target|support|proxy","series":[{"arm":"design id","legend":"printed label and symbol",
"points":[["depth interval or depth midpoint exactly as source permits","period or date",
320,345]]}]}],"issues":[]}. Each point has [depth, period, measurement-axis center coordinate, error endpoint
coordinate or null]. Each curve may have different point counts. Use the methods' depth intervals only
when they match the plotted sampling depths. If no tick calibration or arm binding, flag for review."""


def block(data):
    return {"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+base64.b64encode(data).decode()}}


def pixels(doc,page,clip=None):
    return doc[page-1].get_pixmap(matrix=fitz.Matrix(2.5,2.5),clip=clip,alpha=False).tobytes("jpeg",jpg_quality=89)


def convert(panel):
    ticks=panel["calibration"]
    (a,x),(b,y)=ticks
    if not (0<=a<=1000 and 0<=b<=1000 and abs(a-b)>=80 and x!=y and panel["axis"] in {"x","y"}):
        raise ValueError("Invalid calibration")
    result=[]
    for series in panel["series"]:
        for depth,period,center,endpoint in series["points"]:
            if not 0<=center<=1000 or (endpoint is not None and not 0<=endpoint<=1000):continue
            mean=x+(center-a)*(y-x)/(b-a)
            err=abs((endpoint-center)*(y-x)/(b-a)) if endpoint is not None else None
            result.append(dict(arm=series["arm"],legend=series["legend"],crop=panel.get("crop"),
               depth=depth,period=period,mean=mean,error=err,center=center,error_end=endpoint))
    return result


def run(p,key,cap,provider="deepseek",max_usd=1):
    base=REPORT/"papers"/p["id"]; inv=read_json(base/"inventory.json")
    src=next(s for s in read_json(base/"source_census.json") if s["key"]==key)
    page=src["page"]; pages,_=sources(p);ft=OCR/"papers"/p["ocr"]/"figures_tables"
    targets=next((f for f in (ft/"targets.json",ft/"original_output/targets.json") if f.exists()),None)
    rects=[]
    if targets:
        obj=read_json(targets)
        if obj.get("source_sha256")==p["sha"]:
            rects=[r["source_bbox_points"] for r in obj.get("figures",[]) if r["pdf_page"]==page and r.get("source_bbox_points")]
    request_context={"source":src,"page":pages[page-1],"methods":pages[1:3],
                     "arms":[[a["id"],a["label"]] for a in inv["arms"]]}
    with fitz.open(p["pdf"]) as doc:
        full=pixels(doc,page)
        output=[]
        for i,box in enumerate(rects or [None]):
            crop=pixels(doc,page,fitz.Rect(box)) if box else full
            payload=[{"type":"text","text":json.dumps(dict(request_context,crop_number=i+1,original_bbox_pt=box),ensure_ascii=False)},
                     block(full),block(crop)]
            stage="digitize_"+key+"_"+str(i)
            instructions=PROMPT.replace('[[100,0],[900,100]]','[ [coordinate_at_tick_A, printed_tick_A], [coordinate_at_tick_B, printed_tick_B] ]')
            if provider=="gpt":
                from .gpt_vision import complete_image
                from .image_only import GRAPH
                reply=complete_image(p["id"],"graph_coordinates",GRAPH,payload[1:],max_usd)
            else:
                reply=complete(p["id"],stage,SCOPE+"\n"+instructions,payload,10500,cap)
            panels=[]
            for panel in reply.get("panels",[]):
                try:points=convert(panel)
                except (ValueError,TypeError,KeyError,ZeroDivisionError):points=[]
                panels.append(dict(read=panel,computed_points=points))
            output.append(dict(crop_number=i+1,bbox_pt=box,crop_sha256=digest(crop),panels=panels,issues=reply.get("issues")))
            crop_path=base/"source_images"/(digest(crop)+".jpg")
            if not crop_path.exists():
                from .library import atomic
                atomic(crop_path,crop)
            # Persist successful crops before advancing to the next one.
            revise(base/("digitized_gpt" if provider=="gpt" else "digitized")/(key+".json"),dict(source=src,pdf_sha256=p["sha"],
                expected_crops=len(rects) or 1,reads=output,approximate=True))
    return output


if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--paper",required=True);ap.add_argument("--source",required=True)
    ap.add_argument("--cap-cny",type=float,default=400)
    ap.add_argument("--provider",choices=["deepseek","gpt"],default="deepseek")
    ap.add_argument("--max-usd",type=float,default=1);a=ap.parse_args()
    p=next(p for p in read_json(REPORT/"manifest.json")["papers"] if p["id"]==a.paper)
    out=run(p,a.source,a.cap_cny,a.provider,a.max_usd)
    print("Digitized points",sum(len(t["computed_points"]) for c in out for t in c["panels"]))
