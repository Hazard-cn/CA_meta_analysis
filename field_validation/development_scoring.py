"""Compare a development export to a previous frozen source reading without counting blind passes."""
import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from field_extract.library import read_json,save,digest
from .blind_round import BASE,BOOK
from .reference import packet,words,review_request
from .score import judging_prompt,prepare,decide


def compare(folder,paper,round_number):
    pid=paper["id"];original=BASE/f"round{round_number}";ref_file=original/"reference"/(pid+".json")
    data=folder/pid;document=read_json(ref_file);ref=document["reference"]
    info,obs,pairs,queue=prepare(paper,ref,data)
    blocks,missing=packet(paper,original/"reference_evidence"/pid)
    blocks.append(words(json.dumps(dict(frozen_reference=ref,comparison_data=info),ensure_ascii=False)))
    protocol="scoped_original_v3" if (data/"meta_inputs.csv").is_file() else "verified_source_v2"
    prompt=judging_prompt(protocol)
    result=review_request(pid,"development_scoped_source_comparison",prompt,blocks,float(os.environ["CA_BLIND_OPENAI_LIMIT"]))
    score=decide(ref,result,info,obs,pairs,queue,missing)
    save(folder/"development_scores"/(pid+".json"),dict(paper=pid,reference_sha=digest(ref_file.read_bytes()),
        prediction_hashes={p.name:digest(p.read_bytes()) for p in data.glob("*.csv")},outcome=score,judgement=result,
        independent_new_pass=False))
    print(pid,score["status"],score["reasons"],flush=True)


if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--folder",type=Path,required=True)
    ap.add_argument("--ids",nargs="+",required=True);ap.add_argument("--round",type=int,required=True)
    a=ap.parse_args();papers={p["id"]:p for p in read_json(BOOK)["papers"]}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda pid:compare(a.folder,papers[pid],a.round),a.ids))
