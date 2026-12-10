"""Adjudicate missing design links and preserve the scale actually printed in the source."""
from collections import Counter, defaultdict

from field_extract.library import revise
from field_extract.plan import SCOPE, policy
from field_extract_scoped.read import encoded
from field_extract_scoped.reconcile import PROMPT, apply_edits
from field_extract_visual.originals import source_inputs, text_item
from .read_sources import checked_image


EXTRA = """For each proposed but absent directed link in 'missing_design_links', decide whether the
original reports the same outcome for both arms at the same analysis level. When multiple matched
farms or plots contribute to each published arm mean, preserve ONE comparison of those aggregate
means if the original establishes that the contributing population, period and setting match.
Record the inferential limitations separately. Never invent farm-specific estimates, randomization,
arm variance, or n. Different populations, unmatched sites or unrelated marginal levels remain
ineligible. Use the actual table notes, plot assignment and treatment descriptions to resolve
conflicts with the design inventory. Supply an ordinary pair_edit for supported or conditional
links. Supply 'missing_link_decisions' for every proposed key with fields 'key', 'decision'
(link|hold|ineligible) and 'evidence'. Only link entries whose pair_edit gives the same directed
cell IDs. A genuine unresolved question can be held with the reason, without discarding its means.

The output is an extraction of original measurements. Keep the ORIGINAL plotted axis reading,
unit label and author's printed scale together. For every correction to a mean, include 'basis'
(same_cell_reread|explicit_erratum|proposed_conversion|cross_source_inference) and cite the
printed position. 'same_cell_reread' means the initial transcriber misread the SAME original
cell or tick, not that its printed unit appears implausible. A scale-factor interpretation, even
when plausible from physical bounds or a different panel, belongs in 'proposed_conversion'.
Provide 'proposed_unit' and a reason. Where an author's printed scale and printed unit conflict,
set action=withhold_pairs for every affected raw position or give a proposed_conversion
correction for it; record the original scale, keep the suggested value separate and withhold
these estimates until the unit has independent support. A real zero stays zero. Verify residue
regimes, uncertainty and level of assignment before releasing any corrected link."""


def missing_design_links(inventory, answers):
    by_arms=defaultdict(list)
    for rule in inventory.get("decision_rules") or []:
        if rule.get("t") and rule.get("c") and rule["t"]!=rule["c"]:
            by_arms[rule["t"],rule["c"]].append(rule)
    proposals={}
    for source,answer in answers.items():
        for j,group in enumerate(answer["groups"]):
            if group.get("scope")!="target":continue
            cells=Counter(v[0] for v in group.get("cells",[]) if isinstance(v,list) and len(v)==9)
            existing={(v[0],v[1]) for v in group.get("pairs",[]) if isinstance(v,list) and len(v)==4}
            for arms,rules in by_arms.items():
                if cells[arms[0]]!=1 or cells[arms[1]]!=1 or arms in existing:continue
                relevant=[r for r in rules if r.get("experiment") in (None,"",group.get("exp"))]
                if not relevant:continue
                key=f"link{len(proposals)+1}"
                proposals[key]=dict(key=key,at=[source,j],t=arms[0],c=arms[1],rule_ids=[r.get("id") for r in relevant])
    return proposals


def apply_review(answers, review, proposals, issues):
    decisions={}
    for item in review.get("missing_link_decisions") or []:
        key=item.get("key")
        if key not in proposals or not item.get("evidence") or key in decisions:
            raise ValueError("Invalid or repeated design-link decision")
        if item.get("decision") not in ("link","hold","ineligible"):raise ValueError("Invalid design-link status")
        decisions[key]=item
    missing=set(proposals)-set(decisions)
    # A reader may omit an uncertain decision. Preserve its observations and record
    # the unresolved link, without treating the omission as an eligible contrast.
    issues.extend(dict(issue="unassessed directed design link",details=proposals[key]) for key in sorted(missing))
    by_address={(tuple(v["at"]),v["t"],v["c"]):k for k,v in proposals.items()}
    pair_edits=[]
    for edit in review["pair_edits"]:
        key=by_address.get((tuple(edit["at"]),edit["t"],edit["c"]))
        if key and decisions.get(key,{}).get("decision")!="link" and edit["kind"]!="ineligible":
            issues.append(dict(issue="unresolved change to proposed design link",details=edit))
            continue
        pair_edits.append(edit)
    linked={(tuple(e["at"]),e["t"],e["c"]) for e in pair_edits if e["kind"]!="ineligible"}
    for addr,key in by_address.items():
        decision=decisions.get(key)
        if decision and ((decision["decision"]=="link" and addr not in linked) or decision["decision"]=="hold"):
            issues.append(dict(issue="design comparison held",details=dict(proposal=proposals[key],decision=decision)))
    edits=[]
    value_reviews={}
    for edit in review["cell_edits"]:
        values=dict(edit.get("fields") or {})
        if edit["action"]=="correct" and "mean" in values:
            source,j,i=edit["at"]
            group=answers[source]["groups"][j]
            cell=group["cells"][i]
            value_reviews[id(cell)]=dict(first_source_reading=cell[2],first_unit_label=group.get("unit"),
                reviewed_alternative_mean=values["mean"],reviewed_alternative_unit=edit.get("proposed_unit"),
                alternative_basis=edit.get("basis","unresolved"),alternative_evidence=edit["evidence"])
        if edit["action"]=="correct" and "mean" in values and edit.get("basis") not in ("same_cell_reread","explicit_erratum"):
            proposed=values.pop("mean")
            note=edit["evidence"]
            issues.append(dict(issue="proposed value kept separate from the original",details=dict(
                at=edit["at"],proposed_mean=proposed,proposed_unit=edit.get("proposed_unit"),
                proposed_dispersion=values.get("error"),original_evidence=note)))
            # A proposed dispersion on a new scale cannot accompany the original mean.
            if "n" in values:edits.append(dict(edit,fields={"n":values["n"]}))
            edits.append(dict(edit,action="withhold_pairs",evidence=note))
        else:edits.append(edit)
    apply_edits(answers,dict(review,cell_edits=edits,pair_edits=pair_edits),issues)
    return value_reviews


def reconcile(paper,evidence,inventory,answers,issues,cap,folder):
    for i,answer in answers.items():
        if inventory["sources"][i].get("decision")=="support":
            for group in answer["groups"]:
                if group.get("scope")=="target":group["scope"]="support"
    if not any(a["groups"] for a in answers.values()):return {}
    proposed=missing_design_links(inventory,answers)
    groups=[]
    for source,answer in answers.items():
        for j,g in enumerate(answer["groups"]):
            groups.append(dict(at=[source,j],source=inventory["sources"][source]["label"],
                definition={k:g.get(k) for k in ("page_key","exp","metric","scope","unit","period","crop","depth","aggregation","background","axis")},
                cells=[[i,*v] for i,v in enumerate(g["cells"])],pairs=g.get("pairs",[])))
    materials=dict(design=inventory.get("decision_rules"),draft=groups,missing_design_links=list(proposed.values()))
    result=checked_image(paper["id"],"checked_cross_source",SCOPE+"\n"+PROMPT+"\n"+EXTRA+"\n"+policy(),
        [text_item(encoded(materials)),*source_inputs(evidence,evidence)],cap)
    revise(folder/"original_corrections.json",dict(missing_design_links=proposed,review=result))
    return apply_review(answers,result,proposed,issues)
