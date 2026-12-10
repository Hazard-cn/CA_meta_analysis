"""Publish only individually adjudicated pairs, retaining the original two observation IDs."""
from collections import Counter

from field_extract.export import write_table
from field_extract.library import digest,read_csv,read_json,save
from .blind_round import BASE


def collect():
    rows=[]
    for audit in sorted(BASE.glob("round*/adjudication/*.json")):
        decision=read_json(audit)
        confirmed=decision.get("verified_pairs",[])
        if not confirmed:continue
        folder=audit.parent.parent
        data=folder/"predictions"/audit.stem
        pairs={r["observation_id"]:r for r in read_csv(data/"pair_candidates.csv")}
        arms={r["arm_observation_id"]:r for r in read_csv(data/"arm_observations.csv")}
        comparisons={r["comparison_id"]:r for r in read_csv(data/"comparisons.csv")}
        for item in confirmed:
            pair=pairs[item["observation_id"]]
            if any(pair[k]!=item[k] for k in ("treatment_mean","control_mean","page","source_sha256","unit_reported","contrast")):
                raise ValueError("The published contrast and the signed source check differ")
            comp=comparisons[pair["comparison_id"]]
            row=dict(round=folder.name,paper_id=audit.stem,pair_id=pair["observation_id"],
                experiment_id=pair["experiment_id"],comparison_id=pair["comparison_id"],outcome=pair["outcome_metric"],
                unit=pair["unit_reported"],crop=pair["crop_name"],period=pair["season_label"],depth=pair["depth_basis"],
                reviewed_contrast=pair["contrast"],management_note=comp["comparison_notes"],
                shared_control_id=pair["shared_control_id"],effect_cluster_id=pair["effect_cluster_id"],
                original_file=pair["source_file"],original_sha256=pair["source_sha256"],physical_page=pair["page"],
                adjudication=str(audit),adjudication_sha=digest(audit.read_bytes()))
            for side in ("treatment","control"):
                arm=arms[pair[side+"_arm_observation_id"]]
                if arm["arm_id"]!=pair[side+"_arm_id"] or arm["mean_value"]!=pair[side+"_mean"]:
                    raise ValueError("Broken observation binding")
                for key in ("arm_observation_id","reported_arm","mean_value","uncertainty_type","uncertainty_value",
                            "n","n_basis","aggregation","background","table_figure_id","row_context","column_context"):
                    row[side+"_"+key]=arm[key]
                if "verified_independent_n" in item:
                    n=item["verified_independent_n"].get(side)
                    reason=item.get("verified_n_basis")
                    if type(n) is not int or n<1 or not reason:raise ValueError("Unsubstantiated source n correction")
                    row[side+"_n_before_review"]=row[side+"_n"]
                    row[side+"_n"]=str(n)
                    row[side+"_n_basis"]=reason
            row["family_overlap_note"]=item.get("family_overlap_note","")
            row["both_arm_errors_and_n"]=all(row[side+"_uncertainty_type"] in ("SD","SE") and
                row[side+"_uncertainty_value"]!="" and row[side+"_n"] not in ("","0","1") for side in ("treatment","control"))
            rows.append(row)
    keys=[(r["original_sha256"],r["pair_id"]) for r in rows]
    if len(set(keys))!=len(keys):raise ValueError("A source-confirmed pair was included twice")
    write_table(BASE/"逐对原文核准的Meta输入.csv",rows,["paper_id","pair_id"])
    save(BASE/"逐对原文核准的Meta输入摘要.json",dict(逐对确认=len(rows),论文=len({r["paper_id"] for r in rows}),
        每篇=dict(Counter(r["paper_id"] for r in rows)),两臂都有SD或SE及独立n=sum(r["both_arm_errors_and_n"] for r in rows),
        说明="仅纳入裁定记录明确列出的两臂。比较定义、同源土层、边际均值和共享对照须按分析问题处理。未运行效应估计。"))


if __name__=="__main__":collect()
