"""Finalize only after terminal Batch receipts. No network or extraction calls."""
import collections,zipfile,sqlite3,shutil
from common import *
from assemble import main as assemble_all,DEST,csv_write,embed,table,STYLE

def main():
    assert (OUT/'vision_summary.json').exists(), 'True Batch workflow is not complete'
    if read(OUT/'vision_summary.json').get('transport','').startswith('OpenAI_Standard'):
        from finalize_standard import main as standard_main
        return standard_main()
    from batch_transport import reconcile_confirmed_zero_batches
    reconcile_confirmed_zero_batches()
    assemble_all();stats=read(DEST/'paper_summary.json');s=read(DEST/'combined_summary.json');cost=Budget().totals();projection=read(DEST/'1874篇全量预算推算.json');text=read(OUT/'text_summary.json');v=read(OUT/'vision_summary.json');batches=read(DEST/'batch_metrics.json')
    assert cost['deepseek_maximum_cny']<=8 and cost['openai_maximum_usd']<=.8 and cost['maximum_cny']<=15
    assert not any(r['state']=='reserved' for r in Budget().records()), 'Pending requests remain'
    plans=read(OUT/'planning_results.json');reads=read(OUT/'reading_results.json');jobs=read(OUT/'frozen_figure_slots.json');alljobs=read(OUT/'figure_jobs.json');policy=read(OUT/'run_policy.json')
    diagpid=policy['diagnostic_papers']['panel_context'];diagnostic=[]
    for j in jobs:
        if j['diagnostic']:
            rr=[x for r in reads if r['job_id']==j['job_id'] and r['status']=='complete' for x in r['data']['items']]
            diagnostic.append({'paper_id':j['paper_id'],'job_id':j['job_id'],'context_regions':j['region_ids'],'context_method':j['context_method'],'planned_points':len(j['items']),'planning_unresolved':j['planning_unresolved'],'reading_statuses':dict(collections.Counter(x['status'] for x in rr)),'all_planned_items':j['items'],'new_values':rr,'source_accuracy_verified':False,'interpretation':'Original crop already retained panel title and Obs/Mod legend. Missing-context root cause was not established. Replan with full multi-panel context tests alignment, not manual truth.'})
    save(DEST/'旧图上下文诊断.json',diagnostic)
    regression=read(OUT/'diagnostics/semantic_regression.json');save(DEST/'旧缓存语义键回归.json',regression)
    save(DEST/'新样本身份排重核验.json',read(OUT/'newness_identity_audit.json'))
    native_audit=read(OUT/'native_archive_reuse_audit.json');assert all(r['all_exact'] for r in native_audit)
    save(DEST/'原生文字归档一致性核验.json',native_audit)
    diagjob=next((j for j in jobs if j['diagnostic']),None)
    if diagjob:
        import html
        oldbundle=read(BASE/'papers'/diagpid/'source_bundle.json');oldasset=next(a for a in oldbundle['assets'] if a['region_id']==policy['diagnostic_region'])
        oldimage='<img src="'+embed(oldasset['crop_path'])+'">' if oldasset.get('crop_path') else ''
        page='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>旧图上下文诊断</title><style>'+STYLE+'</style><h1>旧图上下文诊断</h1><p>原裁图已保留面板标题与图例。以下新规划从整图上下文产生，不使用旧数值。自动成功不是人工真值确认。</p><h2>原归档局部图</h2>'+oldimage+'<h2>本次完整多面板上下文</h2><blockquote>'+html.escape(diagjob['caption'])+'</blockquote><img src="'+embed(diagjob['crop_path'])+'">'+table(diagnostic[0]['new_values'],['item_id','status','mean','lo','hi','error_type','locator'])+'</html>'
        (DEST/'旧图上下文诊断.html').write_text(page,encoding='utf8')
    diagcost=sum(r['cost'] or 0 for r in Budget().records() if r['provider']=='openai' and r['paper']==diagpid)
    blindreads=[x for r in reads if not r['diagnostic'] and r['status']=='complete' for x in r['data']['items']];blindslots=sum(len(j['items']) for j in jobs if not j['diagnostic'])
    passmean=sum(t['mean_pairs']>0 for t in stats);passweighted=sum(t['weighted_pairs']>0 for t in stats)
    fieldcounts=collections.Counter(t['sample_design'] for t in stats);splitcount=sum(t.get('actual_failure_splits',0) for t in stats)
    planusd=sum(r['cost'] or 0 for r in Budget().records() if r['provider']=='openai' and r['phase']=='plan');readusd=sum(r['cost'] or 0 for r in Budget().records() if r['provider']=='openai' and r['phase']=='read')
    batch_elapsed=(max(b['completed_at'] for b in batches if b['completed_at'])-min(b['created_at'] for b in batches if b['created_at']))/60 if batches else 0
    for provider in ('deepseek_cny','openai_usd'):
        path=OUT/'full_pool_ledgers'/(provider+'.sqlite')
        with sqlite3.connect(path) as c:assert c.execute('SELECT count(*) FROM reservations').fetchone()[0]==0
    pending=[t for t in stats if t.get('status')!='complete'];zeros=[t for t in stats if t['mean_pairs']==0]
    blockers=collections.Counter(k for t in stats for k,n in t.get('remaining_mean_blockers',{}).items() for _ in range(n))
    weightedblockers=collections.Counter(k for t in stats for k,n in t.get('remaining_weighted_blockers',{}).items() for _ in range(n))
    coverage={'raw_figure_regions':sum(t.get('raw_figure_regions',0) for t in stats),'filtered_target_regions':sum(t.get('filtered_target_regions',0) for t in stats),'blind_full_figures':sum(not j['diagnostic'] for j in alljobs),'blind_planned_slots':blindslots,'blind_read_statuses':dict(collections.Counter(x['status'] for x in blindreads)),'unknown_usage_requests':cost['unsettled'],'old_diagnostic_cost_usd':diagcost,'plan_cost_usd':planusd,'read_cost_usd':readusd,'independent_accuracy':None}
    save(DEST/'vision_coverage.json',coverage)
    perpaper='\n'.join(f"{t['paper_id']}：均值档 {t['mean_pairs']} 对，加权档 {t['weighted_pairs']} 对；DeepSeek {t.get('deepseek_requests',0)} 次，¥{t.get('deepseek_cny',0):.4f}；{t['sample_design']}。" for t in stats)
    batchlines='\n'.join(f"{b['phase']}，{b['batch_id']}：{b['status']}，验证至进入处理 {b['queue_seconds']} 秒，处理状态至终态 {b['run_seconds']} 秒（含平台内部排队），共 {b['total_seconds']} 秒，按回执计费 ${b['cost_usd']:.6f}。" for b in batches)
    report=f'''# 10 篇真实 Batch 彩排验收报告

1,874 篇全量继续冻结。本次固定种子 {policy['seed']}，抽取 {fieldcounts['observational_survey']} 篇 observational_survey、{fieldcounts['field_experiment']} 篇 field_experiment，旧 50 篇与前轮 25 篇按 ID 和 PDF SHA256 双重排除，无换样。使用现有 v1.9.0-dev OCR 归档，没有重跑 OCR，没有 Mac Claude Code。新样本没有人工看图改值或按论文 ID 编写特判。

## 彩排结果

合并真实 Terra Batch 回执后，均值档 {s['mean_pairs']} 对，加权档 {s['weighted_pairs']} 对。有均值档产出的论文 {passmean}/10（{passmean*10}%），有加权档产出的论文 {passweighted}/10（{passweighted*10}%）。技术候选记录共 {s['candidate_pairs']} 对，均值档比例 {s['mean_pair_rate']:.1%}，加权档比例 {s['weighted_pair_rate']:.1%}。候选分母包括被阻断的歧义组合，不是独立效应量数或原文正确率。

{perpaper}

文本完整结束 {10-len(pending)}/10；未完整者保持在固定样本中，成功的半块回执仍保留。零均值档论文 {len(zeros)} 篇，逐篇原因见《10篇逐篇盘点.csv》。缺少目标数值与文章资格分开，未据本次零产出修改主队列。

指定旧缓存的语义键回归由 0 对恢复为 {regression['mean_pairs']} 对均值档，费用为 0，原始数值未改动；处理代号不再充当地点，沿用原文明确的独立田块对关系。此回归与旧图诊断均不计入 10 篇新样本成绩。

## 文本请求与计费

DeepSeek 共 {s['deepseek_calls']} 次，篇均 {s['deepseek_calls']/10:.1f} 次，实测按用量计费 ¥{cost['deepseek_cny']:.6f}，篇均 ¥{cost['deepseek_cny']/10:.4f}。12 并发容量下，10 篇本轮墙钟时间 {text['wall_seconds']/60:.2f} 分钟。发生 {splitcount} 次真实失败后二分，默认整正文、整表，不按 3 页或 3 行预切。每篇最多 12 次、¥1，彩排 DeepSeek 累计最多 ¥8。

同一用量按 1× 低谷折算 ¥{sum(t.get('deepseek_1x_cny',0) for t in stats):.6f}，按 2× 峰时折算 ¥{sum(t.get('deepseek_2x_cny',0) for t in stats):.6f}。低谷优先是发送前门禁；跨时段或时段不明按较高上限预占。中国工作日峰时规则和价格来自 [DeepSeek 官方价格表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing)。节假日未加载时采用保守工作日判定。

## 真实 Terra Batch

只使用 gpt-6.1-terra，没有 Luna 路由。先从零规划固定 item_id，再按这些 ID 读值。新样本归档共有 {coverage['raw_figure_regions']} 个图框，文本筛选留下 {coverage['filtered_target_regions']} 个目标图框，合并为 {coverage['blind_full_figures']} 张完整统计图；自动规划 {blindslots} 个点位，读值状态为 {packed(coverage['blind_read_statuses'])}。旧图诊断单列，不计入盲测通过率和全量均摊成本。

{batchlines}

本轮 OpenAI 合计 ${cost['openai_usd']:.6f}，其中规划 ${planusd:.6f}、读值 ${readusd:.6f}；这些金额中旧图诊断占 ${diagcost:.6f}。从首个 Batch 创建至最后一个 Batch 终态，平台时间戳测得端到端 {batch_elapsed:.2f} 分钟，包含规划、读值两阶段排队及中间恢复等待。不能用同步请求耗时替代 Batch 排队实测。

平台的 in_progress 状态仍可能包含内部排队，上述阶段计时不是 GPU 推理耗时。用户明确要求的取消重提及其等待也计入总墙钟时间，不能将旧批次等待从实际耗时中隐去；各次批次在上文单独列出。

金额使用真实 Batch ID、每条回执 token 用量及官方 50% Batch 费率逐条计算，原始用量和账目均已交付；没有取得账户后台发票，不能声称已核对独立账户账单。费率依据 [Terra 官方模型页](https://developers.openai.com/api/docs/models/gpt-6.1-terra) 与 [Batch 官方文档](https://developers.openai.com/api/docs/guides/batch)。账本中费用未明的请求继续占用最高预占额，当前未结清项 {cost['unsettled']} 条。

本轮人民币参考合计 ¥{cost['actual_cny_reference']:.4f}，美元使用参考汇率 6.6825 折算，非银行卡结算汇率。使用保守汇率 8、并计入未知费用预占后的上界为 ¥{cost['maximum_cny']:.4f}。DeepSeek ≤¥8、OpenAI ≤$0.80、合计 ≤¥15 三项上限均未突破。

## 旧图诊断和剩余阻断

指定旧图原裁图已包含站点/土层面板标题和 Obs/Mod 图例，不能把原先全部 slot_not_in_figure 直接归因于裁图缺标题。新规则按同一印刷图整合相邻面板，补足标题和图例余量，并从原图重新规划观察点。具体新旧上下文与状态见《旧图上下文诊断.json》。自动读出成功不等于已人工确认年份或点位真值。

均值档主要阻断计数：{packed(dict(blockers))}。均值已通过记录的加权阻断计数：{packed(dict(weightedblockers))}。

本轮仍暴露出源引文未定位、缺乏可用离散度/独立 n、重复观测语义不完整和部分输出上限等问题。等土质量 SOC 与不同测量基准必须保持区分；经济分析调整产量、原始产量和不同精度重复报告不能强行取一个值。已有冲突保留阻断，不以降低门禁制造通过率。调查研究仍允许独立农户/田块 n，但配对协方差缺失不静默当作独立组方差。

## 1,874 篇预算更新

按总体 1,740 篇田间试验、134 篇调查研究分层加权，本轮用量推算 DeepSeek 1× 低谷 ¥{projection['deepseek_1x_cny']:.2f}，2× 峰时 ¥{projection['deepseek_2x_cny']:.2f}；OpenAI Terra Batch（包含自动图点规划）${projection['openai_batch_usd']:.2f}，另加 15% 余量为 ${projection['openai_15pct_contingency_usd']:.2f}。该估算按本次已提取范围外推，未完成表格或过滤遗漏会使实际成本增加，不能当作全覆盖保证。

文本在持续低谷运行的理想 12 并发时间为 {projection['deepseek_ideal_12way_hours']:.2f} 小时，20 并发为 {projection['deepseek_ideal_20way_hours']:.2f} 小时，不含低谷窗口等待。Batch 排队不能线性外推；规划和读值是相依两阶段，每个批次使用官方 24 小时完成窗口，必要时还需分波控制预占。

两本全量账本已建立且当前均为零派发：OpenAI $90 停止常规派发、$100 硬停；DeepSeek ¥800 停止常规派发、¥1,000 硬停。预占按最坏输入/最大输出计，未知费用不释放，重启不会清零。低谷实际预算与峰时预算分别保留，不在峰时自动加倍花费。全量授权标志仍为 false，本轮在验收点停止。

## 交付与复核边界

交付五张核心表、一级配对.csv、management_joined.csv、逐篇盘点、逐请求账单、真实 Batch 状态回执及 5 篇便携 HTML 原图表复核页。HTML 原图内嵌，可脱离网络打开；每条观测保留物理页、图表号、原文引文和 PDF SHA256。

所有数据保持 source_accuracy_verified=false、analysis_ready=false。模型自洽、固定 ID 和门禁通过不能代替原文科学复核。本次不启动全量，也不把本轮尚未解决的问题静默记为通过。
'''
    (DEST/'10篇真实Batch彩排报告.md').write_text(report,encoding='utf8')
    # No original source bundle / key material enters the portable delivery.
    for name in ('text_summary.json','vision_summary.json','run_policy.json','blind10_manifest.json'):
        shutil.copyfile(OUT/name,DEST/name)
    for p in (OUT/'batches').glob('*/batch_receipt.json'):shutil.copyfile(p,DEST/(p.parent.name+'_batch_receipt.json'))
    save(DEST/'code_manifest.json',{'files':{str(p.relative_to(ROOT)):sha256(p) for p in (ROOT/'tools/production_extraction_v3').glob('*.py')},'utc':utc(),'paper_id_specific_branches':False,'paid_full_requests':0})
    (OUT/'STOP_NEW_REQUESTS').write_text('Rehearsal complete; full 1874 remains frozen.\n',encoding='utf8')
    archive=OUT/'10篇真实Batch彩排交付包_20261124.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(DEST.rglob('*')):
            if p.is_file():z.write(p,p.relative_to(DEST))
    save(OUT/'delivery_manifest.json',{'archive':str(archive),'sha256':sha256(archive),'bytes':archive.stat().st_size,'summary':s,'cost':cost,'full_1874_frozen':True,'utc':utc()});print(packed({'archive':str(archive),'summary':s,'budget':cost,'projection':projection}))

if __name__=='__main__':main()
