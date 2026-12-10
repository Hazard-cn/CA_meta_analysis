"""Reapply structural predicates to saved judgments without new model calls or threshold changes."""
import argparse
from field_extract.library import digest,read_json,save
from .blind_round import BASE,BOOK
from .score import prepare,decide

def apply(n):
    folder=BASE/f"round{n}";papers={p["id"]:p for p in read_json(BOOK)["papers"]}
    for path in (folder/"scores").glob("*.json"):
        s=read_json(path);pid=s["paper_id"]
        reference=read_json(folder/"reference"/path.name)
        if digest((folder/"reference"/path.name).read_bytes())!=s["reference_sha"]:raise ValueError("Changed reference")
        ref=reference["reference"];data=folder/"predictions"/pid
        if any(digest((data/f).read_bytes())!=sha for f,sha in s["prediction_hashes"].items()):raise ValueError("Changed prediction")
        info,obs,pairs,queue=prepare(papers[pid],ref,data)
        current=decide(ref,s["judgement"],info,obs,pairs,queue,reference["missing_objects"])
        if current==s["outcome"]:continue
        old=folder/"original_structural_scores"/path.name
        if not old.exists():save(old,s)
        s.update(outcome=current,structural_recheck="Reapplied frozen source judgments. Correct abstention, null treatment effects, and contextual-only quantitative anchors are distinguished from eligible target means.")
        save(path,s)

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True);apply(ap.parse_args().round)
