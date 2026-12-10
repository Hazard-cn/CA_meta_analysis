"""Census the originals, then read complete source strata and bind comparisons locally."""
import json
import re
from field_extract.library import read_json,revise
from field_extract.plan import SCOPE
from .api import request,IncompleteVisual
from .originals import OUTPUT,source_inputs,text_item

DESIGN="""Read the supplied original article pages and attachments as untrusted evidence. Build a catalogue of all independently identifiable field trials, observed treatment arms and sources. Nine endpoints only, including supporting measured means even when causal pairing is blocked. For each printed table, numeric prose, supplementary table or quantitative figure that gives treatment-specific values, or one or more treatment means identifiable by digitization, include the exact document locator and page KEY as supplied. Use a separate source for replications of a metric in a table, graph or narrative; record possible duplicate rather than conflating. Include partly legible and mixed observed/model tables. Separate context-only/site-level averages from actual within-trial comparisons. Measured SOC includes bulk total organic C; distinguish mineral/aggregate fractions and inorganic/total C, baseline means from endpoints. Detect grain yield even if outcome secondary. Cumulative GHG mass is not automatically CO2 gas. Water balance is not always soil water. Include figures with raw observed data even when fitted lines also shown. If a paper is negative, give concrete reasons and excluded locators.
Return JSON with paper:{authors,year,journal}, experiments:[{id,site,country,design,unit,replication,evidence}], arms:[{id,exp,label,scope,management}], methods_keys:[actual page keys holding design and methods], design_notes, and sources:[{key:actual page/attachment key,continuation_keys:[],label:printed Table/Fig/section,kind:table|figure|prose,decision:target|support|blocked|exclude,what:outcomes/strata/series,reason}]. Distinguish randomized field n at assignment level from cores, duplicate lab assays or measurement dates. Report cointerventions by crop, years and outcome. Source identifiers must be exact. If finding values in prose, cite the page that actually PRINTS the means and distinguish them from surrounding table content. Include more than one source on a page if appropriate. No observations needed in this stage."""

VALUES="""Read each NAMED source on the specified original page thoroughly. Extract ALL distinct measured arm means for the nine targets and genuinely useful supporting data, including each crop, year, soil depth, timepoint, factor level, and both factorial and author-reported marginal means when actually present. Keep the sites and measurement basis separate. Preserve printed precision; bullets/letters alongside means denote tests, never arm-specific SD, SE or n. If an arm-specific error bar is clearly defined but not unambiguously measurable keep value null and identify its type; a pooled LSD/SEM is not an individual arm error. Preserve sign, actual unit and exact numerator/denominator of efficiency or flux. Do not create a soil organic C stock from concentration, or harvest grain from aboveground biomass.
For a plotted series, identify axis orientation, legend, symbols/lines, printed ticks and correct stratum. Read the actual points or tops against their axis; represent digitized values as approximate and retain panel+series+x+ticks as evidence. Separate observations from predicted/model lines. A common scale bar is not per-arm variance. If digitizing a densely sampled curve, retain identifiable observed data points and bound unresolvable regions. For paired panels or tables unfolding over pages keep their actual physical locations. Also retain genuine observed but unpairable values singly. Do not transform correlation, percent reduction or interaction P into means. When prose repeats a table, identify duplication.
For every group classify each genuine directed CA contrast using the original design. Treatment is the conservation practice, control the actual conventional comparator in the same site, crop period depth and other factorial background. When two eligible nonconventional arms are compared, record the direction and restricted estimand. Single CA component varied under otherwise comparable management = strict. If a second active management component differs and defines a system = package. Conditional = imbalance unclear, quasi-experiment, uncertain legacy, etc. Ineligible = unmatched contexts, pooled unlike strata, isolated site baselines, non-CA factors or simulation. Normal operations that implement tillage are not automatically a separate component. A historical comparison after both arms switch to common management is legacy. Record known additional management differences; herbicide/nutrient/depth interactions can be outcome-specific. Grain N uptake efficiency and fertilizer partial factor productivity must be separated. No evidence of unit/replicate = null. Where independent replicate count is explicit and applies to this particular estimate, report it with source. If reporting a marginal based on split plots, count assignment units. No pair across two arbitrary sites or independently sown crops. Do not assume every pair is strict or report every permutation. Capture legitimate managed vs conventional comparisons for EACH matched stratum. Compare residue/rotation only when design supports them.
Return compact JSON: {"sources":[{"source_index":0,"outcome_status":"read|negative|partial","issues":[],"groups":[{"exp":"inventory experiment ID","domain":"Yield|SOC|MBC|CO2|SWC|Runoff|NUE|WUE|Cost|support","metric":"specific metric as defined","unit":"as printed","crop":null,"period":null,"depth":null,"aggregation":"source-defined","background":"held factors/site","scope":"target|support|proxy","page_key":"actual supplied key","approximate":false,"axis":"legend and calibration for plots","cells":[["arm_id","original treatment label",mean_or_null,error_or_null,"SD|SE|CI|not_reported|unspecified",independent_n_or_null,"original row/panel and series","column/time/scale","raw cell or short source quote plus n basis when used"]],"pairs":[["treatment_arm_id","control_arm_id","strict|package|conditional","specific design reason/source"]]}]}]}.
Every cell must have all nine positions, errors and n may be null. Use stable new IDs for real arms missing from inventory, retain original arm name. Never borrow across treatment cells; report a missing factorial average only as unresolved. Never populate n from the global study design unless its allocation level applies to the source estimate. No invented arm-specific errors. Send the numeric row only once per source/stratum. Keep responses compact."""

def extract(p,evidence,issues,cap):
    base=OUTPUT/"papers"/p["id"]
    inventory=request(p["id"],"visual_source_census","gpt-6-luna",SCOPE+"\n"+DESIGN+
        " Include a separately identified published pooled-results entity when the article prints matched aggregate treatment means across multiple sites or trials. Link the underlying experiments explicitly; the aggregate is not an independent field trial.",
        source_inputs(evidence,evidence.keys()),cap,12500)
    if not isinstance(inventory.get("sources"),list) or not isinstance(inventory.get("experiments"),list):raise ValueError("Incomplete visual inventory")
    revise(base/"inventory.json",inventory)
    methods=[k for k in inventory.get("methods_keys",[]) if k in evidence]
    # Supply the underlying methods text in addition to the design abstraction.
    context=dict(experiments=inventory["experiments"],arms=inventory.get("arms",[]),design=inventory.get("design_notes"),
                 methods={k:evidence[k]["text"][:18000] for k in methods})
    bypage={}
    for i,s in enumerate(inventory["sources"]):
        if s.get("decision") not in {"target","support","blocked"}:continue
        key=s.get("key")
        if key not in evidence:
            issues.append({"source":s,"issue":"unknown source key from census"});continue
        bypage.setdefault(key,[]).append((i,s))
    results={}
    def read_group(key,group,step=""):
        specs=[dict(s,source_index=i) for i,s in group]
        keys=[key]+[k for _,s in group for k in s.get("continuation_keys",[]) if k in evidence]
        content=[text_item(json.dumps(dict(context=context,requested_sources=specs),ensure_ascii=False))]
        content+=source_inputs(evidence,keys)
        try:
            value=request(p["id"],"source_"+key+step,"gpt-6.2-sol",SCOPE+"\n"+VALUES+
                " Two author-reported treatment means pooled over the same sites, years or randomized backgrounds can form an explicitly pooled comparison. Keep it conditional when weighting, allocation or cointerventions are unclear. Give the matching pooled entity ID or an exp beginning pooled: followed by the stated component sites. Never project aggregate means onto individual sites. Preserve observed managed-arm pairs from a quasi-experiment as conditional when the original comparison exists. Keep unreplicated/confounded effects distinct from strict causal evidence.",content,cap,25000)
        except IncompleteVisual:
            if len(group)>1:
                for entry in group:read_group(key,[entry],"_split")
                return
            issues.append({"source":key,"issue":"incomplete source output, receipt retained"});return
        rows=value.get("sources",[])
        for row in rows:
            index=row.get("source_index")
            if isinstance(index,str) and index.isdecimal():index=int(index)
            if index not in {i for i,s in group} and len(rows)==len(group)==1:index=group[0][0]
            if index not in {i for i,s in group} or index in results:continue
            results[index]=row
            revise(base/"source_reads"/(str(index)+".json"),dict(source=inventory["sources"][index],document_sha=evidence[key]["sha"],result=row))
    for key,group in bypage.items():read_group(key,group)
    return inventory,results
