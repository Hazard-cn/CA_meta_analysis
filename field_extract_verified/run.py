"""Run original-page extraction with design review and per-source reconciliation."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from tempfile import TemporaryDirectory

from field_extract.export import CORE, template, write_table
from field_extract.library import REPORT, read_json, save
from field_extract_visual.run import assemble
from .read import read
from .originals import collect


def one(paper, destination, cap):
    complete = destination / "counts.json"
    if complete.is_file():
        return read_json(complete)
    evidence, issues = collect(paper)
    inventory, answers = read(paper, evidence, issues, cap)
    tables = assemble(paper, evidence, inventory, answers, issues)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        staging = Path(tmp) / "export"
        staging.mkdir()
        for name, rows in tables.items():
            header = template(name) if name in CORE else template("observations") if name=="pair_candidates" else ["paper_id"]
            write_table(staging/(name+".csv"), rows, header)
        counts = {k:len(v) for k,v in tables.items()}
        save(staging/"counts.json", counts)
        staging.rename(destination)
    return counts


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="+", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cap-usd", type=float, required=True)
    args = ap.parse_args()
    papers = {p["id"]:p for p in read_json(REPORT/"manifest.json")["papers"] if p["independent"]}
    if not set(args.ids)<=papers.keys() or len(args.ids)!=len(set(args.ids)):
        ap.error("Duplicate or unknown paper IDs")
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(one,papers[pid],args.out/pid,args.cap_usd):pid for pid in args.ids}
        failures=0
        for future in as_completed(jobs):
            pid=jobs[future]
            try:
                print(pid,future.result(),flush=True)
            except Exception as err:
                failures+=1
                save(args.out/"errors"/(pid+".json"),dict(type=type(err).__name__,message=str(err)[:400]))
                print(pid,type(err).__name__,flush=True)
    if failures:raise SystemExit(1)
