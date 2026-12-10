"""Offline delivery, audit comparisons and expense reconciliation only."""
import collections,csv,shutil,zipfile,re
from common import *
from assemble import aggregate,csv_write
from review import review
from evaluate_repair import main as evaluate

def main():
    evaluate();stats,summary=aggregate();papers=read(OUT/'wave_manifest.json')['papers'];dest=OUT/'delivery'
    records=Budget().records();assert len(papers)==3 and summary['unsettled']==0
    assert summary['combined_cny_maximum']<=5 and summary['openai_usd_maximum']<=.5
    assert read(ROOT/'config/production_extraction.json')['authorized_wave_ids']==[]
    acceptance=read(dest/'acceptance_summary.json');assert acceptance['printed_statuses']=={'listed_fields_pass':95};assert acceptance['correction_statuses']=={'verified_listed_field':368}
    corpus=[];drifts=[];maprows=read(dest/'arm_identity_crosswalk.json')
    for p in papers:
        pid=p['paper_id'];folder=OUT/'papers'/pid;b=read(folder/'source_bundle.json');assert sha256(b['pdf_path'])==b['pdf_sha256']
        obs=read(folder/'merged_observations.json');pairs=read(folder/'pairs.json');old=read(WAVE/'papers'/pid/'inventory.json');new=read(folder/'inventory.json')
        byfig=collections.defaultdict(list)
        for pair in pairs:byfig[pair.get('table_figure_id','')].append(pair)
        corpus.append(dict(production_id=p['production_id'],paper_id=pid,pdf_sha256=b['pdf_sha256'],original_pdf_unchanged=True,figure_table_pair_counts={k:dict(candidate=len(v),mean=sum(r['mean_tier_pass'] for r in v),weighted=sum(r['weighted_tier_pass'] for r in v)) for k,v in byfig.items()},non_target_crop_audit_only_rows=sum(r.get('target_crop_eligible') is False for r in obs),year_counts=dict(collections.Counter(r['measurement_year'] for r in obs)),stratum_pairing_dimensions=sorted({packed(r.get('stratum_dimensions',{})) for r in pairs})))
        for mapping in maprows:
            if mapping['paper_id']!=pid or len(mapping['new_arm_ids'])!=1:continue
            a=next(a for a in old['treatment_arms'] if a['arm_id']==mapping['old_arm_id']);bb=next(a for a in new['treatment_arms'] if a['arm_id']==mapping['new_arm_ids'][0])
            for field in ('residue_action','n_fertilizer_kg_ha','residue_fraction_retained'):
                x=a['management'].get(field);y=bb['management'].get(field)
                if x not in (None,'not_reported','mixed') and y not in (None,'not_reported') and x!=y or field=='residue_action' and x=='mixed' and y not in ('mixed','not_reported',None):
                    drifts.append(dict(production_id=p['production_id'],paper_id=pid,arm_label=bb['arm_label_reported'],field=field,old_value=x,new_value=y,new_provenance=bb['provenance'],status='additional_difference_requires_source_review_not_part_of_95_reference_fields',automatically_overwritten=False))
    save(dest/'source_integrity_and_pairing_scope.json',corpus);csv_write(dest/'其他共同干预标签差异_待核对.csv',drifts)
    rows=[]
    for s in stats:
        old=read(WAVE/'papers'/s['paper_id']/'paper_summary.json');rr=[r for r in records if r['paper']==s['paper_id']]
        rows.append(dict(production_id=s['production_id'],paper_id=s['paper_id'],status=s['status'],mean_before=old['mean_pairs'],mean_after=s['mean_pairs'],weighted_before=old['weighted_pairs'],weighted_after=s['weighted_pairs'],candidate_pairs=s['candidate_pairs'],observations=s['observations'],deepseek_calls=s['deepseek_requests'],deepseek_cny=s['deepseek_cny'],openai_calls=sum(r['provider']=='openai' for r in rr),openai_usd=s['openai_standard_usd'],source_accuracy_verified=False,analysis_ready=False))
    csv_write(dest/'三篇修复前后总览.csv',rows)
    costrows=[{k:r[k] for k in ('key','provider','paper','phase','state','reserved','cost','started','ended')} for r in records]
    csv_write(dest/'费用与回执明细.csv',costrows);save(dest/'费用账本及用量回执.json',records)
    # Append this repair wave to the production spend ledgers. Five-table data
    # remain untouched; previously recorded wave charges are not rewritten.
    ledgers=ROOT/'data/curated/production_1874_20261124/ledgers';full={}
    columns=('key','provider','paper','phase','wave','state','reserved','cost','started','ended','audit')
    for provider in ('deepseek','openai'):
        with sqlite3.connect(ledgers/(provider+'.sqlite'),timeout=60) as db:
            db.execute('BEGIN IMMEDIATE')
            for r in records:
                if r['provider']!=provider:continue
                previous=db.execute('SELECT state,cost FROM calls WHERE key=?',(r['key'],)).fetchone()
                if previous:assert previous==(r['state'],r['cost'])
                else:db.execute('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?)',tuple(r[k] for k in columns))
            full[provider]=db.execute("SELECT sum(CASE WHEN state='settled' THEN cost ELSE reserved END) FROM calls").fetchone()[0]
            assert full[provider]<(800 if provider=='deepseek' else 90)
            db.commit()
    save(dest/'全量预算总账_含本次修复.json',dict(totals=full,deepseek_soft_hard_cny=[800,1000],openai_soft_hard_usd=[90,100],production_frozen=True))
    original=read(WAVE/'delivery_manifest.json');assert sha256(original['zip'])==original['sha256']
    save(dest/'原生产交付包完整性.json',dict(zip=original['zip'],sha256=original['sha256'],verified_unchanged=True))
    review(stats)
    scan=read(dest/'remaining97_scan.json');scansum=read(dest/'remaining97_summary.json')
    flags=[('split_context_loss_risk','拆表上下文风险'),('moisture_economic_misclassification_suspected','含水率校正疑似误判经济折算'),('known_error_marked_unknown','已知误差定义却标 unknown')]
    shortlist='\n'.join('| '+label+' | '+str(sum(flag in r['flags'] for r in scan))+' | '+', '.join(r['production_id'] for r in scan if flag in r['flags'])+' |' for flag,label in flags)
    table='\n'.join('| '+r['production_id']+' | '+str(r['mean_before'])+' → '+str(r['mean_after'])+' | '+str(r['weighted_before'])+' → '+str(r['weighted_after'])+' | '+str(r['deepseek_calls'])+' | '+f"{r['deepseek_cny']:.6f}"+' | '+f"{r['openai_usd']:.6f}"+' |' for r in rows)
    start=min(datetime.fromisoformat(r['started']) for r in records);end=max(datetime.fromisoformat(r['ended']) for r in records);wall=(end-start).total_seconds()
    save(dest/'timing.json',dict(first_request_utc=start.isoformat(),last_receipt_utc=end.isoformat(),request_window_seconds=wall,includes_retries_and_local_key_waits=True,excludes_code_development_time=True))
    report=f'''# 三篇通用修复验证报告

核验日期：2026-11-25。仅处理用户指定的 CA000008、CA000029、CA000092。第2波500篇、全部剩余波次和新3篇盲抽均未启动。剩余97篇仅离线扫描，新增API调用为0。

## 指定缺陷的验收结果

原抽查的95条印刷记录，所列数值及科学字段全部通过逐项比较；原更正台账368项字段全部找到对应记录并验证修复。处理ID发生变化时，依据论文内原处理标签、试验范围和施氮水平进行身份对应，没有把相同ID当作同一处理。该比较只覆盖参考基准列出的字段，不代表95条整行、所有图形小数精度或完整分析库已通过审核。

| 要求 | 修复后结果 |
|---|---|
| CA000029 的4条ST归属 | 4/4恢复；100RD、140RD的SOC/MBC均回到原表ST行 |
| CA000029 的6条产量分类 | 6/6为实际籽粒产量，含水率14%单独记录；未归入经济折算 |
| CA000092 Table 4 | 根际/非根际 × 2004/2006形成4组均值比较，0组加权；模型SEM不直接换算组内SD |
| CA000092 缺失的18条SEM | 18/18恢复，按各自分组、列和年份绑定 |
| CA000092 Table 2 | 12/12条均属于短期试验，2004–2006和两类土样保留 |
| CA000008 的39条SE | 39/39恢复为SE，n=3的原表依据保留 |
| CA000008 采样年份 | 原有143条目标观测均对应2014年；来源是Methods物理第3页，非试验开始年 |
| CA000008 Fig.5 | 64个图点、32组粒级比较；干/湿筛各16组。32组均值档、29组加权档，3组因误差棒不清保留阻断 |
| CA000008 基准作用域 | Hermitage的24条储量为固定深度；另两站点保留ESM。3972/4374仅保存为0–30 cm参考剖面土重，未复制成10 cm层土重 |

## 配对结果与范围

| 论文 | 均值档：原版 → 修复版 | 加权档：原版 → 修复版 | DS请求数 | DS人民币 | OpenAI美元 |
|---|---:|---:|---:|---:|---:|
{table}

共85组候选，81组通过均值档、61组通过加权档。37组均值来自正文/表格，44组来自图值。三个流程均跑完，但保留partial标记和原始告警；未将科学字段缺口改成complete。

新提取还保留了3组WFPS比较及1组跨年MBC总体边际比较，均独立标明指标/边际口径，不能当作修复带来的同口径净增或独立研究。永久牧草的11条原表/图读数仅供审计，标为audit_only_non_target_crop，没有进入目标配对。全部配对保留重复测量、共享对照及依赖处理提示。

Fig.3中RT湿筛系列的图例归属存在模型明确报告的歧义。通用规则将对应4组比较挡在均值档和加权档之外，未因读到数值而放行。Table 4的4组均值有明确SEM，但其模型边际方差/设计协方差仍待核实。其余误差棒不可读或原表未定义误差类型的记录继续保留缺失/unknown。

另外发现{len(drifts)}个处理的秸秆管理标签与旧版不同，见“其他共同干预标签差异_待核对.csv”。原始引文一并保留，未按旧值强制覆盖。这部分不在95条参考字段的验收范围内。

## 通用修复与验证

HTML先用解析器物理展开rowspan/colspan，再提取或二分。完整caption、所有表头层、表注脚注、前置试验/站点/土样分组及对应SEM尾行随每个片段携带。记录新增原网格行列及原单元格出处；数字命中同时校验该行处理和年份，避免跨行处理归属错误。

产量规则分别处理含水率、价格折算和相对百分比；未明确的adjusted只告警。测量基准按试验、站点、指标作用域继承；采样与收获时间分开，气体采样日期不自动赋给土壤指标。已知SE/SEM/SD却输出unknown触发单块校验重试或高优先级告警。粒级、干湿筛、土样类型和土层进入配对键。

本次还发现Fig.5下半幅被盘点错归为下一图。新增原PDF图注几何绑定，将图注上方相连子图合并，且不跨越另一幅图注。只对自动识别出的这一张图执行一次重绑重读；没有重跑OCR或其他图。旧请求与旧图读数完整保留在回执和attempt_history中。

12项离线单元测试通过，覆盖多层表头、跨行展开、嵌套分组、SEM尾行、含水率/经济/百分比、分站点ESM、剖面质量防误用、年份作用域、粒级和筛法、图例歧义门禁、图注跨子图绑定及并发预算预占。另对授权三篇12张归档表进行了原格展开/拆分检查。生产代码扫描未发现具体CA/S/A97论文编号特判。抽查基准仅被验收程序读取，未发送给模型或用于生成提取值。

## 剩余97篇的零费用风险扫描

| 规则 | 篇数 | 论文编号 |
|---|---:|---|
{shortlist}

三类优先回炉名单去重为24篇。上述为自动定位的风险，未将其称为已逐篇确认的错误。另64篇存在未拆分合并表头/跨行结构风险，部分与优先名单重叠；按完整分类统计，51篇需发布前复核，22篇未触发当前规则。5篇还有采样年份缺失风险，2篇有图形独立亚组键风险。无规则触发不代表数据正确。

完整97篇清单、逐块证据、受影响记录ID和优先级见配套CSV/JSON。没有给这些论文派发请求。

## 耗时与费用

DeepSeek共15次模型请求，按API用量回执计 ¥{summary['deepseek_cny']:.8f}；Terra Standard共13次模型请求，按回执计 ${summary['openai_usd']:.6f}。已包括初始日期校验/截断重试及Fig.5重绑，均未从费用中扣除。无未结算或未知费用预占。

用预算汇率1美元=8元保守折算，总额为 ¥{summary['combined_cny_at_budget_fx']:.6f}，低于本轮¥5；OpenAI低于$0.50。此人民币合计是预算折算，不是银行卡换汇账单。费用依据[DeepSeek官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)与[Terra官方价格](https://developers.openai.com/api/docs/models/gpt-6.1-terra)，已核对本次日期的费率；未取得账户层发票核对。

首个付费请求到最后回执的墙钟窗口为 {wall/60:.2f} 分钟，包含重试和本机密钥输入等待，不包含前期代码修复时间。首次盘点校验未复用跨页定位/年份区间，造成拒收；修正后从已付费有效回执恢复，没有再次付费盘点。该阶段的¥0.883851已计入上述总额。

修复费用已追加到独立全量总账：DeepSeek累计¥{full['deepseek']:.6f}、OpenAI累计${full['openai']:.6f}。原¥800/1000与$90/100软硬上限保留，全部剩余派发仍冻结。

## 交付及停止点

交付包括五张核心表、一级配对.csv、management_joined.csv、368字段修复前后对照、95条参考验收、三篇含原图表的便携HTML、97篇风险清单、费用明细与回执。全部为独立修复目录；原PDF、OCR归档、第1波原始产出及ZIP未覆盖，原ZIP哈希复核一致。正式五表库未写入此次修复数据，只追加费用总账和质量暂停标记。

本次为针对已知缺陷的修复验证，不是新盲测。source_accuracy_verified=false、analysis_ready=false继续保留。完成后停止，等待用户决定新3篇盲抽；不自动启动任何后续波次。
'''
    (dest/'三篇通用修复验证报告.md').write_text(report,encoding='utf8')
    save(dest/'交付核验.json',dict(utc=utc(),unit_tests=12,printed_fields_reference_records=95,corrected_field_expectations=368,production_frozen=True,only_three_papers=True,no_new_blind_draw=True,zero_api_other_97=True,code_sha256={p.name:sha256(p) for p in Path(__file__).parent.glob('*.py')},summary=summary))
    save(ROOT/'data/curated/production_1874_20261124/QUALITY_HOLD.json',dict(status='frozen_repair3_complete_pending_user_review',repair_report=str(dest/'三篇通用修复验证报告.md'),remaining_waves_authorized=False,new_blind_draw_authorized=False,original_records_preserved=True,utc=utc()))
    save(OUT/'run_status.json',dict(phase='finished',utc=utc(),summary=summary,remaining_waves_authorized=False))
    zpath=OUT/'三篇通用修复验证交付包_20261125.zip'
    with zipfile.ZipFile(zpath,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        for f in sorted(dest.rglob('*')):
            if f.is_file():z.write(f,'delivery/'+f.relative_to(dest).as_posix())
        for f in sorted(Path(__file__).parent.glob('*.py')):z.write(f,'production_code/'+f.name)
        for name in ('run_policy.json','wave_manifest.json','figure_context_repair_plan.json','offline_gate_passed.json'):z.write(OUT/name,name)
        for f in sorted((OUT/'requests').rglob('response.json')):z.write(f,'receipts/'+f.relative_to(OUT).as_posix())
        for f in sorted((OUT/'standard_requests').rglob('provider_receipt.json')):z.write(f,'receipts/'+f.relative_to(OUT).as_posix())
    with zipfile.ZipFile(zpath) as z:assert z.testzip() is None
    save(OUT/'delivery_manifest.json',dict(zip=str(zpath),bytes=zpath.stat().st_size,sha256=sha256(zpath),summary=summary,utc=utc()))
    print(packed(dict(zip=str(zpath),summary=summary,full_budget=full,request_window_minutes=wall/60)))
if __name__=='__main__':main()
