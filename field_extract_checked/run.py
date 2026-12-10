"""Extract one registered paper with original-scale and published-comparison checks."""
import argparse
import os
from collections import Counter,defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from field_extract.export import CORE, slug, template, write_table
from field_extract.library import REPORT, ROOT, read_json, save
from field_extract_scoped.estimands import annotate
from field_extract_scoped.legacy_doc import include_legacy
from field_extract_verified.originals import collect
from field_extract_visual.run import assemble
from .crosscheck import reconcile
from .endpoints import verify
from .read_sources import read, checked_image


def bind_value_reviews(paper_id,answers,tables,reviews):
    by_id={o["arm_observation_id"]:o for o in tables["arm_observations"]}
    arms={o["arm_id"] for o in by_id.values()}
    for source,answer in answers.items():
        for group_no,group in enumerate(answer["groups"]):
            for cell_no,cell in enumerate(group["cells"]):
                review=reviews.get(id(cell))
                if review is None:continue
                # assemble() chooses the final experiment/arm ID. Resolve its exact
                # exported address even if a pooled experiment was created on export.
                matches=[by_id[key] for arm in arms
                         if (key:=paper_id+"/"+slug("visual",f"v2_{source}",group_no,cell_no,arm)) in by_id]
                if len(matches)==1:matches[0].update(review)
                else:tables["review"].append(dict(paper_id=paper_id,issue="reviewed cell has no unique export address",
                    details=dict(source=source,group=group_no,cell=cell_no,review=review)))


def bind_pair_evidence(paper_id,answers,tables):
    by_obs={r["arm_observation_id"]:r for r in tables["arm_observations"]}
    experiments={r["experiment_id"].removeprefix(paper_id+"/") for r in tables["experiments"]}
    notes={}
    for source,answer in answers.items():
        for group_no,g in enumerate(answer["groups"]):
            exp=g.get("exp")
            if exp not in experiments and len(experiments)==1:exp=next(iter(experiments))
            arm_ids={}
            for idx,v in enumerate(g["cells"]):
                if len(v)!=9:continue
                arm=paper_id+"/"+slug("arm",exp,v[0])
                oid=paper_id+"/"+slug("visual",f"v2_{source}",group_no,idx,arm)
                if oid in by_obs:arm_ids[v[0]]=oid
            for link in g.get("pairs") or []:
                if len(link)!=4 or link[0] not in arm_ids or link[1] not in arm_ids:continue
                notes[arm_ids[link[0]],arm_ids[link[1]]]=link[3]
    by_comparison=defaultdict(set)
    for records in (tables["pair_candidates"],tables["meta_review_queue"]):
        for r in records:
            ids=(r["treatment_arm_observation_id"],r["control_arm_observation_id"])
            t,c=(by_obs[key] for key in ids)
            evidence=notes.get(ids)
            if not evidence:raise ValueError("Missing original group evidence for exported pair")
            r["pair_evidence"]=evidence
            r["treatment_source_cell"]=f"{t['table_figure_id']} | {t['row_context']} | {t['column_context']}"
            r["control_source_cell"]=f"{c['table_figure_id']} | {c['row_context']} | {c['column_context']}"
            r["pair_background"]=t["background"]
            by_comparison[r["comparison_id"]].add(evidence)
    for r in tables["comparisons"]:
        if len(by_comparison[r["comparison_id"]])>1:
            r["comparison_notes"]="Design shared by several estimates. Each pair carries its own source cells, stratum and evidence."


def one(paper, destination, cap):
    if (destination/"counts.json").is_file():return read_json(destination/"counts.json")
    folder=ROOT/"reports/field_checked_image_only_v6/papers"/paper["id"]
    evidence,issues=collect(paper)
    include_legacy(paper,evidence,issues)
    inventory,answers=read(paper,evidence,issues,cap,folder)
    reviews=reconcile(paper,evidence,inventory,answers,issues,cap,folder)
    tables=assemble(paper,evidence,inventory,answers,issues)
    bind_value_reviews(paper["id"],answers,tables,reviews)
    bind_pair_evidence(paper["id"],answers,tables)
    annotate(paper,evidence,inventory,tables,cap,folder,request=checked_image)
    verify(paper,evidence,inventory,tables,folder)
    destination.parent.mkdir(parents=True,exist_ok=True)
    counts={name:len(rows) for name,rows in tables.items()}
    with TemporaryDirectory(dir=destination.parent) as root:
        stage=Path(root)/"export"
        for name,rows in tables.items():
            columns=template(name) if name in CORE else template("observations") if name=="pair_candidates" else ["paper_id"]
            write_table(stage/(name+".csv"),rows,columns)
        save(stage/"counts.json",counts)
        stage.rename(destination)
    return counts


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--ids",nargs="+",required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--cap-usd",type=float,default=float(os.environ.get("CA_BLIND_OPENAI_LIMIT","125")))
    args=parser.parse_args()
    papers={p["id"]:p for p in read_json(REPORT/"manifest.json")["papers"] if p["independent"]}
    if any(count!=1 or pid not in papers for pid,count in Counter(args.ids).items()):
        parser.error("IDs must be unique and in the paper manifest")
    for pid in args.ids:
        print(pid,one(papers[pid],args.out/pid,args.cap_usd),flush=True)
