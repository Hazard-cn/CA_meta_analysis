"""Resolve contrasts for real reported marginal arms missing from the design census."""
import json
from .library import REPORT,digest,read_json,revise
from .provider import complete


def recover(p,cap):
    from .plan import SCOPE,sources
    base=REPORT/"papers"/p["id"]
    inv=read_json(base/"inventory.json")
    pages,_=sources(p)
    for s in read_json(base/"source_census.json"):
        key=s["key"];path=base/"read"/(key+".json")
        if not path.is_file():continue
        data=read_json(path)
        groups=data.get("result",{}).get("groups",[])
        item=[]
        for gi,g in enumerate(groups):
            for vi,v in enumerate(g.get("values",[])):
                if isinstance(v,list) and len(v)==9:
                    item.append(dict(slot=f"{gi}.{vi}",arm=v[0],label=v[1],unit=g.get("unit"),crop=g.get("crop"),
                                     period=g.get("period"),depth=g.get("depth"),metric=g.get("metric"),
                                     value=v[6],aggregation=g.get("aggregation"),scope=g.get("scope")))
        if not any(str(r["arm"]).startswith("new:") for r in item):continue
        prompt="""For this source, recover ONLY genuinely comparable CA pairs involving at least one reported
arm missing from the earlier design (ID starts new:). Refer to slots, never invent or rewrite a number.
Use the study design and correct source. Pair only same estimand: crop, period, depth, site, units and
equally pooled backgrounds. Distinguish tillage from irrigation or cultivar. For a whole-plot or marginal
estimate use only another equivalently marginal arm. Raw means with unclear units or uncertainty remain
conditional. Do not claim independent sample size from cores. Return JSON {"pairs":[{"tr":"slot",
"ct":"slot","kind":"strict|package|conditional","reason":"specific evidence and open questions",
"page":1,"quote":"short wording on actual physical page"}],"issues":[]}."""
        packet=json.dumps(dict(source=s,paper_design=inv["experiments"],arms=inv["arms"],values=item,
                               pages={str(i):t for i,t in enumerate(pages,1)}),ensure_ascii=False)
        result=complete(p["id"],key+"_marginal_review",SCOPE+"\n"+prompt,packet,4500,cap)
        revise(base/"link_reviews"/(key+".json"),dict(read_sha256=digest(path.read_bytes()),result=result))
