"""Build a read-only, scope-labelled calibration index from previous original-source reviews."""
import math
import json
import re
import statistics
import unicodedata
from collections import Counter,defaultdict
from pathlib import Path

from field_extract.export import write_table
from field_extract.library import ROOT,digest,read_csv,read_json,save
from .blind_round import BASE,BOOK

OLD=Path("D:/CA_meta_analysis/reports/papers1_15_codex_three_version_report_20261028/evidence")
REVISED=Path("D:/CA_meta_analysis/reports/v282_automation_review_20261029")
HYBRID=ROOT/"reports/hybrid50_meta_core_v1_20261123"
FIFTEEN=ROOT/"reports/paired15_struct_20261207"
TWENTY=ROOT/"reports/blind_series20_20261206"
OUT=BASE/"历史数量参照"
LABELS={"FP01":"籽粒产量","SC01":"SOC浓度","SC02":"SOC储量","SB01":"微生物量碳","GH03":"土壤CO2",
        "WT01":"土壤含水量","WT02":"土壤贮水量","EC04":"总成本","NT06":"氮利用效率","WT06":"水利用效率","WT07":"径流"}


def title_key(value):
    s=re.sub(r"^\s*(?:19|20)\d\d\s+","",str(value))
    return "".join(c for c in unicodedata.normalize("NFKC",s).casefold() if c.isalnum())


def numeric_mean(value):
    try:
        return math.isfinite(float(value))
    except (ValueError,TypeError):
        return False


def check_reviewed_cells(ref_path,previous):
    references=read_csv(ref_path)
    mappings={c["id"]:c for c in read_json(OLD/"source_cells.json")}
    original_pdfs=read_json(OLD/"pdf_paths.json")
    fields=("paper_id","experiment_id","arm_id","source_pdf_page","table_figure_id","source_row_or_text",
            "row_context","column_context","outcome_name_reported","crop_name","season_label",
            "measurement_year","depth_basis","unit_reported")
    results=[]
    for pid in sorted({r["paper_id"] for r in references}):
        old_rows={r["arm_observation_id"]:r for r in previous[pid]["arm_observations"]}
        folder=REVISED/"revised_papers"/pid
        current={r["arm_observation_id"]:r for r in read_csv(folder/"arm_observations.csv")}
        source_sha=read_csv(folder/"papers.csv")[0]["source_pdf_sha256"]
        if source_sha!=digest(Path(original_pdfs[pid]).read_bytes()):
            raise ValueError("The earlier and revised papers have different source files: "+pid)
        for ref in (r for r in references if r["paper_id"]==pid):
            mapping=mappings[pid+"|"+ref["reference_id"]]["new"]
            key=mapping.get("id")
            old,now=old_rows.get(key),current.get(key)
            changed=[]
            if not mapping["present"] or not old or not now:
                status="既有原页映射无独立核心行，或另表保留"
            else:
                changed=[k for k in fields if str(old.get(k) or "").strip()!=str(now.get(k) or "").strip()]
                if changed:status="来源位置、处理背景或单位有变，待重核"
                elif not numeric_mean(now["mean_value"]) or float(now["mean_value"])!=float(ref["value_reported"]):
                    status="同位置的数值不同"
                else:status="原页映射和单位沿用，均值相符"
            results.append(dict(原文格=ref["reference_id"],论文=pid,物理页=ref["source_pdf_page"],表图=ref["table_figure_id"],
                处理=ref["arm_or_scope_label"],指标=ref["outcome_reported"],层次=ref["season_label"],原文数值=ref["value_reported"],
                原单位=ref["unit_reported"],现观测ID=key,现值=now["mean_value"] if now else None,现单位=now["unit_reported"] if now else None,
                核对=status,变更字段=changed,原读数图=ref["evidence_image"],原读数图指纹=ref["evidence_image_sha256"],原文指纹=source_sha))
    write_table(OUT/"前五篇435格与v282逐格对照.csv",results)
    return dict(Counter(r["核对"] for r in results))


def build():
    OUT.mkdir(parents=True,exist_ok=True)
    catalog=read_json(BOOK)["papers"]
    docs=read_json(OLD/"datasets.json");papers=read_json(OLD/"report_data.json")["papers"]
    pdfs=read_json(OLD/"pdf_paths.json");historical=[];crosswalk={}
    ref5=ROOT/"data/curated/first5_v280_comparison_source_reference_20261028/source_reference.csv"
    first5_bindings=check_reviewed_cells(ref5,docs["new"])
    ref4=ROOT/"data/curated/cross_review_source_reference_20261019"
    checks=defaultdict(list)
    for path in [ref5,*sorted(ref4.glob("*.csv"))]:
        by=Counter(r["paper_id"] for r in read_csv(path))
        for pid,num in by.items():checks[pid].append((str(path),num))
    for article in papers:
        pid=article["paper"];source=Path(pdfs[pid])
        sha=digest(source.read_bytes())
        dois={r["doi"].strip().casefold() for dataset in docs.values() for r in dataset[pid].get("papers",[]) if r.get("doi")}
        matches=[p for p in catalog if p["sha"]==sha or (p["doi"] and p["doi"].casefold() in dois) or
                 title_key(p["title"])==title_key(article["title"])]
        for m in matches:crosswalk[m["id"]]=dict(source=pid,relation="same publication by DOI, normalized title or SHA")
        obs=docs["corrected"][pid]["arm_observations"]
        tagged=Counter(r.get("outcome_id") for r in obs if r.get("outcome_id") in LABELS and
                       numeric_mean(r.get("mean_value")))
        later=Counter(r.get("outcome_id") for r in docs["new"][pid]["arm_observations"]
                      if r.get("outcome_id") in LABELS and numeric_mean(r.get("mean_value")))
        hist={"旧编号":pid,"现主文编号":"、".join(p["id"] for p in matches),"题名":article["title"],"原文SHA256":sha,
              "原版全部臂观测行":article["counts"]["original"],"修订版全部臂观测行":len(obs),"另一脚本全部臂观测行":article["counts"]["new"],
              "已按历史编码辨认的九类候选数值行":sum(tagged.values()),"待辨认旧编码行数":sum(not r.get("outcome_id") for r in obs),
              "候选按旧编码":{LABELS[k]:v for k,v in tagged.items()},"另一脚本同编码数值行":sum(later.values()),
              "另一脚本分结局":{LABELS[k]:v for k,v in later.items()},"局部直接核对来源与格数":checks[pid],
              "修订版本":article["corrected_type"],"原文":str(source)}
        assert article["counts"]["corrected"]==len(obs)
        historical.append(hist)
    write_table(OUT/"旧15篇逐篇数量.csv",historical)
    primary=[]
    for prior in historical:
        pid=prior["旧编号"];scope=REVISED/"revised_papers"/pid
        obs=read_csv(scope/"arm_observations.csv");contrasts=read_csv(scope/"comparisons.csv")
        per=Counter(r.get("outcome_id") for r in obs if r.get("outcome_id") in LABELS and numeric_mean(r.get("mean_value")))
        primary.append(dict(论文=pid,主文=prior["现主文编号"],题名=prior["题名"],v282处理组观测=len(obs),
            v282比较定义=len(contrasts),按历史结局编码筛出的数值行=sum(per.values()),分指标候选={LABELS[k]:v for k,v in per.items()},
            原文件夹=str(scope),原文SHA256=prior["原文SHA256"]))
    write_table(OUT/"v282十五篇主参照.csv",primary)
    pairs=read_csv(HYBRID/"一级配对.csv");paper_pool=read_csv(HYBRID/"50篇一级总盘点.csv")
    existing=[]
    for entry in paper_pool:
        pid=entry["paper_id"]
        auth=read_csv(HYBRID/"papers"/pid/"papers.csv")[0]
        records=[r for r in pairs if r["paper_id"]==pid]
        match=[p for p in catalog if p["sha"]==auth["source_pdf_sha256"] or
               (p.get("doi") and p["doi"].strip().lower()==auth.get("doi","").strip().lower()) or
               title_key(p["title"])==title_key(auth["title"])]
        for p in match:crosswalk.setdefault(p["id"],dict(source="历史425对/"+pid,relation="previous paper-level extraction audit"))
        weighted=[r for r in records if r["weighted"]=="1"]
        pure=sum(r["contrast"]=="纯耕作" for r in records)
        if len(records)!=int(entry["unweighted_eligible"]) or len(weighted)!=int(entry["weighted_eligible"]):
            raise ValueError("Historical pair totals disagree for "+pid)
        existing.append(dict(旧编号=pid,现主文="、".join(p["id"] for p in match),题名=auth["title"],原文SHA256=auth["source_pdf_sha256"],
            旧口径双臂均值对=len(records),纯耕作=pure,联合干预=len(records)-pure,旧口径可加权=len(weighted),
            可加权且纯耕作=sum(r["contrast"]=="纯耕作" for r in weighted),未放行情况=entry["leading_holds"],
            原文位置=auth["full_text_file"],参照含义="已有记录下限；未放行可能是材料、读图或配对证据不足"))
    write_table(OUT/"历史50篇425对逐篇参照.csv",existing)
    reviews=read_csv(OLD/"原文单元_三版本逐项对照.csv")
    rows=[]
    for article in historical:
        pid=article["旧编号"];positions=[r for r in reviews if r["paper"]==pid]
        for version,name in (("corrected","历史修订版"),("new","当时的新脚本")):
            status=Counter(json.loads(r[version])["status"] for r in positions)
            rows.append(dict(旧编号=pid,版本=name,对照位置=len(positions),印刷位置=sum(r["kind"]=="printed" for r in positions),
                 图形位置=sum(r["kind"]=="graph" for r in positions),原记录明确写所核均值一致=sum(v for k,v in status.items()
                 if k.startswith("所核均值") and k.endswith("一致")),逐类原判定=dict(status)))
    write_table(OUT/"旧15篇来源单元复核范围.csv",rows)
    targeted=[]
    seeds={r["case"]:r for r in read_csv(FIFTEEN/"papers.csv") if r["role"]=="seed"}
    for r in read_csv(FIFTEEN/"score/逐篇三方计数.csv"):
        p=seeds[r["case"]];crosswalk.setdefault(p["id"],dict(source="12月15组/"+r["case"],relation="registered historical source review"))
        targeted.append(dict(批次="12月15组指定结局和具名比较",组=r["case"],主文=p["id"],目标=r["goal"],
             可核定位置=int(r["gold"]),已解决=r["resolved"],限定说明=r["pending"],
             证据=str(FIFTEEN/"gold"/(r["case"].zfill(2)+".json"))))
    for r in read_csv(TWENTY/"current_rescore/20组重新计分.csv"):
        main=r["起点"]
        candidates=[k for k in catalog if title_key(k["title"])==title_key(r["文章"])]
        for k in candidates:crosswalk.setdefault(k["id"],dict(source="12月20组/"+main,relation="registered historical source review"))
        targeted.append(dict(批次="12月20组指定结局及管理条件重评",组=main,主文="、".join(k["id"] for k in candidates),
             目标=r["原盲测目标"],可核定位置=int(r["候选含已核SI"]),原题报告位置=int(r["原题报告位置含SI"]),
             已解决="",限定说明=r["裁定说明"],证据=r["页表图"],原文=r["原文路径"]))
    write_table(OUT/"其他原文核对逐目标.csv",targeted)
    gold=read_csv(ROOT/"reports/ds_ocr20_20261205/34组原文对照.csv")
    for x in gold:
        for p in catalog:
            if p["ocr"]==x["论文ID"]:crosswalk.setdefault(p["id"],dict(source="34组原表核对/"+x["论文ID"],relation="original-cell spot checks"))
    write_table(OUT/"其他原表双臂抽查.csv",gold)
    for entry in read_csv(FIFTEEN/"离线证据复用/已有逐题核对.csv"):
        crosswalk.setdefault(entry["主文编号"],dict(source=entry["裁定批次及口径"],relation="registered historical source review"))
    save(OUT/"historical_matches.json",crosswalk)
    q=[r["修订版全部臂观测行"] for r in historical]
    targets=[r["已按历史编码辨认的九类候选数值行"] for r in historical]
    new_targets=[r["另一脚本同编码数值行"] for r in historical]
    save(OUT/"数量摘要.json",dict(历史15篇=dict(篇数=len(q),总臂观测数=sum(q),中位数=statistics.median(q),
        最小=min(q),最大=max(q),按旧编码识别的目标候选=sum(targets),目标候选中位数=statistics.median(targets),
        目标候选最小=min(targets),目标候选最大=max(targets),另一脚本同编码候选=sum(new_targets),
        另一脚本候选中位数=statistics.median(new_targets),三版对照位置=len(reviews)),
        用户指定v282=dict(论文=len(primary),有观测论文=sum(bool(x["v282处理组观测"]) for x in primary),
            臂观测=sum(x["v282处理组观测"] for x in primary),每篇中位臂观测=statistics.median(x["v282处理组观测"] for x in primary),
            比较定义=sum(x["v282比较定义"] for x in primary),按已映射编码筛出数值行=sum(x["按历史结局编码筛出的数值行"] for x in primary),
            候选中位数=statistics.median(x["按历史结局编码筛出的数值行"] for x in primary),前五篇435格核对=first5_bindings,
            人工判断组=len(read_json(REVISED/"remaining_human_judgment.json")),材料缺口组=len(read_json(REVISED/"missing_materials.json"))),
        历史50篇=dict(论文=len(existing),贡献均值对论文=sum(bool(x["旧口径双臂均值对"]) for x in existing),均值对=len(pairs),
            其中纯耕作=sum(x["纯耕作"] for x in existing),其中联合干预=sum(x["联合干预"] for x in existing),
            可加权论文=sum(bool(x["旧口径可加权"]) for x in existing),可加权对=sum(x["旧口径可加权"] for x in existing),
            可加权纯耕作=sum(x["可加权且纯耕作"] for x in existing),
            有均值对论文每篇中位数=statistics.median(x["旧口径双臂均值对"] for x in existing if x["旧口径双臂均值对"])),
        单目标15组核定配对=sum(r["可核定位置"] for r in targeted[:15]),
        单目标20组含附件候选=sum(r["可核定位置"] for r in targeted[15:]),其他原表逐对抽查=len(gold),
        局部原文抽查按篇={k:sum(v for _,v in checks[k]) for k in checks},跨批次重复不得相加=True))
    for folder in BASE.glob("round*"):
        if not (folder/"lock.json").is_file():continue
        ids=read_json(folder/"lock.json")["ids"]
        save(folder/"historical_overlap.json",{pid:crosswalk[pid] for pid in ids if pid in crosswalk})

if __name__=="__main__":build()
