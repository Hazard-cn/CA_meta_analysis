"""Distinguish the intervention being estimated from the strength of its design."""
from collections import defaultdict
from field_extract.library import revise
from field_extract.plan import policy
from field_extract_visual.originals import source_inputs,text_item
from .read import encoded,visual_request

TASK="""Read the ORIGINAL methods, the arm labels and the draft comparison definitions. Decide
for each supplied record which intervention it estimates. A treatment comparison can be usable
for rotation or for a management package even when it is ineligible for an isolated tillage
effect. Conditional design quality is not an exposure name. Explicitly resolve two separate
questions: (1) whether these arms are matched for an effect of tillage alone under the project's
52 conditions, and (2) which other managed intervention can be tested if they are not. Do not
turn a changed previous crop into a conditional tillage comparison. A single cover-crop, residue
or rotation difference may support its own estimand when other management is known comparable.
Do not assume final residue placement under plowing from the implement label. Consider complete
reported operations across the interval as evidence for either a definite, conditional or
unresolved comparison. Report which arm each fact applies to. Same crop, season, depth, site,
aggregation and applied management background matter. If an effect changes across the listed
contexts, give a defensible common classification or unresolved; never promote the whole set.
For observational/pooled, report allocation and replication uncertainty separately.
Output {"decisions":[{"key":"exact supplied key","intervention":"tillage|residue|cover_crop|rotation|
management_package|other|unresolved","tillage_alone":"supported|conditional|excluded|unresolved",
"alternative":"supported|conditional|excluded|not_applicable|unresolved",
"design":"randomized|quasi_experimental|observational|unclear","evidence":"physical original
page(s) and actual conditions in each arm","limitations":"conditions affecting interpretation"}]}.
One decision per identifier. Keep decisions compact. Each paired estimate keeps its numerical
and evidence checks separately."""


def annotate(p,evidence,inventory,tables,cap,folder,request=None):
    pairs=tables["pair_candidates"]
    tables["meta_inputs"]=[]
    if not pairs:return
    comparisons={c["comparison_id"]:c for c in tables["comparisons"]}
    arm_obs={c["arm_observation_id"]:c for c in tables["arm_observations"]}
    for obs in arm_obs.values():
        raw,separator,hold=str(obs.get("value_raw") or "").partition(" | Paired use held: ")
        if separator:
            obs["value_raw"]=raw
            obs["pair_use_hold_reason"]=hold
    grouped=defaultdict(list)
    for pair in pairs:grouped[pair["comparison_id"]].append(pair)
    specs=[]
    for cid,links in grouped.items():
        a=links[0]
        scopes=sorted({str((v["outcome_metric"],v["crop_name"],arm_obs[v["treatment_arm_observation_id"]]["background"])) for v in links})
        specs.append(dict(key=cid,t=a["treatment_label"],c=a["control_label"],draft=comparisons[cid]["comparison_notes"],
                          contexts=scopes,periods=sorted({str(v.get("season_label")) for v in links})))
    keys=[k for k in inventory.get("methods_keys") or [] if isinstance(k,str) and k in evidence]
    if not keys:keys=[k for k,v in evidence.items() if v["doc"]=="main"]
    result=(request or visual_request)(p["id"],"scoped_intervention_rules",TASK+"\n"+policy(),[
        text_item(encoded(dict(registered_contrasts=specs,original_design=inventory.get("decision_rules")))),
        *source_inputs(evidence,keys)],cap)
    revise(folder/"intervention_scope.json",result)
    decisions={};seen=set()
    for item in result.get("decisions",[]):
        cid=item.get("key")
        if cid in seen:decisions.pop(cid,None);continue
        seen.add(cid)
        if cid not in comparisons or not item.get("evidence"):continue
        if item.get("intervention") not in {"tillage","residue","cover_crop","rotation","management_package","other","unresolved"}:continue
        if item.get("tillage_alone") not in {"supported","conditional","excluded","unresolved"}:continue
        if item.get("alternative") not in {"supported","conditional","excluded","not_applicable","unresolved"}:continue
        decisions[cid]=dict(estimand=item["intervention"],tillage_alone_status=item["tillage_alone"],
            other_intervention_status=item["alternative"],assignment_design=item.get("design"),management_evidence=item["evidence"],
            management_limits=item.get("limitations"))
    for cid in grouped:
        fields=decisions.get(cid,dict(estimand="unresolved",tillage_alone_status="unresolved",other_intervention_status="unresolved"))
        comparisons[cid].update(fields)
        if cid not in decisions:tables["review"].append(dict(paper_id=p["id"],issue="Unresolved intervention scope",details=cid))
    for subset in (pairs,tables["meta_review_queue"]):
        for pair in subset:
            comp=comparisons[pair["comparison_id"]]
            fields=("estimand","tillage_alone_status","other_intervention_status","assignment_design","management_evidence","management_limits")
            pair.update({k:comp.get(k) for k in fields})
            reasons=[arm_obs[pair[side+"_arm_observation_id"]].get("pair_use_hold_reason") for side in ("treatment","control")]
            pair["numeric_pair_hold"]=" | ".join(dict.fromkeys(reason for reason in reasons if reason))
    for pair in tables["meta_review_queue"]:
        tillage=pair["estimand"]=="tillage" and pair["tillage_alone_status"] in {"supported","conditional"}
        other=pair["estimand"] in ("residue","cover_crop","rotation","management_package") and pair["other_intervention_status"] in {"supported","conditional"}
        if pair["numeric_pair_hold"] or not (tillage or other):continue
        arms=[arm_obs[pair[side+"_arm_observation_id"]] for side in ("treatment","control")]
        weighted=all(a.get("uncertainty_value") is not None and a.get("uncertainty_type") in ("SD","SE")
                     and type(a.get("n")) is int and a["n"]>=2 and a.get("n_basis") for a in arms)
        status=pair["tillage_alone_status"] if tillage else pair["other_intervention_status"]
        tables["meta_inputs"].append(dict(pair,has_arm_error_and_n=weighted,
            analysis_role="supported" if status=="supported" else "conditional_sensitivity",
            original_review_status="candidate_pending_independent_source_check",
            analysis_set="tillage" if tillage else pair["estimand"]))
