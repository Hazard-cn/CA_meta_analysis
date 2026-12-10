"""Estimate original reportable cells independently from any extractor output."""
import argparse
import json
import os
import statistics
from collections import Counter
from concurrent.futures import ThreadPoolExecutor,as_completed
from field_extract.export import write_table
from field_extract.library import digest,read_csv,read_json,save
from field_extract.plan import SCOPE,policy
from .blind_round import BASE,BOOK
from .reference import packet,review_request

TASK="""Count the printed original study, blinded to every pipeline output. Scope is nine target outcomes.
Build a per-source grid of unique reportable arm means, and count primary directed matched managed
comparisons. Use actual labels, lines, treatment rows and columns, depth/period/crop/site, not a
cartesian product of design factors. Identify whether each is a reported marginal, factorial cell,
observed line marker, summary, repeat in prose, or genuinely isolated contextual measurement.
Count eligible grain-yield cells separately from plant and head densities. Unit-area seed weights
and crop yields can be duplicate presentations of the same treatment-season result.
Six years x two layers x two matched background levels can give 24 comparisons only if all are
present. These examples are not expected counts for the current paper. Do not impute a blanket
quota. Separate observed data from modeled curves, crop equivalents, SD/SE/LSD, n or raw replicates.
Count a repeated value in different reprints of the SAME measured position once. Never deduplicate
two different positions by equal numbers. Report site-only measured target means separately.
For each target management arm count its actual corresponding conventional comparator or factorial
residue/rotation comparator while other factors are held. Do not count all permutations. Record
secondary contrasts among active arms separately. For multiple valid choices state the exact
contrast named for the count. Solely pending/ineligible arms are not confirmed pairs.
Read all registered main and SI originals. Provide per-source lower and upper bounds for each count
under the stated scope and row/column axes. Equal bounds mean an exact count; use null upper for
genuinely unresolved sets. Cite actual physical page, caption, exact axis and examples. For a true
negative identify what the paper measured and why no target values exist. Keep distinct source
locations and mark duplicate-only sources with zero incremental count and 'duplicate_of'.
Return JSON {"sources":[{"doc":"main or attachment","page":1,"label":"Table 1","metric":"",
"axes":"actual arm labels and strata present","examples":"one or two source positions with labels and values",
"arm_means":[min,max],"context_means":[min,max],"primary_pairs":[min,max],"secondary_pairs":[min,max],
"comparison":"which two arms or matched design","duplicate_of":null,"limitations":""}],
"whole_paper_complete":true,"negative_basis":null,"limits":[]}. All bounds integers >=0, or null
upper when insufficient. Never infer that zero target-bearing sources means incomplete screening.
Do not use numerical differences to infer absolute arm means."""
KEYS=("arm_means","context_means","primary_pairs","secondary_pairs")


def count_one(folder,p,cap):
    out=folder/"quantity_reference"/(p["id"]+".json")
    if out.is_file():return
    blocks,missing=packet(p,folder/"reference_evidence"/p["id"])
    prompt=SCOPE+"\n"+TASK+"\n"+policy()
    result=review_request(p["id"],"blind_source_reference_quantity",prompt,blocks,cap)
    if not isinstance(result.get("sources"),list) or type(result.get("whole_paper_complete")) is not bool:
        raise ValueError("Incomplete original grid census")
    totals={}
    for key in KEYS:
        bounds=[row[key] for row in result["sources"]]
        for pair in bounds:
            if not isinstance(pair,list) or len(pair)!=2 or type(pair[0]) is not int or pair[0]<0 or not (pair[1] is None or (type(pair[1]) is int and pair[1]>=pair[0])):
                raise ValueError("Invalid original-source bounds")
        low=sum(x[0] for x in bounds)
        high=sum(x[1] for x in bounds) if result["whole_paper_complete"] and not missing and all(x[1] is not None for x in bounds) else None
        totals[key]=[low,high]
    save(out,dict(paper=p["id"],source_sha=p["sha"],prompt_sha=digest(prompt.encode()),reference=result,
         missing=missing,totals=totals,method="original-only estimated cell counts; not human source certification"))


def comparison(folder,ids):
    rows=[]
    for pid in ids:
        d=folder/"predictions"/pid;cen=folder/"quantity_reference"/(pid+".json")
        row=dict(主文=pid)
        if cen.is_file():
            r=read_json(cen);row.update(原文数量依据=str(cen),原文数量范围已清点=r["reference"]["whole_paper_complete"] and not r["missing"])
            for en,zh in zip(KEYS,("目标臂均值","背景均值","主要配对","其他配对")):
                row[zh+"原文下限"],row[zh+"原文上限"]=r["totals"][en]
        addendum=folder/"supplement_addenda"/(pid+".json")
        if addendum.is_file():
            row["补充材料另核记录"]=str(addendum)
            row["附件原格另表"]="、".join(path.name for path in sorted(addendum.parent.glob(pid+"_*.csv")))
        if (d/"counts.json").is_file():
            obs=read_csv(d/"arm_observations.csv");queue=read_csv(d/"meta_review_queue.csv")
            observed=sum(x.get("source_scope")=="target" for x in obs)
            row.update(全部输出臂观测=len(obs),标为目标的输出臂观测=observed,
                       全部输出配对候选=len(read_csv(d/"pair_candidates.csv")),待核优先队列=len(queue))
            if cen.is_file():
                lower,upper=r["totals"]["arm_means"]
                if observed<lower:flag="低于原文估计下限，查漏提及分类"
                elif upper is not None and observed>upper:flag="高于原文估计上限，查重复及分类"
                elif upper is None:flag="原文上限待核"
                else:flag="落入估计范围，仍需对齐原文位置"
                row["数量检查"]=flag
        review=folder/"adjudication"/(pid+".json")
        score=folder/"scores"/(pid+".json")
        if score.is_file():
            verdict=read_json(score)["outcome"]
            row.update(已抽查来源数=verdict["expected_checks"],抽查机器匹配的臂数值个数=verdict["matched_values"],
                       抽查确认方向与类别的配对数=verdict["confirmed_pairs"],抽查初判=verdict["status"])
        if review.is_file():row["回原文裁定"]=read_json(review)["status"]
        rows.append(row)
    write_table(folder/"原文数量与脚本输出.csv",rows)
    counted=[x for x in rows if "原文数量依据" in x]
    equal=[x for x in counted if x["目标臂均值原文上限"]==x["目标臂均值原文下限"]]
    finite=[x for x in counted if x["目标臂均值原文上限"] is not None]
    save(folder/"数量复核进度.json",dict(冻结论文=len(rows),已独立清点=len(counted),
        模型给出相同上下限=len(equal),原文上限开放=len(counted)-len(finite),
        已清点论文目标臂下限中位数=statistics.median(x["目标臂均值原文下限"] for x in counted) if counted else None,
        下上限相同的子集目标臂中位数=statistics.median(x["目标臂均值原文下限"] for x in equal) if equal else None,
        清点与脚本输出已同时存在=sum("数量检查" in x for x in rows),
        数量检查分类=dict(Counter(x["数量检查"] for x in rows if "数量检查" in x)),
        科学含义="原文模型清点的估计范围。数量相同仍要按原文核对同一处理、结局、层次和配对。"))


if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True);ap.add_argument("--report-only",action="store_true")
    ap.add_argument("--ids",nargs="+");a=ap.parse_args()
    folder=BASE/f"round{a.round}";ids=read_json(folder/"lock.json")["ids"]
    docs={p["id"]:p for p in read_json(BOOK)["papers"]}
    if a.ids and not set(a.ids)<=set(ids):ap.error("Only papers in the frozen cohort may be checked")
    if not a.report_only:
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs={pool.submit(count_one,folder,docs[p],float(os.environ["CA_BLIND_OPENAI_LIMIT"])):p for p in (a.ids or ids)}
            for job in as_completed(jobs):
                pid=jobs[job]
                try:job.result();print("SOURCE COUNT",pid,flush=True)
                except Exception as exc:
                    save(folder/"quantity_errors"/(pid+".json"),dict(kind=type(exc).__name__,message=str(exc)[:240]))
    comparison(folder,ids)
