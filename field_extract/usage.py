"""Export request-based costs and provider elapsed time, including incomplete answers."""
import argparse
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from .export import write_table
from .library import REPORT


def summarize(destination):
    rows=[]
    for name,filename,unit,divisor in (("DeepSeek","usage.sqlite3","CNY",1e6),("OpenAI","gpt_vision.sqlite3","USD",1)):
        if not (REPORT/filename).is_file():continue
        with closing(sqlite3.connect(REPORT/filename)) as db:
            records=db.execute("SELECT paper, stage, state, held, spent, elapsed, started FROM calls ORDER BY started").fetchall()
        groups=defaultdict(lambda:dict(calls=0,known_cost=0,reserved_unsettled=0,provider_seconds=0))
        seen=set()
        for paper,stage,state,held,spent,elapsed,started in records:
            phase="first_request_for_stage"
            if (paper,stage) in seen or "_rows_" in stage or stage.endswith("_marginal_review"):phase="repeat_or_recovery"
            if stage.startswith("digitize_"):phase="figure_digitization"
            seen.add((paper,stage))
            r=groups[paper,phase,state]
            r["calls"]+=1
            r["known_cost"]+=(spent or 0)/divisor
            r["reserved_unsettled"]+=held/divisor if spent is None else 0
            r["provider_seconds"]+=elapsed or 0
        for (paper,phase,state),r in sorted(groups.items()):
            rows.append(dict(paper_id=paper,provider=name,currency=unit,stage_group=phase,state=state,**r))
    write_table(destination,rows)
    return rows


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--out",type=Path,required=True)
    summarize(ap.parse_args().out)
