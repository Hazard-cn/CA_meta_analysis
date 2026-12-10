"""Assemble v1.7 tables and traceable paired inputs. No effect estimation."""
import argparse
import csv
import io
import json
import math
import re
import shutil
import tempfile
import unicodedata
from collections import defaultdict
from pathlib import Path

from .library import BOOK, REPORT, atomic, digest, read_json, save
from .plan import sources
from .supplements import source_units

CORE=("papers","experiments","treatment_arms","arm_observations","comparisons")
DOMAINS={"Yield":"food_production","SOC":"soil_carbon","MBC":"soil_biology","SWC":"water",
         "CO2":"greenhouse_gas","Cost":"economics_energy","NUE":"nutrients","WUE":"water","Runoff":"runoff"}


def flat(v):
    if v is None:return ""
    return json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else str(v)


def slug(*parts):
    return digest(json.dumps(parts,ensure_ascii=False,separators=(",",":")).encode())[:18]


def numeric(v):
    return type(v) in {float,int} and math.isfinite(v)


def tokens(s):
    clean=flat(s).replace("−","-").replace("–","-").replace(r"\pm","±")
    return [float(x.replace(",","")) for x in re.findall(r"(?<![\d.])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|(?<!\d)[+-]?\.\d+",clean)]


def quote_text(s):
    text=unicodedata.normalize("NFKC",flat(s)).casefold()
    return re.sub(r"\s+","",text)


def actual_prose_page(raw,pages,page):
    target=quote_text(raw)
    if len(target)<10 or not re.search(r"[a-z]",target):return page
    hits=[i for i,t in enumerate(pages,1) if target in quote_text(t)]
    return hits[0] if len(hits)==1 else page


def write_table(path,rows,header=()):
    columns=list(header)
    for row in rows:
        columns.extend(k for k in row if k not in columns)
    buf=io.StringIO(newline="")
    writer=csv.DictWriter(buf,columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({k:flat(v) for k,v in row.items()})
    atomic(path,buf.getvalue().encode("utf-8-sig"))


def template(table):
    with (BOOK/(table+".csv")).open(encoding="utf-8-sig",newline="") as handle:
        return next(csv.reader(handle))


def corrected_contrast(c,tr,ct):
    if c.get("kind")!="strict":return c
    fields=[k for k in ("fertilizer","irrigation","cultivar","weed_control","establishment")
            if tr.get(k) and ct.get(k) and flat(tr[k]).casefold()!=flat(ct[k]).casefold()]
    if not fields:return c
    return dict(c,kind="conditional",first_kind=c["kind"],check_fields=fields)


def dictionary_id(domain,metric):
    # Keep auxiliary ontology entries distinct from the nine target outcomes.
    if re.search(r"regression|intercept|fitted|predicted|simulated",metric,re.I):return ""
    if re.search(r"above.?ground biomass|above.?ground dry matter",metric,re.I):return "FP03"
    if re.search(r"equivalent yield|system equivalent",metric,re.I):return "FP08"
    if re.search(r"infiltrat",metric,re.I):return "WT03" if "rate" in metric.lower() else ""
    if re.search(r"sequestration rate",metric,re.I):return "SC03"
    if re.search(r"bulk density",metric,re.I):return "SP01"
    if domain=="Yield" and re.search(r"straw|stover|biomass|harvest index|dry matter|grain weight|component",metric,re.I):return ""
    if domain=="MBC" and (not re.search(r"microbial biomass (?:carbon|c\b)|\bMBC\b",metric,re.I)
        or re.search(r"relative to|ratio|quotient|per unit|% of|MBC\s*/|as a (?:fraction|percentage)",metric,re.I)):return ""
    lookup={"Yield":"FP01","MBC":"SB01","CO2":"GH03","Cost":"EC04","NUE":"NT06","WUE":"WT06"}
    if domain=="SOC":
        if re.search(r"aggre|fraction|particul|dissolved|labile|sequest|rate|change|inorganic|\bSOM\b",metric,re.I):return ""
        if "stock" in metric.lower():return "SC02"
        if "concentration" in metric.lower():return "SC01"
        return ""
    if domain=="SWC":return "WT02" if "storage" in metric.lower() else "WT01"
    return lookup.get(domain,"")


def bind(group,value,source,table,pages):
    arm,label,row,col,ri,ci,mean,error,raw=value
    issues=[]
    page=group.get("page")
    real_page=type(page)==int and 1<=page<=len(pages)
    if not real_page:issues.append("invalid_page")
    if not numeric(mean):issues.append("missing_mean")
    if table and source.get("kind")=="table":
        grid=table.get("grid",[])
        if not real_page or page!=table["page"]:issues.append("wrong_table_page")
        if type(ri)==int and type(ci)==int and 0<ri<=len(grid) and 0<ci<=len(grid[ri-1]):
            cell=grid[ri-1][ci-1]
            data=tokens(cell)
            if not data or data[0]!=mean:issues.append("mean_not_in_cited_cell")
            if error is not None and (not numeric(error) or error<0 or error not in data[1:]):
                issues.append("error_not_bound_to_cited_cell")
            return cell,issues
        issues.append("unbound_table_cell")
    elif source.get("kind") in {"prose","text"} and real_page:
        # A page number alone is insufficient to bind a prose value.
        if not raw or quote_text(raw) not in quote_text(pages[page-1]):
            issues.append("prose_quote_unconfirmed")
        if mean not in tokens(raw):issues.append("mean_not_in_quote")
    else:
        issues.append("visual_reading_needs_review")
    return raw,issues


def resolve_table_row(v,table):
    """Correct a row offset only when the printed cell and both axes identify one cell."""
    if not table or len(v)!=9 or type(v[5])!=int or not isinstance(v[8],str):
        return v
    grid=table.get("grid",[])
    ri,ci=v[4:6]
    if ci<1 or type(ri)!=int:
        return v
    raw=quote_text(v[8])
    if not raw or not numeric(v[6]) or not tokens(raw) or tokens(raw)[0]!=v[6]:
        return v
    heads={quote_text(r[ci-1]) for r in grid[:4] if ci<=len(r)}
    if not quote_text(v[3]) or quote_text(v[3]) not in heads:
        return v
    matches=[i for i,r in enumerate(grid,1) if ci<=len(r) and quote_text(r[ci-1])==raw
             and quote_text(v[2]) in {quote_text(label) for label in r[:ci-1] if label}]
    if len(matches)!=1 or matches[0]==ri:return v
    return [*v[:4],matches[0],*v[5:]]



def paired_row(pid,key,cid,a,b,kind,families):
    flags=list(dict.fromkeys(a["source_flags"]+b["source_flags"]))
    if a["source_scope"]!="target" or b["source_scope"]!="target":flags.append("outside_primary_scope")
    if kind!="strict":flags.append("management_"+str(kind))
    if families:flags.append("series_overlap_needs_adjudication")
    if quote_text(a.get("row_context"))==quote_text(b.get("row_context")) and re.fullmatch(
        r"irrigation(?: level)?|date of sowing|sowing date|cultivar|planting date|year|irrigation marginal",
        flat(a.get("row_context")).strip(),re.I):
        flags.append("non_CA_factor_only")
    return dict(observation_id=pid+"/"+slug(a["arm_observation_id"],b["arm_observation_id"]),
                    paper_id=pid,experiment_id=a["experiment_id"],comparison_id=cid,
                    treatment_arm_id=a["arm_id"],control_arm_id=b["arm_id"],
                    treatment_arm_observation_id=a["arm_observation_id"],control_arm_observation_id=b["arm_observation_id"],
                    effect_cluster_id=a["experiment_id"],shared_control_id=b["arm_observation_id"],
                    outcome_metric=a["outcome_metric"],crop_name=a["crop_name"],season_label=a["season_label"],
                    depth_basis=a["depth_basis"],unit_reported=a["unit_reported"],treatment_mean=a["mean_value"],
                    control_mean=b["mean_value"],treatment_uncertainty_value=a["uncertainty_value"],
                    control_uncertainty_value=b["uncertainty_value"],treatment_uncertainty_type=a["uncertainty_type"],
                    control_uncertainty_type=b["uncertainty_type"],treatment_n=a["n"],control_n=b["n"],
                    flags=flags,source=key,page=a["source_pdf_page"],contrast=kind,
                    analysis_readiness="candidate_pending_source_review",human_verification_status="unreviewed")


def compile_paper(p,out):
    pid=p["id"];base=REPORT/"papers"/pid
    plan=read_json(base/"inventory.json")
    pages,tables=sources(p)
    if plan["pdf_sha256"]!=p["sha"]:raise ValueError("Stale design "+pid)
    local=lambda k:pid+"/"+str(k)
    paper=plan.get("paper",{})
    out["papers"].append(dict(paper_id=pid,doi=p["doi"],title=p["title"],authors=paper.get("authors"),
        publication_year=paper.get("year"),journal_source=paper.get("journal"),full_text_file=p["pdf"],
        source_pdf_sha256=p["sha"],related_paper_ids=p["families"],supplement_status="registered: "+str(len(p["si"])),
        human_verification_status="unreviewed",extraction_completeness="see source_coverage"))
    exps={e["id"]:e for e in plan["experiments"]}
    if len(exps)!=len(plan["experiments"]):raise ValueError("duplicate experiment ID")
    for k,e in exps.items():
        out["experiments"].append(dict(experiment_id=local(k),paper_id=pid,site_name=e.get("site_name"),
             country=e.get("country"),design_type=e.get("design_type"),experimental_unit=e.get("experimental_unit"),
             start_year=e.get("start_year"),end_year=e.get("end_year"),source_pdf_pages=e.get("page"),
             source_replicates_claim=e.get("replicates"),experiment_notes=e.get("replication_quote"),
             possible_series=p["families"]))
    arms={a["id"]:a for a in plan["arms"]}
    if len(arms)!=len(plan["arms"]):raise ValueError("duplicate arm ID")
    def add_arm(k,a):
        if a.get("exp") not in exps:raise ValueError("Unknown experiment for "+k)
        out["treatment_arms"].append(dict(arm_id=local(k),experiment_id=local(a["exp"]),paper_id=pid,
            arm_label_reported=a.get("label"),tillage_name_reported=a.get("tillage"),residue_management=a.get("residue"),
            crop_sequence=a.get("rotation"),n_fertilizer_reported=a.get("fertilizer"),irrigation_reported=a.get("irrigation"),
            herbicide_regime=a.get("weed_control"),crop_establishment_method=a.get("establishment"),
            arm_notes=a.get("quote"),arm_estimand=a.get("scope"),source_page=a.get("page")))
    for k,a in arms.items():add_arm(k,a)
    contrasts={}
    for c in plan["contrasts"]:
        tr,ct=c.get("tr"),c.get("ct")
        if tr not in arms or ct not in arms or tr==ct or arms[tr]["exp"]!=arms[ct]["exp"]:
            out["review"].append(dict(paper_id=pid,issue="invalid_or_cross_experiment_contrast",details=c))
            continue
        if (tr,ct) in contrasts:raise ValueError("duplicate design contrast")
        c=corrected_contrast(c,arms[tr],arms[ct])
        contrasts[tr,ct]=c
        out["comparisons"].append(dict(comparison_id=local(slug(tr,ct)),paper_id=pid,experiment_id=local(arms[tr]["exp"]),
            treatment_arm_id=local(tr),control_arm_id=local(ct),contrast_type=c.get("kind"),components_changed=c.get("differences"),
            comparison_notes=c.get("justification"),source_page=c.get("page"),source_quote=c.get("quote"),
            first_kind=c.get("first_kind"),fields_to_verify=c.get("check_fields")))
    for src in read_json(base/"source_census.json"):
        key=src["key"];path=base/"read"/(key+".json")
        coverage=dict(paper_id=pid,source=key,page=src["page"],label=src.get("label"),kind=src.get("kind"),
                      decision=src["action"],reason=src.get("reason"),rows=0)
        out["source_coverage"].append(coverage)
        if not path.is_file():
            coverage["status"]="excluded" if src["action"]=="exclude" else "pending"
            continue
        data=read_json(path)
        if data.get("status")!="read":
            coverage["status"]="review";continue
        if data["source"]!=src or data["source_pdf_sha256"]!=p["sha"]:
            raise ValueError("Changed source "+key)
        if data.get("ocr_sha")!=tables.get(key,{}).get("sha"):
            raise ValueError("Changed OCR grid "+key)
        if data.get("design_sha") and data["design_sha"]!=digest((base/"inventory.json").read_bytes()):
            raise ValueError("Changed design for source "+key)
        result=data["result"]
        issues_text=" ".join(flat(i) for i in result.get("issues",[]) or [])
        unresolved_axis=bool(re.search(r"(?:column.to.arm|arm.to.column|column order|column headers?|series assignment|legend binding).{0,140}(?:infer(?:red)?|unverified|must be verified|assum(?:ed|ption)|not printed|not visible)",issues_text,re.I))
        coverage["status"]="read";coverage["reading_issues"]=result.get("issues")
        if not result["groups"] and src["action"] in {"extract","unresolved","inspect"}:
            coverage["status"]="no_values_check_source"
        if result.get("pending_row_ranges"):
            coverage.update(status="partial",pending_row_ranges=result["pending_row_ranges"])
        slots={}
        for gi,g in enumerate(result["groups"]):
            group_obs=defaultdict(list)
            for vi,v in enumerate(g.get("values",[])):
                if not isinstance(v,list) or len(v)!=9:
                    out["review"].append(dict(paper_id=pid,source=key,issue="bad_value_shape",details=v));continue
                source_table=tables.get(key)
                original_row=v[4]
                v=resolve_table_row(v,source_table)
                aid,label,row,col,ri,ci,mean,err,raw=v
                proof_pages=pages
                if src.get("document_sha"):
                    proof_pages=[""]*max(1,src["page"])
                    proof_pages[-1]=source_table["text"]
                actual=g.get("page")
                if src.get("kind") in {"text","prose"}:
                    actual=actual_prose_page(raw,proof_pages,actual)
                cell,flags=bind(dict(g,page=actual),v,src,source_table,proof_pages)
                if unresolved_axis:flags.append("source_axis_unverified")
                if aid not in arms:
                    possible=[k for k in exps if re.match(r"^new:"+re.escape(k)+r"(?:[\W_]|$)",flat(aid))]
                    if len(possible)!=1:
                        out["review"].append(dict(paper_id=pid,source=key,issue="unknown_arm",details=v));continue
                    arms[aid]=dict(exp=possible[0],label=label,scope="unreviewed source-level arm",page=g.get("page"))
                    add_arm(aid,arms[aid])
                exp=arms[aid]["exp"];domain=g.get("domain");metric=flat(g.get("metric"))
                unit=flat(g.get("unit"))
                if re.search(r"impli|infer|assum|unclear|not (?:printed|report|stat)|unknown",unit,re.I):
                    flags.append("unit_unconfirmed");unit=""
                if not unit and "unit_unconfirmed" not in flags:flags.append("unit_unconfirmed")
                if domain=="SOC" and "concentration" in metric.lower() and re.search(r"(?:ha|m)\s*[-−]\s*[12]|/(?:ha|m2)\b",unit,re.I):
                    flags.append("metric_unit_conflict")
                if domain=="Yield" and re.search(r"equivalent|system yield|system grain|system total|rice.wheat system",metric+" "+flat(g.get("crop")),re.I):
                    flags.append("system_yield_separate")
                if domain=="CO2" and re.search(r"incubat|laboratory",flat(g),re.I):
                    flags.append("field_flux_unconfirmed")
                bounds=re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[-–−]\s*(\d+(?:\.\d+)?)\s*(cm|mm|m)\s*",flat(g.get("depth")),re.I)
                factor={"cm":1,"mm":.1,"m":100}[bounds[3].lower()] if bounds else 1
                year=g.get("period")
                year=int(year) if re.fullmatch(r"(?:19|20)\d{2}",flat(year)) else None
                n=g.get("n")
                if type(n)!=int or n<1 or not g.get("n_basis"):n=None
                oid=local(slug(key,gi,vi,aid,ri,ci))
                obs=dict(arm_observation_id=oid,paper_id=pid,experiment_id=local(exp),arm_id=local(aid),
                     outcome_id=dictionary_id(domain,metric),outcome_domain=DOMAINS.get(domain,domain),
                     outcome_metric=metric,outcome_name_reported=g.get("reported"),crop_name=g.get("crop"),
                     measurement_year=year,season_label=g.get("period"),depth_basis=g.get("depth"),
                     soil_depth_top_cm=float(bounds[1])*factor if bounds else None,
                     soil_depth_bottom_cm=float(bounds[2])*factor if bounds else None,measurement_method=g.get("method"),
                     unit_reported=unit,mean_value=mean,uncertainty_value=err,uncertainty_type=g.get("error_type"),
                     n=n,data_location_type=src.get("kind"),source_pdf_page=(
                         source_table["physical_page"] if src.get("document_sha") else actual),
                     source_document=src.get("document",p["pdf"]),source_document_sha=src.get("document_sha",p["sha"]),
                     attachment_locator=src.get("locator"),table_figure_id=src.get("label"),
                     source_row_or_text=key,value_raw=cell,row_context=row,column_context=col,ocr_row=ri,ocr_column=ci,
                     original_ocr_row=original_row if original_row!=ri else None,
                     reported_arm=label,aggregation=g.get("aggregation"),background=g.get("background"),
                     source_scope=g.get("scope"),error_basis=g.get("error_basis"),n_basis=g.get("n_basis"),
                     raw_model_unit=g.get("unit"),source_flags=flags,human_verification_status="unreviewed")
                slots[f"{gi}.{vi}"]=obs
                out["arm_observations"].append(obs);coverage["rows"]+=1;group_obs[aid].append(obs)
            for (tr,ct),c in contrasts.items():
                if tr not in group_obs or ct not in group_obs:continue
                if len(group_obs[tr])!=1 or len(group_obs[ct])!=1:
                    out["review"].append(dict(paper_id=pid,source=key,issue="ambiguous_same_arm_in_stratum",details=[gi,tr,ct]));continue
                a,b=group_obs[tr][0],group_obs[ct][0]
                out["pair_candidates"].append(paired_row(pid,key,local(slug(tr,ct)),a,b,c["kind"],p["families"]))
        links=base/"link_reviews"/(key+".json")
        if links.exists():
            reviewed=read_json(links)
            if reviewed["read_sha256"]!=digest(path.read_bytes()):
                out["review"].append(dict(paper_id=pid,source=key,issue="stale_link_review"));continue
            present={x["observation_id"] for x in out["pair_candidates"] if x["paper_id"]==pid}
            known_comparisons={r["comparison_id"] for r in out["comparisons"] if r["paper_id"]==pid}
            for link in reviewed["result"].get("pairs",[]):
                a,b=slots.get(str(link.get("tr"))),slots.get(str(link.get("ct")))
                if not a or not b or a["experiment_id"]!=b["experiment_id"] or a["arm_id"]==b["arm_id"]:continue
                if not any("/new:" in r["arm_id"] for r in [a,b]):continue
                if any(a[f]!=b[f] for f in ("outcome_domain","unit_reported","depth_basis","crop_name","season_label","aggregation")):continue
                if link.get("kind") not in {"strict","conditional","package"}:continue
                cid=local(slug(a["arm_id"],b["arm_id"],"source_review"))
                candidate=paired_row(pid,key,cid,a,b,link["kind"],p["families"])
                if candidate["observation_id"] in present:continue
                candidate["flags"].append("marginal_binding_needs_source_review")
                present.add(candidate["observation_id"])
                if cid not in known_comparisons:
                    out["comparisons"].append(dict(paper_id=pid,experiment_id=a["experiment_id"],comparison_id=cid,
                         treatment_arm_id=a["arm_id"],control_arm_id=b["arm_id"],contrast_type=link["kind"],
                         comparison_notes=link.get("reason"),source_page=link.get("page"),source_quote=link.get("quote")))
                    known_comparisons.add(cid)
                out["pair_candidates"].append(candidate)
    add_figure_points(p,base,out,arms,contrasts)
    flag_repeated_observations(out)
    for si in p["si"]:
        units,issues=source_units(si)
        out["source_coverage"].append(dict(paper_id=pid,source=si["path"],kind="supplement",
                         status="partial_or_pending" if issues or not units else "indexed_see_parts",
                         sha=si["sha"],reason=issues or "See individual supplement units",rows=0))


def add_figure_points(p,base,out,arms,contrasts):
    """Export cached GPT coordinates with their own provenance and a review gate."""
    pid=p["id"]
    census={s["key"]:s for s in read_json(base/"source_census.json")}
    for path in sorted((base/"digitized_gpt").glob("*.json")):
        result=read_json(path)
        src=census.get(path.stem)
        if not src or result["source"]!=src or result["pdf_sha256"]!=p["sha"]:
            raise ValueError("Digitization source mismatch: "+str(path))
        key=path.stem
        count=0
        for crop in result["reads"]:
            for j,panel in enumerate(crop["panels"]):
                r=panel["read"]
                grouped=defaultdict(lambda:defaultdict(list))
                for i,point in enumerate(panel["computed_points"]):
                    arm=point["arm"]
                    if arm not in arms or not numeric(point["mean"]):
                        out["review"].append(dict(paper_id=pid,source=key,issue="unbound_figure_point",details=point))
                        continue
                    exp=pid+"/"+arms[arm]["exp"]
                    oid=pid+"/"+slug("figure",key,crop["crop_sha256"],j,i,arm)
                    obs=dict(arm_observation_id=oid,paper_id=pid,experiment_id=exp,arm_id=pid+"/"+arm,
                         outcome_id=dictionary_id(r["domain"],r["metric"]),outcome_domain=DOMAINS.get(r["domain"],r["domain"]),
                         outcome_metric=r["metric"],unit_reported=r["unit"],crop_name=point["crop"],
                         depth_basis=point["depth"],season_label=point["period"],mean_value=point["mean"],
                         uncertainty_type=r.get("error_type"),uncertainty_value=point.get("error"),n=None,
                         source_pdf_page=src["page"],source_document=p["pdf"],source_document_sha=p["sha"],
                         data_location_type="digitized_figure",table_figure_id=src.get("label"),source_row_or_text=key,
                         panel_label=r["label"],reported_arm=point["legend"],crop_sha256=crop["crop_sha256"],
                         axis=r["axis"],calibration=r["calibration"],coordinate=point["center"],error_coordinate=point["error_end"],
                         figure_receipt=str(path),source_scope=r.get("scope"),source_flags=["approximate_figure_needs_review"],
                         human_verification_status="unreviewed")
                    out["arm_observations"].append(obs)
                    grouped[(exp,point["crop"],point["depth"],point["period"])][arm].append(obs)
                    count+=1
                for strata in grouped.values():
                    for (tr,ct),c in contrasts.items():
                        if len(strata.get(tr,[]))==len(strata.get(ct,[]))==1:
                            out["pair_candidates"].append(paired_row(pid,key,pid+"/"+slug(tr,ct),strata[tr][0],
                                                      strata[ct][0],c["kind"],p["families"]))
        out["source_coverage"].append(dict(paper_id=pid,source=key,page=src["page"],kind="digitized_figure",
            status="digitized_needs_review" if len(result["reads"])==result["expected_crops"] else "partial",
            rows=count,sha=digest(path.read_bytes()),reason="Uncertainty bars and points require independent verification"))


def flag_repeated_observations(out):
    groups=defaultdict(list)
    for r in out["arm_observations"]:
        # Identical means can occur independently. Flag for inspection, retain both source records.
        if not r.get("outcome_id") or not numeric(r.get("mean_value")):continue
        groups[tuple(quote_text(r.get(k)) for k in ("arm_id","outcome_id","crop_name","unit_reported",
                                                      "mean_value","depth_basis"))].append(r)
    ids=set()
    for group in groups.values():
        if len({r["source_row_or_text"] for r in group})>1:
            for r in group:
                r["source_flags"].append("possible_repeated_source")
                ids.add(r["arm_observation_id"])
    for r in out["pair_candidates"]:
        if ids.intersection((r["treatment_arm_observation_id"],r["control_arm_observation_id"])):
            r["flags"].append("possible_repeated_source")


def validate(rows):
    ids={}
    for name,field in zip((*CORE,"pair_candidates"),("paper_id","experiment_id","arm_id","arm_observation_id","comparison_id","observation_id")):
        keys=[r[field] for r in rows[name]]
        if len(set(keys))!=len(keys) or not all(keys):raise ValueError("Invalid primary key in "+name)
        ids[name]=set(keys)
    for table in ("experiments","treatment_arms","arm_observations","comparisons","pair_candidates"):
        for row in rows[table]:
            for target,fields in (("papers",["paper_id"]),("experiments",["experiment_id"]),
                                  ("treatment_arms",["arm_id","treatment_arm_id","control_arm_id"]),
                                  ("arm_observations",["treatment_arm_observation_id","control_arm_observation_id"]),
                                  ("comparisons",["comparison_id"])):
                if any(row[f] not in ids[target] for f in fields if f in row):
                    raise ValueError("Broken reference in "+table+" to "+target)
    obs={r["arm_observation_id"]:r for r in rows["arm_observations"]}
    contrasts={r["comparison_id"]:r for r in rows["comparisons"]}
    for r in rows["pair_candidates"]:
        c=contrasts[r["comparison_id"]]
        for side in ("treatment","control"):
            arm=side+"_arm_id"
            a=obs[r[side+"_arm_observation_id"]]
            if a["arm_id"]!=r[arm] or c[arm]!=r[arm] or a["experiment_id"]!=r["experiment_id"]:
                raise ValueError("Inconsistent paired arms")


def export(ids,destination):
    if destination.exists():raise FileExistsError("Choose a fresh export directory")
    docs=read_json(REPORT/"manifest.json")
    lookup={p["id"]:p for p in docs["papers"] if p["independent"]}
    if len(ids)!=len(set(ids)):raise ValueError("Repeated paper IDs")
    tables=(*CORE,"pair_candidates","meta_review_queue","review","source_coverage")
    counts=dict.fromkeys(tables,0)
    columns={k:list(template(k) if k in CORE else template("observations") if k=="pair_candidates" else ["paper_id"]) for k in tables}
    destination.parent.mkdir(parents=True,exist_ok=True)
    staging=Path(tempfile.mkdtemp(dir=destination.parent))
    try:
        for pid in ids:
            rows={k:[] for k in tables}
            compile_paper(lookup[pid],rows)
            validate(rows)
            arm_values={r["arm_observation_id"]:r for r in rows["arm_observations"]}
            for pair in rows["pair_candidates"]:
                if pair["contrast"] not in {"strict","conditional","package"}:continue
                if {"outside_primary_scope","non_CA_factor_only"}.intersection(pair["flags"]):continue
                a=arm_values[pair["treatment_arm_observation_id"]]
                b=arm_values[pair["control_arm_observation_id"]]
                blocked={"mean_not_in_cited_cell","unbound_table_cell","metric_unit_conflict","missing_mean",
                         "system_yield_separate","wrong_table_page","prose_quote_unconfirmed","invalid_page",
                         "field_flux_unconfirmed","mean_not_in_quote","visual_reading_needs_review","source_axis_unverified"}
                if blocked.intersection(pair["flags"]):continue
                targets={"FP01","SC01","SC02","SB01","GH03","WT01","WT02","EC04","NT06","WT06"}
                runoff=a.get("outcome_domain")=="runoff" and re.search(r"runoff",a["outcome_metric"],re.I) and not re.search(
                    r"sediment|loss of|simulat|predict|nutrient",a["outcome_metric"],re.I)
                if a.get("outcome_id") not in targets and not runoff:continue
                rows["meta_review_queue"].append(dict(pair,source_file=a["source_document"],
                    source_sha256=a["source_document_sha"],treatment_label=a["reported_arm"],control_label=b["reported_arm"],
                    treatment_locator=[a.get("table_figure_id"),a.get("source_pdf_page"),a.get("ocr_row"),a.get("ocr_column"),a.get("row_context"),a.get("panel_label")],
                    control_locator=[b.get("table_figure_id"),b.get("source_pdf_page"),b.get("ocr_row"),b.get("ocr_column"),b.get("row_context"),b.get("panel_label")],
                    source_review_decision="",reviewed_contrast="",reviewed_unit="",review_note=""))
            for k,r in rows.items():
                counts[k]+=len(r)
                with (staging/(k+".jsonl")).open("a",encoding="utf-8") as tmp:
                    for item in r:
                        columns[k].extend(f for f in item if f not in columns[k])
                        tmp.write(json.dumps(item,ensure_ascii=False,allow_nan=False)+"\n")
        for k in tables:
            path=staging/(k+".jsonl")
            with (staging/(k+".csv")).open("w",encoding="utf-8-sig",newline="") as handle:
                writer=csv.DictWriter(handle,columns[k]);writer.writeheader()
                if path.exists():
                    with path.open(encoding="utf-8") as tmp:
                        for line in tmp:
                            writer.writerow({f:flat(v) for f,v in json.loads(line).items()})
            path.unlink(missing_ok=True)
        save(staging/"counts.json",counts)
        staging.rename(destination)
    finally:
        if staging.exists():shutil.rmtree(staging)
    return counts


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--ids",nargs="+");parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args();print(export(args.ids or read_json(REPORT/"manifest.json")["pilot"],args.out))
