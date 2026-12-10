"""Separate extraction, independent source reading and comparison costs per paper."""
import argparse
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from field_extract.export import write_table
from field_extract.library import REPORT,read_json,save
from .blind_round import BASE

def expenses(n):
    folder=BASE/f"round{n}";lock=read_json(folder/"lock.json");ids=set(lock["ids"])
    by=defaultdict(lambda:dict(requests=0,known_cost=0.,unsettled_reservation=0.,provider_seconds=0.))
    since=lock["time_utc"]
    for filename,currency,div in (("usage.sqlite3","CNY",1e6),("gpt_vision.sqlite3","USD",1)):
        with closing(sqlite3.connect(REPORT/filename,timeout=30)) as db:
            records=db.execute("SELECT paper,stage,state,held,spent,elapsed,started FROM calls WHERE started>=?",(since,)).fetchall()
        for pid,s,state,held,spent,elapsed,when in records:
            if pid not in ids:continue
            exported=folder/"predictions"/pid/"counts.json"
            after_export=exported.is_file() and datetime.fromisoformat(when).timestamp()>exported.stat().st_mtime
            if s.startswith(("management_evidence_","development_")):role="separate_development"
            elif s.startswith("checked_") and lock.get("engine")!="checked_sources":role="separate_development"
            elif s.startswith("scoped_") and after_export:role="separate_development"
            elif s.startswith("scoped_") and lock.get("engine") not in {"scoped_sources","checked_sources"}:role="separate_development"
            elif s.startswith("verified_") and lock.get("engine")!="verified_sources":role="separate_development"
            elif s.startswith("blind_source_reference"):role="blinded_original"
            elif s.startswith("blind_source_comparison"):role="scoring"
            elif currency=="USD" and lock.get("engine","baseline")=="baseline":role="separate_development"
            else:role="extraction"
            x=by[pid,role,currency,state];x["requests"]+=1;x["known_cost"]+=(spent or 0)/div
            x["unsettled_reservation"]+=held/div if spent is None else 0;x["provider_seconds"]+=elapsed or 0
    rows=[dict(paper_id=pid,role=role,currency=c,state=st,**v) for (pid,role,c,st),v in sorted(by.items())]
    write_table(folder/"cost_per_paper.csv",rows)
    summary={}
    for role in ("extraction","blinded_original","scoring","separate_development"):
        summary[role]={c:dict(known=round(sum(r["known_cost"] for r in rows if r["role"]==role and r["currency"]==c),6),
                                unsettled=round(sum(r["unsettled_reservation"] for r in rows if r["role"]==role and r["currency"]==c),6)) for c in ("CNY","USD")}
    save(folder/"cost_summary.json",summary)
    return summary

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--round",type=int,required=True);print(expenses(ap.parse_args().round))
