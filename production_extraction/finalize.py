"""Offline delivery generation. Never sends API requests."""
import shutil,zipfile,statistics,collections
from common import *
from assemble import aggregate,assemble_one,csv_write,DEST
from review import review

def main():
    assert (OUT/'wave_end.json').exists() and (OUT/'STOP_NEW_REQUESTS').exists(), 'Do not finalize a running wave'
    receipt_paths=list((OUT/'requests').glob('*/*/response.json'))+list((OUT/'standard_requests').glob('*/*/provider_receipt.json'))
    original_receipts={str(p):sha256(p) for p in receipt_paths}
    previous_stats=[read(p) for p in (OUT/'papers').glob('*/paper_summary.json')]
    # Offline-only final transaction replay includes all settled receipts and scopes
    # item_id by its figure job. No provider clients are constructed here.
    for paper in read(OUT/'wave_manifest.json')['papers']:assemble_one(paper)
    stats,summary=aggregate();budget=Budget();records=budget.records();b=budget.totals()
    assert original_receipts=={str(p):sha256(p) for p in receipt_paths}
    save(DEST/'最终离线合并核验.json',dict(raw_provider_receipts_sha256_unchanged=True,receipt_count=len(original_receipts),additional_api_calls=0,previous_mean_pairs=sum(s['mean_pairs'] for s in previous_stats),final_mean_pairs=summary['mean_pairs'],previous_weighted_pairs=sum(s['weighted_pairs'] for s in previous_stats),final_weighted_pairs=summary['weighted_pairs'],figure_values_bound_by_job_and_item_id=True,replicate_fallback_requires_located_core_evidence=True))
    for s in stats:
        invpath=OUT/'papers'/s['paper_id']/'inventory.json'
        s['extracted_design']=read(invpath)['paper']['study_design_class'] if invpath.exists() else None
        s['study_design_differs_from_stage1']=s['extracted_design'] not in (None,s['sample_design'])
        coverage=[e for e in s.get('vision_errors',[]) if isinstance(e,dict) and e.get('stage') in ('planning_coverage','reading_coverage')]
        technical=[e for e in s.get('vision_errors',[]) if e not in coverage]
        s.update(vision_coverage_warning_count=len(coverage),vision_execution_error_count=len(technical),transport_completed=s['text_status']=='complete' and not technical)
    summary.update(papers_transport_completed=sum(s['transport_completed'] for s in stats),papers_with_source_coverage_warnings=sum(s['vision_coverage_warning_count']>0 for s in stats),papers_data_admission_false=sum(s['current_data_admission'] is False for s in stats),study_design_classification_conflicts=[dict(paper_id=s['paper_id'],stage1=s['sample_design'],extraction=s['extracted_design']) for s in stats if s['study_design_differs_from_stage1']],papers_stopped_at_per_paper_cost_reservation=sum(any('Per-paper cost cap' in str(e) for e in s['text_errors']) for s in stats),technical_vision_issue_events=dict(collections.Counter(e.get('stage','') if isinstance(e,dict) else str(e) for s in stats for e in s['vision_errors'] if not isinstance(e,dict) or e.get('stage') not in ('planning_coverage','reading_coverage'))))
    csv_write(DEST/'100篇逐篇盘点.csv',stats);save(DEST/'paper_summary.json',stats);save(DEST/'combined_summary.json',summary);review(stats)
    manifest=read(OUT/'wave_manifest.json');end=read(OUT/'wave_end.json')
    assert len(stats)==100 and len({s['paper_id'] for s in stats})==100
    assert len(list((OUT/'papers').glob('*/production_done.json')))==100, 'Incomplete atomic commits require offline inspection before delivery'
    assert b['deepseek_cny_maximum']<=60 and b['openai_usd_maximum']<=8
    ledger=[]
    for r in records:
        audit=json.loads(r['audit'] or '{}');ledger.append({**r,'usage':audit.get('usage'),'account_invoice_verified':False})
    csv_write(DEST/'API逐请求费用账本.csv',ledger);save(DEST/'api_cost_summary.json',b)
    chosen={p['paper_id'] for p in manifest['papers']};pool=read(PRODUCTION/'pool_registry.json');remaining=[p for p in pool if p['paper_id'] not in chosen]
    projection={'remaining_papers':len(remaining),'previous_test_caches_in_remaining':sum(p['prior_test_cache'] for p in remaining),'model':MODEL,'transport':'Standard','strata':{},'pricing_basis':'actual returned API usage x documented Standard/offpeak rates; account invoice not independently reconciled','unknown_cost_held_in_reservations':b['unsettled']}
    for design,n in collections.Counter(p['sample_design'] for p in remaining).items():
        ss=[s for s in stats if s['sample_design']==design]
        projection['strata'][design]=dict(papers=n,sample=len(ss),deepseek_1x_cny=n*statistics.mean(s['deepseek_1x_cny'] for s in ss),deepseek_2x_cny=n*statistics.mean(s['deepseek_2x_cny'] for s in ss),openai_standard_usd=n*statistics.mean(s['openai_standard_usd'] for s in ss),deepseek_worker_seconds=n*statistics.mean(s['text_seconds'] for s in ss),vision_worker_seconds=n*statistics.mean(s['vision_seconds'] for s in ss))
    for key in ('deepseek_1x_cny','deepseek_2x_cny','openai_standard_usd','deepseek_worker_seconds','vision_worker_seconds'):projection[key]=sum(s[key] for s in projection['strata'].values())
    projection.update(ideal_remaining_wall_hours=max(projection['deepseek_worker_seconds']/12,projection['vision_worker_seconds']/6)/3600,remaining_openai_with_15pct_margin=projection['openai_standard_usd']*1.15,full_openai_with_margin=b['openai_usd_maximum']+projection['openai_standard_usd']*1.15,full_deepseek_offpeak_with_margin=b['deepseek_cny_maximum']+projection['deepseek_1x_cny']*1.15,full_deepseek_peak_with_margin=b['deepseek_cny_maximum']+projection['deepseek_2x_cny']*1.15,forecast_is_not_dispatch_authorization=True,limited_coverage_underestimation_risk=any(s['status']!='complete' for s in stats),previous_test_cache_savings_not_assumed=True)
    projection.update(full_openai_with_margin_within_soft_stop=projection['full_openai_with_margin']<=90,full_openai_with_margin_within_hard_stop=projection['full_openai_with_margin']<=100,full_deepseek_offpeak_with_margin_within_soft_stop=projection['full_deepseek_offpeak_with_margin']<=800,full_deepseek_peak_with_margin_within_hard_stop=projection['full_deepseek_peak_with_margin']<=1000,observed_wall_scaled_remaining_hours=end['wall_seconds']/100*len(remaining)/3600)
    save(DEST/'剩余1774篇耗时预算预测.json',projection)
    counts=collections.Counter(s['status'] for s in stats);ds_calls=sum(s['deepseek_requests'] for s in stats);totalpairs=summary['mean_pairs'];meanblocks=summary['remaining_mean_blockers'];weightblocks=summary['remaining_weighted_blockers']
    reason_labels={'unresolved_value_quality_flag':'数值质量标记未解决','ambiguous_duplicate_observation_pair':'同一配对键存在多个候选','duplicate_source_value_conflict':'重复来源数值冲突','design_or_treatment_source_not_located':'核心设计或处理引文未定位','source_quote_not_located':'观测引文未定位','mean_missing_or_unclear':'均值缺失或未读清','visual_reading_interval_invalid':'图值读数区间不成立','dispersion_missing_or_unclear':'组内离散程度缺失或不清','error_type_not_SD_or_SE':'误差口径不是SD或SE','independent_n_missing_or_lt2':'独立样本量缺失或小于2','paired_covariance_unavailable':'配对协方差未报告','SE_requires_independent_n':'SE缺少独立样本量','n_scope_not_confirmed':'独立样本量口径未确认','unit_unknown':'单位未明确','change_score_or_unknown_no_logRR':'变化量性质不明或不适用lnRR','nonpositive_mean_no_logRR':'均值非正，不适用lnRR'}
    readable=lambda data:'；'.join(reason_labels.get(k,k)+' '+str(v)+' 对' for k,v in sorted(data.items(),key=lambda kv:-kv[1])[:6])
    md=f'''# 第1波100篇正式生产报告

本波固定100篇，按主队列顺序排除旧测试PDF，{manifest['counts'].get('field_experiment',0)}篇田间试验、{manifest['counts'].get('observational_survey',0)}篇调查。每篇已使用统一总库编号入库。剩余1774篇未获自动派发授权，本波结束已停止新请求。

上述分层按阶段1标签固定。首轮提取有 {len(summary['study_design_classification_conflicts'])} 篇研究设计判断与阶段1不同，双方标签及来源依据均保留，逐篇表以study_design_differs_from_stage1标记，等待原文复核。另有 {summary['papers_data_admission_false']} 篇未通过本轮目标数据准入，原主队列记录仍保留。

完成 {counts.get('complete',0)} 篇，部分完成/保留未解决项 {counts.get('partial',0)} 篇，失败 {counts.get('error',0)} 篇。部分完成采用保守口径，包含原文未报告年份、图上只有LSD而无组内误差等来源告警，不全是请求失败。单独按请求链路统计完成 {summary['papers_transport_completed']} 篇，有来源覆盖告警 {summary['papers_with_source_coverage_warnings']} 篇。链路完成不能代替原文科学准确性验收。

均值档 {summary['mean_pairs']} 对，覆盖 {summary['papers_with_mean']} 篇；加权档 {summary['weighted_pairs']} 对，覆盖 {summary['papers_with_weighted']} 篇。候选共 {summary['candidate_pairs']} 对。均值档中正文/表格 {summary['mean_text_table']} 对，含图值 {summary['mean_figure']} 对；图值占 {summary['mean_figure']/max(1,totalpairs):.1%}。

墙钟运行 {end['wall_seconds']/60:.2f} 分钟，从正式请求派发到全部回执结束，不含此前离线修复与密钥等待。DeepSeek {ds_calls} 次，篇均 {ds_calls/100:.2f} 次。按已返回 usage 核算 DeepSeek ¥{b['deepseek_cny']:.6f}，OpenAI Standard ${b['openai_usd']:.6f}；计入未结请求最高预占后分别 ¥{b['deepseek_cny_maximum']:.6f}、${b['openai_usd_maximum']:.6f}。仍未结算 {b['unsettled']} 次。费用来自真实调用回执与官方费率，尚未独立核对账户发票。

原归档图框 {sum(s['raw_figure_regions'] for s in stats)} 个，文本过滤后目标图框 {sum(s['filtered_target_regions'] for s in stats)} 个，组合为 {sum(s['planned_full_figures'] for s in stats)} 张待规划整图。固定槽位 {sum(s['planned_points'] for s in stats)} 个，成功读出均值 {sum(s['read_points'] for s in stats)} 个。OpenAI图点规划费用 ${sum(s['openai_plan_usd'] for s in stats):.6f}，固定槽位读值费用 ${sum(s['openai_read_usd'] for s in stats):.6f}，均为Standard费率，没有Batch折扣。

DeepSeek 同一用量按低谷1×折算 ¥{sum(s['deepseek_1x_cny'] for s in stats):.6f}，峰时2×折算 ¥{sum(s['deepseek_2x_cny'] for s in stats):.6f}。本轮使用 high 12并发，Terra Standard 6并发。单篇最多20次DS请求、¥1.20；本波¥60/$8；全量独立账本¥800/¥1000和$90/$100软硬停止。

费率依据：[DeepSeek官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing) 与 [Terra官方模型价格](https://developers.openai.com/api/docs/models/gpt-6.1-terra.md)。逐请求输入、缓存写入/命中、输出用量及结算金额均保存在API逐请求费用账本.csv。

## 剩余范围与预算推算

依据本波调查/田间试验分层均值推算，剩余 {len(remaining)} 篇 DeepSeek 低谷约 ¥{projection['deepseek_1x_cny']:.2f}、峰时约 ¥{projection['deepseek_2x_cny']:.2f}；OpenAI Standard 约 ${projection['openai_standard_usd']:.2f}。含15%余量并加已用费用，全量OpenAI约 ${projection['full_openai_with_margin']:.2f}，DeepSeek低谷约 ¥{projection['full_deepseek_offpeak_with_margin']:.2f}。按12/6并发理想流水线，剩余约 {projection['ideal_remaining_wall_hours']:.2f} 小时；直接按本波实际墙钟等比例为 {projection['observed_wall_scaled_remaining_hours']:.2f} 小时。实际还受长尾请求、峰时等待与失败影响。

剩余样本含 {projection['previous_test_caches_in_remaining']} 篇旧测试缓存，预测暂未扣减潜在复用节省。若本波存在未完成来源或图值，现有产出强度可能低估补齐费用；预测不会覆盖实际硬预算护栏，也不是继续运行授权。

DeepSeek若全按峰时2×并保留15%余量，连同已用费用约 ¥{projection['full_deepseek_peak_with_margin']:.2f}，{'超过¥1000全量硬上限，不能据此放行峰时全量运行；调度继续优先并等待低谷。' if projection['full_deepseek_peak_with_margin']>1000 else '仍需服从¥800软停与¥1000硬停。'} OpenAI的含余量全量预测{'低于$90软停线' if projection['full_openai_with_margin']<=90 else '高于$90软停线，后续需要先复核预算'}，实际派发始终受独立账本约束。

## 剩余阻断

均值档主要阻断：{readable(meanblocks)}。

均值档已通过记录的加权阻断：{readable(weightblocks)}。同一候选可能同时触发多项原因，计数不能相加当作独立配对数。完整原因代码与频数见combined_summary.json和逐篇盘点表。

逐篇缺口见100篇逐篇盘点.csv中的 text_errors、vision_errors、zero_reason；空值、真实零值、未报告误差和未读清图点均分别保留，不补猜。

本波有 {summary['papers_stopped_at_per_paper_cost_reservation']} 篇因为下一请求的最高费用预占会超过单篇¥1.20而停止继续提取，已有结果保留。技术性视觉问题按事件记录为 {packed(summary['technical_vision_issue_events'])}；重绑仍不能确认图片身份时停止该图，处理清单截断失败时不构造处理臂。上述缺口仍需后续通用修复或复核，本轮不追加付费补跑。

## 离线修复与复核范围

此前10篇缓存均值档110→159、加权18→18，新增API费用0，未改原始数值。附属引文不再连坐核心设计，调查跨田块按明确比较连接，ESM采用单行质量层，印刷精度重复优先高精度表格，经济折算产量单列。图注错配最多重绑一次。2篇编码异常论文直接复用已有正文OCR归档，本轮没有重新运行OCR。

五张核心表位于five_core_tables，一级配对.csv保留候选与门禁标记，management_joined.csv保留共同干预。原图表与引文的10篇便携复核页见review/index.html。全量正式库为 data/curated/production_1874_20261124/five_core_tables.sqlite，每篇五表在一个事务中写入；原始PDF/OCR不覆盖。

本轮没有人工改数或论文ID特判。自动配对与门禁通过不证明原文数值准确，source_accuracy_verified=false、analysis_ready=false。加权档仍需按实验家族、共享对照、重复测量等依赖结构处理后方可建模。
'''
    (DEST/'第1波100篇正式生产报告.md').write_text(md,encoding='utf8')
    # Formal export references the same transactionally committed wave, not a trial copy.
    for source in (DEST/'five_core_tables').glob('*.csv'):
        target=PRODUCTION/'five_core_tables'/source.name;target.parent.mkdir(exist_ok=True);shutil.copy2(source,target)
    for name in ('一级配对.csv','management_joined.csv'):shutil.copy2(DEST/name,PRODUCTION/name)
    save(PRODUCTION/'wave01_commit.json',dict(wave='wave01',completed_papers=len(stats),delivery=str(DEST),summary=summary,remaining_waves_authorized=False,utc=utc()))
    for name in ('wave_manifest.json','run_policy.json','offline_gate_passed.json','wave_end.json'):shutil.copy2(OUT/name,DEST/name)
    selection=read(DEST/'review_selection.json');assert len(selection['paper_ids'])==10
    for pid in selection['paper_ids']:
        page=(DEST/'review'/(pid+'.html')).read_text(encoding='utf8');assert 'PDF SHA256' in page and '<html' in page
    assert len({p['pair_id'] for p in read(DEST/'pairs.json')})==len(read(DEST/'pairs.json'))
    db=sqlite3.connect('file:'+str(PRODUCTION/'five_core_tables.sqlite')+'?mode=ro',uri=True)
    db.execute('BEGIN');formal={name:[json.loads(x[0]) for x in db.execute('SELECT payload FROM '+name)] for name in ('papers','experiments','treatment_arms','comparisons','observations')};db.close()
    arms={(r['paper_id'],r['arm_id']) for r in formal['treatment_arms']};obs=formal['observations']
    assert len(formal['papers'])==100 and len({r['arm_observation_id'] for r in obs})==len(obs)
    assert all((r['paper_id'],r['arm_id']) in arms and len(r['source_pdf_sha256'])==64 for r in obs)
    save(DEST/'最终完整性核验.json',dict(atomic_paper_commits=100,five_core_record_counts={k:len(v) for k,v in formal.items()},orphan_arm_observations=0,duplicate_observation_ids=0,duplicate_pair_ids=0,all_observations_have_pdf_sha256=True,paid_requests=len(records),budget_caps_passed=True,source_accuracy_verified=False,analysis_ready=False))
    package=OUT/'第1波100篇正式生产交付包_20261124.zip'
    with zipfile.ZipFile(package,'w',zipfile.ZIP_DEFLATED) as z:
        for f in DEST.rglob('*'):
            if f.is_file():z.write(f,f.relative_to(DEST))
        for f in (ROOT/'tools/production_extraction_v4').glob('*.py'):z.write(f,Path('production_code')/f.name)
    save(OUT/'delivery_manifest.json',dict(zip=str(package),sha256=sha256(package),bytes=package.stat().st_size,portable_review_papers=10,summary=summary,projection=projection,utc=utc()))
    print(packed(dict(summary=summary,package=str(package),projection=projection)))
if __name__=='__main__':main()
