"""Original-page extraction to the existing v1.7 core tables and review queue."""
import argparse
import json
import math
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from field_extract.export import CORE,DOMAINS,dictionary_id,flat,slug,template,validate,write_table
from field_extract.library import REPORT,digest,read_json,save
from .originals import OUTPUT,collect
from .read import extract

TABLES=(*CORE,"pair_candidates","meta_review_queue","source_coverage","review")
def finite(v):return type(v) in (float,int) and math.isfinite(v)

def assemble(p,evidence,inventory,answers,issues):
    pid=p["id"];local=lambda x:pid+"/"+str(x);rows={k:[] for k in TABLES}
    rows["papers"].append(dict(paper_id=pid,doi=p["doi"],title=p["title"],full_text_file=p["pdf"],
        source_pdf_sha256=p["sha"],related_paper_ids=p["families"],human_verification_status="unreviewed",
        publication_year=(inventory.get("paper") or {}).get("year"),authors=(inventory.get("paper") or {}).get("authors")))
    exps={}
    for e in inventory.get("experiments",[]):
        k=e.get("id")
        if not k or k in exps:continue
        exps[k]=e
        rows["experiments"].append(dict(experiment_id=local(k),paper_id=pid,site_name=e.get("site"),country=e.get("country"),
            design_type=e.get("design"),experimental_unit=e.get("unit"),experiment_notes=e.get("evidence"),source_replicates_claim=e.get("replication")))
    arms={}; comps={};seen_pairs=set()
    def arm(exp,k,label,scope=None,management=None):
        uid=local(slug("arm",exp,k))
        if uid not in arms:
            arms[uid]=dict(arm_id=uid,experiment_id=local(exp),paper_id=pid,arm_label_reported=label,
                           arm_estimand=scope,arm_notes=management)
            rows["treatment_arms"].append(arms[uid])
        return uid
    for a in inventory.get("arms",[]):
        if a.get("exp") in exps and a.get("id"):arm(a["exp"],a["id"],a.get("label"),a.get("scope"),a.get("management"))
    for i,s in enumerate(inventory["sources"]):
        key=s.get("key");source=evidence.get(key)
        sk=f"v2_{i}"
        cov=dict(paper_id=pid,source=sk,label=s.get("label"),kind=s.get("kind"),decision=s.get("decision"),reason=s.get("reason"),
            page=source.get("page") if source else None,document=source.get("doc") if source else None,rows=0,status="excluded" if s.get("decision")=="exclude" else "pending")
        rows["source_coverage"].append(cov)
        ans=answers.get(i)
        if not ans or not source:continue
        cov.update(status=ans.get("outcome_status"),reading_issues=ans.get("issues"))
        for gi,g in enumerate(ans.get("groups") or []):
            exp=g.get("exp")
            if exp not in exps and isinstance(exp,str) and exp.startswith("pooled:") and g.get("aggregation"):
                exps[exp]=dict(id=exp,design="Published aggregate")
                rows["experiments"].append(dict(experiment_id=local(exp),paper_id=pid,site_name=exp[7:],
                    design_type="author-reported aggregate; overlaps constituent field experiments",experiment_notes=g.get("background")))
            if exp not in exps and len(exps)==1:exp=next(iter(exps))
            if exp not in exps:
                issues.append(dict(source=sk,group=gi,issue="unknown experiment; raw readings retained"));continue
            source_key=g.get("page_key")
            src=evidence.get(source_key) if source_key in [key,*(s.get("continuation_keys") or [])] else source
            if not src:src=source
            slots={};ambiguous=set()
            for vi,v in enumerate(g.get("cells") or []):
                if not isinstance(v,list) or len(v)!=9:
                    issues.append(dict(source=sk,group=gi,issue="invalid source cell",details=v));continue
                k,label,mean,err,etype,n,row,col,quote=v
                if not isinstance(k,str) or not finite(mean):continue
                aid=arm(exp,k,label)
                oid=local(slug("visual",sk,gi,vi,aid))
                if k in slots:ambiguous.add(k)
                flags=[]
                if not g.get("unit"):flags.append("unit_unconfirmed")
                if g.get("approximate"):flags.append("digitized_original_approximate")
                if not etype:etype="not_reported"
                if err is not None and (not finite(err) or err<0 or etype not in {"SD","SE","CI","unspecified"}):
                    flags.append("unresolved_dispersion");err=None
                if type(n)!=int or n<1:n=None
                dom=g.get("domain");metric=g.get("metric") or ""
                o=dict(arm_observation_id=oid,paper_id=pid,experiment_id=local(exp),arm_id=aid,outcome_id=dictionary_id(dom,metric),
                    outcome_domain=DOMAINS.get(dom,dom),outcome_metric=metric,outcome_name_reported=metric,crop_name=g.get("crop"),
                    season_label=g.get("period"),depth_basis=g.get("depth"),aggregation=g.get("aggregation"),background=g.get("background"),
                    unit_reported=g.get("unit"),mean_value=mean,uncertainty_value=err,uncertainty_type=etype,n=n,n_basis=quote if n else None,
                    source_scope=g.get("scope"),source_pdf_page=src["page"],source_document=src["path"],source_document_sha=src["sha"],
                    attachment_locator=src["locator"],table_figure_id=s.get("label"),row_context=row,column_context=col,
                    value_raw=quote,reported_arm=label,source_row_or_text=sk,source_flags=flags,axis=g.get("axis"),
                    data_location_type=s.get("kind"),human_verification_status="unreviewed")
                slots[k]=o;rows["arm_observations"].append(o);cov["rows"]+=1
            for link in g.get("pairs") or []:
                if not isinstance(link,list) or len(link)!=4:continue
                tr,ct,kind,reason=link
                if tr==ct or tr not in slots or ct not in slots or tr in ambiguous or ct in ambiguous or kind not in ("strict","conditional","package"):continue
                a,b=slots[tr],slots[ct]
                cid=local(slug("design",a["arm_id"],b["arm_id"],kind))
                if cid not in comps:
                    comps[cid]=dict(comparison_id=cid,paper_id=pid,experiment_id=local(exp),treatment_arm_id=a["arm_id"],
                      control_arm_id=b["arm_id"],contrast_type=kind,comparison_notes=reason,source_page=src["page"],source_quote=g.get("background"))
                    rows["comparisons"].append(comps[cid])
                pair_id=local(slug(a["arm_observation_id"],b["arm_observation_id"]))
                if pair_id in seen_pairs:continue
                seen_pairs.add(pair_id)
                pair=dict(observation_id=pair_id,paper_id=pid,experiment_id=local(exp),comparison_id=cid,
                    effect_cluster_id=local(exp),shared_control_id=b["arm_observation_id"],outcome_metric=a["outcome_metric"],
                    crop_name=a["crop_name"],season_label=a["season_label"],depth_basis=a["depth_basis"],unit_reported=a["unit_reported"],
                    flags=list(dict.fromkeys(a["source_flags"]+b["source_flags"])),source=sk,page=src["page"],contrast=kind,
                    source_file=src["path"],source_sha256=src["sha"],analysis_readiness="candidate_pending_source_review",
                    human_verification_status="unreviewed")
                for side,cell in (("treatment",a),("control",b)):
                    for suffix,field in (("arm_id","arm_id"),("arm_observation_id","arm_observation_id"),("mean","mean_value"),
                         ("uncertainty_value","uncertainty_value"),("uncertainty_type","uncertainty_type"),("n","n"),("label","reported_arm")):
                        pair[side+"_"+suffix]=cell[field]
                rows["pair_candidates"].append(pair)
                if a["source_scope"]=="target" and g.get("domain") in DOMAINS:rows["meta_review_queue"].append(dict(pair))
    for issue in issues:rows["review"].append(dict(paper_id=pid,issue="original_source_issue",details=issue))
    validate(rows)
    return rows

def run(ids,destination,cap):
    if destination.exists():raise FileExistsError(destination)
    papers={p["id"]:p for p in read_json(REPORT/"manifest.json")["papers"] if p["independent"]}
    if len(set(ids))!=len(ids) or not set(ids)<=papers.keys():raise ValueError("Unknown or duplicate paper")
    def one(pid):
        p=papers[pid];evidence,issues=collect(p)
        inv,answers=extract(p,evidence,issues,cap)
        return assemble(p,evidence,inv,answers,issues)
    destination.parent.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(dir=destination.parent));counts=dict.fromkeys(TABLES,0)
    columns={k:list(template(k) if k in CORE else template("observations") if k=="pair_candidates" else ["paper_id"]) for k in TABLES}
    try:
        from concurrent.futures import as_completed
        with ThreadPoolExecutor(max_workers=4) as pool:
            waiting=iter(ids);jobs={pool.submit(one,pid):pid for pid in [next(waiting,None) for _ in range(4)] if pid}
            while jobs:
                future=next(as_completed(jobs));pid=jobs.pop(future);tables=future.result()
                for k,rs in tables.items():
                    with (staging/(k+".jsonl")).open("a",encoding="utf-8") as tmp:
                        for r in rs:
                            columns[k].extend(f for f in r if f not in columns[k]);tmp.write(json.dumps(r,ensure_ascii=False,allow_nan=False)+"\n")
                            counts[k]+=1
                print("Visual source reads completed",pid,flush=True)
                nxt=next(waiting,None)
                if nxt:jobs[pool.submit(one,nxt)]=nxt
        import csv
        for k in TABLES:
            tmp=staging/(k+".jsonl")
            with (staging/(k+".csv")).open("w",encoding="utf-8-sig",newline="") as out:
                writer=csv.DictWriter(out,columns[k]);writer.writeheader()
                with tmp.open(encoding="utf-8") as source:
                    for line in source:writer.writerow({f:flat(v) for f,v in json.loads(line).items()})
            tmp.unlink()
        save(staging/"counts.json",counts);staging.rename(destination)
    finally:
        if staging.exists():shutil.rmtree(staging)

if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--ids",nargs="+",required=True);ap.add_argument("--out",type=Path,required=True)
    ap.add_argument("--cap-usd",type=float,default=40);args=ap.parse_args();run(args.ids,args.out,args.cap_usd)
