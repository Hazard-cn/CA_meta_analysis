"""A compact offline index for checking scores against the original physical pages."""
import argparse
import re
from pathlib import Path
import fitz
from field_extract.library import read_json,read_csv,save,digest
from .blind_round import BASE,BOOK

def anchor_lines(page,cell):
    if not cell or cell.get("mean") is None:return []
    value=float(cell["mean"])
    text=page.get_text(sort=True).replace("−","-").replace("\u00ad","")
    hits=[]
    for line in text.splitlines():
        vals=re.findall(r"(?<![\d.])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|(?<!\d)[+-]?\.\d+",line)
        if any(abs(float(v.replace(",",""))-value)<1e-7 for v in vals):hits.append(line.strip())
    words=set(re.findall(r"[a-z0-9]+",str(cell.get("arm")).lower()))
    return sorted(hits,key=lambda line:-len(words & set(re.findall(r"[a-z0-9]+",line.lower()))))[:4]

def evidence(n,pid):
    f=BASE/f"round{n}"
    src=read_json(f/"reference"/(pid+".json"))["reference"]
    score=read_json(f/"scores"/(pid+".json"))
    p=next(p for p in read_json(BOOK)["papers"] if p["id"]==pid)
    data=f/"predictions"/pid
    pool={o["arm_observation_id"]:o for o in read_csv(data/"arm_observations.csv")}
    items=[]
    with fitz.open(p["pdf"]) as pdf:
        for ans in score["judgement"].get("checks",[]):
            i=ans.get("i")
            if type(i)!=int or not 0<=i<len(src["checks"]):continue
            c=src["checks"][i];loc=c.get("page")
            pg=pdf[loc-1] if c.get("doc")=="main" and type(loc)==int and 1<=loc<=len(pdf) else None
            record=dict(check=i,locator=[c.get("doc"),loc,c.get("label")],kind=c.get("kind"),endpoint=c.get("endpoint"),
                        contrast=c.get("contrast"),reference_basis=c.get("contrast_reason"),judge=ans)
            for side in ("t","c"):
                row=pool.get(ans.get(side+"_id"),{})
                record[side]=dict(original=c.get(side),original_lines=anchor_lines(pg,c.get(side)) if pg else [],
                                  machine={k:row.get(k) for k in ("reported_arm","mean_value","uncertainty_type","uncertainty_value","n","unit_reported","row_context","column_context","season_label","depth_basis","value_raw")})
            items.append(record)
    out=f/"source_review"/(pid+".json")
    save(out,dict(paper_id=pid,pdf=p["pdf"],source_pdf_sha=p["sha"],resolution=score["outcome"],
                   evidence=items,reverse=score["judgement"].get("reverse"),coverage=score["judgement"].get("coverage"),
                   score_sha=digest((f/"scores"/(pid+".json")).read_bytes())))
    return out

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True);ap.add_argument("--ids",nargs="+");a=ap.parse_args()
    files=(BASE/f"round{a.round}"/"scores").glob("*.json")
    for p in files:
        if not a.ids or p.stem in a.ids:evidence(a.round,p.stem)
