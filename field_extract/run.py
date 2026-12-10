"""One bounded, restartable batch from manifest to the five core tables."""
import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .export import export
from .library import REPORT, digest, freeze, read_json, revise
from .plan import plan
from .read_sources import read_paper
from .recover_pairs import recover


def run(args):
    manifest=read_json(REPORT/"manifest.json") if (REPORT/"manifest.json").exists() else freeze()
    index={p["id"]:p for p in manifest["papers"] if p["independent"]}
    ids=(args.ids if args.ids else list(index) if args.all_papers else manifest[args.sample])
    if not ids or len(set(ids))!=len(ids) or not set(ids)<=index.keys():
        raise ValueError("Choose valid unique independent paper IDs")
    if args.out.exists():raise FileExistsError("Choose a new export directory")
    if args.limit:ids=ids[:args.limit]
    failures={}
    stop_dispatch=False
    def fingerprint(pid):
        p=index[pid]
        return dict(main=p["sha"],supplements=[s["sha"] for s in p["si"]],vision=args.vision)
    def work(pid):
        base=REPORT/"papers"/pid
        marker=base/"completed_batch.json"
        if not args.refresh and marker.exists():
            prior=read_json(marker)
            if prior.get("inputs")==fingerprint(pid) and prior.get("artifacts") and all(
                (base/name).is_file() and digest((base/name).read_bytes())==sha
                for name,sha in prior["artifacts"].items()):
                return
        plan(index[pid],args.cap_cny)
        read_paper(index[pid],args.cap_cny,reuse=not args.refresh)
        recover(index[pid],args.cap_cny)
        if args.vision=="gpt":
            from .digitize import run as digitize
            for s in read_json(base/"source_census.json"):
                if s.get("kind")!="figure" or s.get("action") not in {"extract","inspect","unresolved"}:continue
                if s.get("document_sha"):continue
                reading=base/"read"/(s["key"]+".json")
                result=read_json(reading).get("result",{}) if reading.is_file() else {}
                # Only spend on plots plausibly containing numerical outcomes, including uncalibrated reads.
                details=" ".join(str(s.get(f,"")) for f in ("grid","label","reason"))
                if not result.get("groups") and not re.search(r"yield|organic (?:carbon|c\b)|soil (?:water|moisture)|microbial biomass|runoff|water use efficiency|CO2|emissions|total cost|nitrogen use efficiency",details,re.I):continue
                digitize(index[pid],s["key"],args.cap_cny,"gpt",args.max_usd)
        paths=[base/"inventory.json",base/"source_census.json"]
        for folder in ("read","link_reviews","digitized_gpt"):
            paths.extend((base/folder).glob("*.json"))
        revise(marker,dict(inputs=fingerprint(pid),artifacts={str(f.relative_to(base)):digest(f.read_bytes()) for f in paths}))
    # Refill at most four workers; a provider/budget error stops new dispatch.
    remaining=iter(ids)
    done=[]
    with ThreadPoolExecutor(max_workers=4) as pool:
        active={pool.submit(work,pid):pid for pid in [next(remaining,None) for _ in range(4)] if pid}
        while active:
            future=next(as_completed(active))
            pid=active.pop(future)
            try:
                future.result()
                done.append(pid)
            except Exception as exc:
                local_problem=isinstance(exc,(ValueError,KeyError,IndexError,FileNotFoundError))
                failures[pid]={"kind":type(exc).__name__,"reason":str(exc)[:350] if local_problem or isinstance(exc,RuntimeError) else type(exc).__name__}
                if not local_problem:stop_dispatch=True
            nxt=next(remaining,None) if not stop_dispatch else None
            if nxt:active[pool.submit(work,nxt)]=nxt
    receipt=dict(requested=ids,finished=done,failed=failures,unstarted=list(remaining))
    revise(args.out.parent/(args.out.name+"_run.json"),receipt)
    if done:
        completed=set(done)
        export([pid for pid in ids if pid in completed],args.out)
    if failures:raise SystemExit(json.dumps(failures,ensure_ascii=False))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    select=parser.add_mutually_exclusive_group()
    select.add_argument("--ids",nargs="+")
    select.add_argument("--sample",choices=["pilot","reserve"],default="pilot")
    select.add_argument("--all-papers",action="store_true")
    parser.add_argument("--limit",type=int)
    parser.add_argument("--vision",choices=["cached","gpt"],default="cached")
    parser.add_argument("--max-usd",type=float,default=1)
    parser.add_argument("--refresh",action="store_true",help="Re-evaluate finished paper checkpoints using the current prompts")
    parser.add_argument("--cap-cny",type=float,default=400)
    parser.add_argument("--out",required=True,type=Path)
    run(parser.parse_args())
