"""Write an honest per-paper status, including every locked failure and pending case."""
import argparse
from collections import Counter
from field_extract.export import write_table
from field_extract.library import read_json,save
from .blind_round import BASE

def snapshot(n):
    folder=BASE/f"round{n}";lock=read_json(folder/"lock.json");rows=[]
    for pid in lock["ids"]:
        ref=folder/"reference"/(pid+".json");pred=folder/"predictions"/pid/"counts.json"
        score=folder/"scores"/(pid+".json");review=folder/"adjudication"/(pid+".json")
        row=dict(paper_id=pid,pdf_sha=lock["source_sha"][pid],supplements=len(lock["si"].get(pid,[])),
                 reference_locked=ref.exists(),exported=pred.exists(),compared=score.exists(),status="pending")
        if pred.is_file():row.update(read_json(pred))
        if ref.is_file():
            r=read_json(ref)["reference"]
            row.update(reference_result=r["paper_result"],reference_complete=r["complete"],sampled_sources=len(r["checks"]))
        if score.is_file():row.update(read_json(score)["outcome"])
        if review.is_file():
            v=read_json(review)
            if not v.get("evidence") or not v.get("basis"):raise ValueError("Missing adjudication basis")
            row.update(status=v["status"],adjudication_basis=v["basis"])
            if v.get("paper_result") in {"positive","negative","unresolved"}:
                row["comparison_paper_result"]=row.get("paper_result")
                row["paper_result"]=v["paper_result"]
        for group in ("prediction_errors","reference_errors","score_errors"):
            path=folder/group/(pid+".json")
            if path.exists() and not ({"prediction_errors":pred,"reference_errors":ref,"score_errors":score}[group]).exists():
                row.update(status="technical_failure",technical_error=read_json(path))
        rows.append(row)
    counts=dict(Counter(r["status"] for r in rows))
    family_file=folder/"family_review.json"
    shared=read_json(family_file).get("confirmed_shared_field",[]) if family_file.exists() else []
    family_by_id={pid:"/".join(sorted(group["ids"])) for group in shared for pid in group["ids"]}
    for r in rows:
        r["source_confirmed_shared_field"]=family_by_id.get(r["paper_id"],"")
    history_file=folder/"historical_overlap.json"
    history=read_json(history_file) if history_file.is_file() else {}
    for r in rows:
        r["historical_calibration_match"]=history.get(r["paper_id"],{}).get("source","")
    fresh_passes=[r for r in rows if r["status"]=="pass" and r["paper_id"] not in history]
    passing_families={family_by_id.get(r["paper_id"],r["paper_id"]) for r in fresh_passes}
    details=[];reverse=[]
    for path in (folder/"scores").glob("*.json"):
        scored=read_json(path);pid=scored["paper_id"];ref=read_json(folder/"reference"/(pid+".json"))["reference"]
        for a in scored["judgement"].get("checks",[]):
            i=a.get("i")
            if type(i)!=int or not 0<=i<len(ref["checks"]):continue
            c=ref["checks"][i]
            details.append(dict(paper_id=pid,check=i,doc=c.get("doc"),page=c.get("page"),label=c.get("label"),
                metric=c.get("endpoint"),expected_t=c.get("t"),expected_c=c.get("c"),expected_contrast=c.get("contrast"),
                actual_t_id=a.get("t_id"),actual_c_id=a.get("c_id"),actual_pair_id=a.get("pair_id"),
                means_and_units=a.get("means_units"),dispersion_and_n=a.get("uncertainty_n"),context=a.get("context"),
                direction=a.get("direction"),contrast_class=a.get("class_ok"),printed_evidence=c.get("printed_evidence"),
                assessment=a.get("reason"),source_reference_dispute=bool(scored["judgement"].get("reference_disputes"))))
        for a in scored["judgement"].get("reverse",[]):
            reverse.append(dict(paper_id=pid,**a))
    write_table(folder/"source_checks_scored.csv",details,["paper_id","check"])
    write_table(folder/"reverse_checks_scored.csv",reverse,["paper_id","id","ok"])
    for row in rows:
        if not row["compared"]:continue
        sampled=[entry for entry in details if entry["paper_id"]==row["paper_id"]]
        cited=[entry for entry in reverse if entry["paper_id"]==row["paper_id"]]
        row["scored_items"]=len(sampled)
        for field in ("means_and_units","dispersion_and_n","context","direction","contrast_class"):
            row[field+"_correct"]=sum(entry[field] is True for entry in sampled)
        row["reverse_accepted"]=sum(entry.get("ok") is True for entry in cited)
        # This describes sampled candidates, independently of the paper-level verdict.
        row["reviewer_supported_sampled_pairs"]=sum(
            entry["actual_pair_id"] and entry["expected_contrast"] in ("strict","package","conditional")
            and all(entry[k] is True for k in ("means_and_units","dispersion_and_n","context","direction","contrast_class"))
            or 0 for entry in sampled)
    summary=dict(locked=len(rows),exported=sum(r["exported"] for r in rows),reference_locked=sum(r["reference_locked"] for r in rows),
        compared=sum(r["compared"] for r in rows),all_statuses=counts,passed=len(fresh_passes),
        historical_calibration_matches=len(history),all_passed_including_calibration=counts.get("pass",0),
        positive_passes=sum(r.get("paper_result",r.get("reference_result"))=="positive" for r in fresh_passes),
        passes_with_verified_pairs=sum(r.get("confirmed_pairs",0)>0 for r in fresh_passes),
        verified_negative_passes=sum(r.get("paper_result",r.get("reference_result"))=="negative" for r in fresh_passes),
        observed_passing_families=len(passing_families),source_identified_shared_field_groups=len(shared),
        reviewer_supported_sampled_pairs=sum(r.get("reviewer_supported_sampled_pairs",0) for r in rows),
        papers_with_reviewer_supported_sampled_pair=sum(r.get("reviewer_supported_sampled_pairs",0)>0 for r in rows),
        sampled_source_checks=len(details),reviewer_dimensions={k:sum(x[k] is True for x in details) for k in
            ("means_and_units","dispersion_and_n","context","direction","contrast_class")},
        reverse_checks=len(reverse),reverse_accepted=sum(x.get("ok") is True for x in reverse))
    positive_rule=lock.get("engine") in {"scoped_sources","checked_sources"} or summary["positive_passes"]>=30
    summary["threshold_met"]=len(passing_families)>=50 and positive_rule and not any(
        counts.get(k,0) for k in ("pending","provisional_pass"))
    write_table(folder/"paper_status.csv",rows);save(folder/"status.json",summary)
    return summary

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True);print(snapshot(ap.parse_args().round))
