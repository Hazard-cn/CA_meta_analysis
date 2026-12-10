"""Export scoped original-source readings into the existing five tables."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from field_extract.export import CORE,template,write_table
from field_extract.library import REPORT,ROOT,read_json,save
from field_extract_verified.originals import collect
from field_extract_visual.run import assemble
from .read import read
from .legacy_doc import include_legacy
from .reconcile import reconcile
from .estimands import annotate


def one(paper,destination,cap):
    done=destination/"counts.json"
    if done.is_file():return read_json(done)
    folder=ROOT/"reports/field_scoped_v4"/"papers"/paper["id"]
    evidence,issues=collect(paper)
    include_legacy(paper,evidence,issues)
    inventory,answers=read(paper,evidence,issues,cap,folder)
    reconcile(paper,evidence,inventory,answers,issues,cap,folder)
    tables=assemble(paper,evidence,inventory,answers,issues)
    annotate(paper,evidence,inventory,tables,cap,folder)
    destination.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        staging=Path(temp)/"export";staging.mkdir()
        for name,rows in tables.items():
            header=template(name) if name in CORE else template("observations") if name=="pair_candidates" else ["paper_id"]
            write_table(staging/(name+".csv"),rows,header)
        counts={name:len(rows) for name,rows in tables.items()}
        save(staging/"counts.json",counts)
        staging.rename(destination)
    return counts


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--ids",nargs="+",required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--cap-usd",type=float,required=True)
    args=parser.parse_args()
    papers={p["id"]:p for p in read_json(REPORT/"manifest.json")["papers"] if p["independent"]}
    if len(set(args.ids))!=len(args.ids) or not set(args.ids)<=papers.keys():parser.error("Unknown or repeated paper")
    def run(pid):
        try:
            result=one(papers[pid],args.out/pid,args.cap_usd)
            print(pid,result,flush=True);return True
        except Exception as exc:
            save(args.out/"errors"/(pid+".json"),dict(kind=type(exc).__name__,message=str(exc)[:400]))
            print(pid,type(exc).__name__,flush=True);return False
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(run,args.ids))
    if not all(results):raise SystemExit(1)
