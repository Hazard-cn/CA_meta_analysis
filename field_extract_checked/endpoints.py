"""Check each reported endpoint and unit before releasing linked means for synthesis."""
from collections import defaultdict
import re
from pathlib import Path
import fitz

from field_extract.library import revise
from field_extract.plan import SCOPE
from field_extract.provider import complete
from field_extract_scoped.read import encoded,norm


CODES={"FP01","SC01","SC02","SB01","GH03","WT01","WT02","EC04","NT06","WT06","WT07"}
TASK="""For each measurement definition below, use the primary source, original printed labels,
units, headings and methods to specify the numerator, denominator and measurement basis. Return
JSON {"measurements":[{"key":"exact key","role":"target|support|unresolved","code":"...",
"unit_status":"confirmed|unresolved","evidence":"cite the actual source location and definition",
"unit_recovery":{"unit":"unscaled original unit","page":"exact physical page key","quote":"exact original text",
"basis":"same_column_numeric_anchor|explicit_unit_definition","anchor_mean":number_or_null}}],
"reported_counts":[{"stratum":"supplied stratum key","n":integer,"what":"plots|farms|sites|cores|other",
"evidence":"short exact original quote or printed row/column which fixes this count for this stratum"}]}.
Report a count only when the original gives it for that particular stratum and it applies to
BOTH published arm means there. District totals, site replicates and subsamples are different.
An unspecified randomization may leave a reported replication count available even though the
independent n used for weighting is unresolved. Do not translate any count into a model weight.
When a table omits its unit, check the original narrative and methods from that same study. A
yield restated for the same crop, treatment and period with the actual figure and unit can
establish the unit of that published outcome column. Alternatively a specific definition of the
reporting unit for this endpoint can suffice. Never borrow fertilizer rates, a different crop,
the unit of a cited paper or an assumed conventional unit. In other cases unit_recovery is null.
Quote the actual sentence as printed and explain why it applies to this column in evidence.
The only eligible codes are FP01 measured eligible grain yield, SC01 whole-soil SOC concentration,
SC02 whole-soil SOC stock, SB01 microbial biomass C, GH03 measured field soil CO2 flux/amount,
WT01 field soil water content, WT02 field soil water storage, EC04 total monetary cost,
NT06 nitrogen use efficiency, WT06 water use efficiency, WT07 measured runoff depth or coefficient.
Bulk and equivalent soil mass stocks have different bases. Archive carbon fractions, component
contributions and shares separately: expressing carbon within a soil fraction per gram of WHOLE
soil still describes the fraction. SOM, lab respiration, model-derived carbon footprints, fuel
emissions, input energy, grain-equivalent yields and response percentages cannot substitute for
the named targets. A study may contain valid results alongside such measurements. A mistaken
source label in the draft must not override the original text. A confirmed unit must describe
the supplied unscaled values of THIS endpoint. Address ambiguities explicitly. Keep the entry
unresolved if the evidence does not establish its measurement basis. Do not derive missing data."""


def apply(tables,groups,decisions,paper):
    by_obs={}
    for key,members in groups.items():
        ruling=decisions.get(key) or {}
        role=ruling.get("role","unresolved")
        eligible=role=="target" and ruling.get("code") in CODES and bool(ruling.get("evidence"))
        for row in members:
            row["prior_source_scope"]=row.get("source_scope")
            row["endpoint_review_role"]=role
            row["endpoint_basis"]=ruling.get("evidence")
            if eligible:row["outcome_id"]=ruling["code"]
            else:row["source_scope"]="support" if role=="support" else "unresolved"
            by_obs[row["arm_observation_id"]]=row.get("unit_reported") if eligible and ruling.get("unit_status")=="confirmed" else None
    release=[]
    for name in ("pair_candidates","meta_review_queue","meta_inputs"):
        for pair in tables.get(name,[]):
            ids=[pair[side+"_arm_observation_id"] for side in ("treatment","control")]
            units={by_obs.get(k) for k in ids}
            if len(units)==1 and all(units):
                unit=next(iter(units))
                if not pair.get("unit_reported"):
                    pair["unit_reported"]=unit
                    pair["unit_resolved_from_original_prose"]=True
                    if isinstance(pair.get("flags"),list):
                        pair["flags"]=[v for v in pair["flags"] if v!="unit_unconfirmed"]
                if name=="meta_inputs":release.append(pair)
    tables["meta_inputs"]=release
    for key in groups:
        if key not in decisions:tables["review"].append(dict(paper_id=paper,issue="endpoint basis unresolved",details=key))


def recover_unit(item,rows,originals,evidence=None):
    claim=item.get("unit_recovery") or {}
    if not isinstance(claim,dict) or item.get("unit_status")!="confirmed" or any(r.get("unit_reported") for r in rows):return
    page=claim.get("page");quote=claim.get("quote");unit=claim.get("unit")
    if not isinstance(unit,str) or not unit.strip() or not isinstance(quote,str) or page not in originals:return
    target=norm(quote)
    if len(target)<14 or norm(unit) not in target:return
    block_locator=None
    if target not in norm(originals[page]):
        loc=(evidence or {}).get(page,{})
        if not loc.get("page") or Path(loc.get("path","")).suffix.lower()!=".pdf":return
        with fitz.open(loc["path"]) as pdf:
            matches=[b for b in pdf[loc["page"]-1].get_text("blocks") if b[6]==0 and target in norm(b[4])]
        if len(matches)!=1:return
        block_locator=list(matches[0][:4])
    if claim.get("basis")=="same_column_numeric_anchor":
        anchor=claim.get("anchor_mean")
        if type(anchor) not in (int,float) or not any(float(r["mean_value"])==anchor for r in rows):return
        numbers=re.findall(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)",quote.replace(",",""))
        if not any(float(v)==anchor for v in numbers):return
    elif claim.get("basis")!="explicit_unit_definition":return
    for r in rows:
        r.update(unit_at_original_position=r.get("unit_reported"),unit_reported=unit,
                 unit_evidence_page=page,unit_evidence_quote=quote,unit_evidence_basis=claim["basis"],
                 unit_evidence_block=block_locator)
        if isinstance(r.get("source_flags"),list):
            r["source_flags"]=[flag for flag in r["source_flags"] if flag!="unit_unconfirmed"]


def verify(paper,evidence,inventory,tables,folder):
    grouped=defaultdict(list)
    for row in tables["arm_observations"]:
        if row.get("source_scope")!="target":continue
        key=(row["source_row_or_text"],row["outcome_metric"],row.get("unit_reported"),row.get("crop_name"))
        grouped[key].append(row)
    if not grouped:return
    groups={f"m{i+1}":rows for i,rows in enumerate(grouped.values())}
    decisions={}
    for offset in range(0,len(groups),30):
        keys=list(groups)[offset:offset+30]
        measures=[];strata={};pages=set(inventory.get("methods_keys") or [])
        for key in keys:
            rows=groups[key];r=rows[0]
            source=inventory["sources"][int(r["source_row_or_text"].removeprefix("v2_"))]
            pages.update([source["key"],*source.get("continuation_keys",[])])
            columns=list(dict.fromkeys(v.get("column_context") for v in rows))
            contexts=defaultdict(list)
            for item in rows:
                context=tuple(item.get(name) for name in ("background","season_label","depth_basis","aggregation"))
                contexts[context].append(item)
            context_list=[]
            for context,matching in contexts.items():
                token=f"{key}s{len(context_list)+1}"
                strata[token]=matching
                context_list.append(dict(stratum=token,context=context))
            measures.append(dict(key=key,metric=r["outcome_metric"],crop=r.get("crop_name"),unit=r.get("unit_reported"),
                source=source.get("label"),physical_source=source["key"],columns=columns[:12],
                reported_strata=context_list,
                examples=[v.get("value_raw","")[:350] for v in (rows[:1]+rows[-1:] if len(rows)>1 else rows)]))
            if not r.get("unit_reported"):
                measures[-1]["printed_positions"]=[(v.get("reported_arm"),v.get("season_label"),v["mean_value"]) for v in rows]
                pages.update(k for k,v in evidence.items() if v["doc"]=="main")
        originals={k:evidence[k]["text"] for k in sorted(pages) if k in evidence}
        result=complete(paper["id"],"checked_endpoint_basis",SCOPE+"\n"+TASK,
                        encoded(dict(measurements=measures,original_pages=originals)),10000)
        revise(folder/"endpoint_decisions"/f"{offset}.json",result)
        reported=defaultdict(list)
        for count in result.get("reported_counts") or []:
            if isinstance(count,dict) and isinstance(count.get("stratum"),str):
                reported[count["stratum"]].append(count)
        for token,records in reported.items():
            if token not in strata or len(records)!=1:continue
            n=records[0]
            if type(n.get("n"))!=int or n["n"]<1 or not n.get("evidence") or not n.get("what"):continue
            for item in strata[token]:
                item.update(reported_count=n["n"],reported_count_unit=n["what"],reported_count_evidence=n["evidence"])
        seen=set()
        for item in result.get("measurements",[]):
            key=item.get("key")
            if key not in keys or key in seen:
                if key in keys:decisions.pop(key,None)
                continue
            seen.add(key)
            if item.get("role") in {"target","support","unresolved"} and item.get("evidence"):decisions[key]=item
        for key in keys:
            if key in decisions:recover_unit(decisions[key],groups[key],originals,evidence)
    apply(tables,groups,decisions,paper["id"])
