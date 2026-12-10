"""Execute the locked version via the public batch entry, isolating each export."""
import argparse
import os
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor,as_completed
from types import SimpleNamespace
from field_extract.library import ROOT,read_json,digest,save
from field_extract.run import run
from .blind_round import BASE

def predict_round(n,only=None,workers=4):
    folder=BASE/f"round{n}"
    lock=read_json(folder/"lock.json")
    if only and not set(only)<=set(lock["ids"]):
        raise ValueError("Requested paper outside the preregistered cohort")
    if any(digest((ROOT/"field_extract"/name).read_bytes())!=sha for name,sha in lock["extractor"].items()):
        raise ValueError("Frozen extraction code changed")
    if any(digest((ROOT/"field_extract_visual"/name).read_bytes())!=sha for name,sha in lock.get("visual_extractor",{}).items()):
        raise ValueError("Frozen visual extraction code changed")
    if any(digest((ROOT/"field_extract_verified"/name).read_bytes())!=sha for name,sha in lock.get("verified_extractor",{}).items()):
        raise ValueError("Frozen verified extraction code changed")
    if any(digest((ROOT/"field_extract_scoped"/name).read_bytes())!=sha for name,sha in lock.get("scoped_extractor",{}).items()):
        raise ValueError("Frozen scoped extraction code changed")
    if any(digest((ROOT/"field_extract_checked"/name).read_bytes())!=sha for name,sha in lock.get("checked_extractor",{}).items()):
        raise ValueError("Frozen checked extraction code changed")
    if lock.get("management_policy_sha") and digest((ROOT/"reports/ca_management_evidence_20261206/保护性耕作管理差异_52项配对判定.md").read_bytes())!=lock["management_policy_sha"]:
        raise ValueError("Original management rules changed")
    if lock.get("engine") in {"verified_sources","scoped_sources","checked_sources"}:
        if lock["engine"]=="checked_sources":
            from field_extract_checked.run import one as verified_one
        elif lock["engine"]=="scoped_sources":
            from field_extract_scoped.run import one as verified_one
        else:
            from field_extract_verified.run import one as verified_one
        from .blind_round import BOOK
        papers={p["id"]:p for p in read_json(BOOK)["papers"]}
    os.environ["CA_BLIND_TEST_PEAK_MANIFEST"]=str(folder/"lock.json")
    def one(pid):
        dest=folder/"predictions"/pid
        if (dest/"counts.json").exists():return "cached"
        try:
            if lock.get("engine") in {"verified_sources","scoped_sources","checked_sources"}:
                verified_one(papers[pid],dest,float(os.environ["CA_BLIND_OPENAI_LIMIT"]))
            elif lock.get("engine")=="original_pages":
                from field_extract_visual.run import run as visual_run
                visual_run([pid],dest,float(os.getenv("CA_BLIND_OPENAI_LIMIT","45")))
            else:
                run(SimpleNamespace(ids=[pid],sample=None,all_papers=False,out=dest,limit=None,refresh=False,
                                    cap_cny=400,vision="cached",max_usd=0))
            return "exported"
        except (Exception,SystemExit) as exc:
            error=folder/"prediction_errors"/(pid+".json")
            if error.is_file():
                save(folder/"prior_prediction_errors"/pid/(digest(error.read_bytes())+".json"),read_json(error))
            save(error,dict(kind=type(exc).__name__,message=str(exc)[:650]))
            return "failed"
    with ThreadPoolExecutor(max_workers=workers) as pool:
        tasks={pool.submit(one,pid):pid for pid in lock["ids"] if not only or pid in only}
        for f in as_completed(tasks):print("PAPER",tasks[f],f.result(),flush=True)

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True)
    ap.add_argument("--ids",nargs="+")
    ap.add_argument("--workers",type=int,choices=(1,2,3,4),default=4)
    ap.add_argument("--resume-stream",action="store_true")
    args=ap.parse_args()
    if args.resume_stream:
        from .transport_retry import resume
    with resume(BASE/f"round{args.round}",args.ids or []) if args.resume_stream else nullcontext():
        predict_round(args.round,args.ids,args.workers)
