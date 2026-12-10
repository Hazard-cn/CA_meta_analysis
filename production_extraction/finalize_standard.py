"""Offline delivery for the explicitly authorized Standard rehearsal switch."""
import collections
import html
import shutil
import sqlite3
import zipfile
from common import *
from assemble import main as assemble_all, DEST, embed, table, STYLE


def main():
    from batch_transport import reconcile_confirmed_zero_batches
    reconcile_confirmed_zero_batches()
    assemble_all()
    cost=Budget().totals(); records=Budget().records()
    assert cost['deepseek_maximum_cny']<=8 and cost['openai_maximum_usd']<=.8 and cost['maximum_cny']<=15
    assert not any(r['state']=='reserved' for r in records)
    policy=read(OUT/'run_policy.json');assert policy['full_batch_authorized'] is False
    for provider in ('deepseek_cny','openai_usd'):
        with sqlite3.connect(OUT/'full_pool_ledgers'/(provider+'.sqlite')) as c:
            assert c.execute('SELECT count(*) FROM reservations').fetchone()[0]==0
    stats=read(DEST/'paper_summary.json');summary=read(DEST/'combined_summary.json')
    projection=read(DEST/'1874篇全量预算推算.json');standard=read(DEST/'standard_metrics.json')
    batches=read(DEST/'batch_metrics.json');vision=read(OUT/'vision_summary.json');text=read(OUT/'text_summary.json')
    jobs=read(OUT/'figure_jobs.json');frozen=read(OUT/'frozen_figure_slots.json');reads=read(OUT/'reading_results.json')
    plans=read(OUT/'planning_results.json');diagpid=policy['diagnostic_papers']['panel_context']
    diagnostic=[]
    for job in frozen:
        if not job['diagnostic']:continue
        values=[x for r in reads if r['job_id']==job['job_id'] and r['status']=='complete' for x in r['data']['items']]
        diagnostic.append({'paper_id':job['paper_id'],'job_id':job['job_id'],'context_regions':job['region_ids'],
            'context_method':job['context_method'],'planned_points':len(job['items']),
            'planning_unresolved':job['planning_unresolved'],'reading_statuses':dict(collections.Counter(x['status'] for x in values)),
            'all_planned_items':job['items'],'new_values':values,'source_accuracy_verified':False,
            'interpretation':'Original crop already retained panel title and Obs/Mod legend. Missing-context root cause was not established. Replanning uses full multi-panel context, not manual truth.'})
    diagjob=next((j for j in frozen if j['diagnostic']),None) or next((j for j in jobs if j['diagnostic']),None)
    if diagjob and not diagnostic:
        diagnostic=[{'paper_id':diagjob['paper_id'],'job_id':diagjob['job_id'],
            'context_regions':diagjob['region_ids'],'planned_points':0,'new_values':[],
            'planning_unresolved':[e for e in vision.get('planning_errors',[]) if e.get('job_id')==diagjob['job_id']],
            'source_accuracy_verified':False,'interpretation':'No validated automatic point plan; source context is provided without invented readings.'}]
    save(DEST/'旧图上下文诊断.json',diagnostic)
    if diagjob:
        oldbundle=read(BASE/'papers'/diagpid/'source_bundle.json')
        oldasset=next(a for a in oldbundle['assets'] if a['region_id']==policy['diagnostic_region'])
        page='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>旧图上下文诊断</title><style>'+STYLE+'</style><h1>旧图上下文诊断</h1><p>原局部图已保留标题与 Obs/Mod 图例。新清单从整图重新规划，未使用旧数值。自动读出不等于原文真值已确认。</p><h2>原裁图</h2><img src="'+embed(oldasset['crop_path'])+'"><h2>本次整图上下文</h2><blockquote>'+html.escape(diagjob['caption'])+'</blockquote><img src="'+embed(diagjob['crop_path'])+'">'+table(diagnostic[0]['new_values'],['item_id','status','mean','lo','hi','error_type','locator'])+'</html>'
        (DEST/'旧图上下文诊断.html').write_text(page,encoding='utf8')
    regression=read(OUT/'diagnostics/semantic_regression.json')
    for src,target in [('diagnostics/semantic_regression.json','旧缓存语义键回归.json'),
                       ('newness_identity_audit.json','新样本身份排重核验.json'),
                       ('native_archive_reuse_audit.json','原生文字归档一致性核验.json')]:
        save(DEST/target,read(OUT/src))
    assert all(r['all_exact'] for r in read(OUT/'native_archive_reuse_audit.json'))
    blindvalues=[x for r in reads if not r['diagnostic'] and r['status']=='complete' for x in r['data']['items']]
    planusd=sum(r['cost'] or 0 for r in records if r['provider']=='openai' and r['phase']=='plan')
    readusd=sum(r['cost'] or 0 for r in records if r['provider']=='openai' and r['phase']=='read')
    diagusd=sum(r['cost'] or 0 for r in records if r['provider']=='openai' and r['paper']==diagpid)
    planning_inventory=[]
    for job in jobs:
        result=next((r for r in plans if r['job_id']==job['job_id']),{})
        data=result.get('data',{})
        planning_inventory.append({'paper_id':job['paper_id'],'job_id':job['job_id'],
            'table_figure_id':job['table_figure_id'],'diagnostic':job['diagnostic'],
            'status':result.get('status','missing'),'planned_points':len(data.get('points',[])),
            'unresolved':data.get('unresolved',[]),'excluded_series':data.get('excluded_series',[])})
    save(DEST/'自动图点规划与未解决范围.json',planning_inventory)
    finished=[r for r in standard if r.get('started_utc') and r.get('finished_utc')]
    standard_seconds=(max(datetime.fromisoformat(r['finished_utc']) for r in finished)-min(datetime.fromisoformat(r['started_utc']) for r in finished)).total_seconds() if finished else 0
    phases={}
    for phase in ('plan','read'):
        rr=[r for r in finished if r['phase']==phase]
        phases[phase]={'requests':len(rr),'complete':sum(r['status']=='complete' for r in rr),
            'usd':sum(r['cost_usd'] or 0 for r in rr),
            'wall_seconds':(max(datetime.fromisoformat(r['finished_utc']) for r in rr)-min(datetime.fromisoformat(r['started_utc']) for r in rr)).total_seconds() if rr else 0}
    end=max((datetime.fromisoformat(r['finished_utc']).timestamp() for r in finished),default=0)
    first=min((b['created_at'] for b in batches if b.get('created_at')),default=end)
    coverage={'raw_figure_regions':sum(s.get('raw_figure_regions',0) for s in stats),
        'filtered_target_regions':sum(s.get('filtered_target_regions',0) for s in stats),
        'blind_full_figures':sum(not j['diagnostic'] for j in jobs),
        'blind_planned_slots':sum(len(j['items']) for j in frozen if not j['diagnostic']),
        'blind_read_statuses':dict(collections.Counter(x['status'] for x in blindvalues)),
        'old_diagnostic_cost_usd':diagusd,'plan_cost_usd':planusd,'read_cost_usd':readusd,
        'standard_wall_seconds':standard_seconds,'standard_phases':phases,
        'all_transport_elapsed_seconds':max(0,end-first),'independent_accuracy':None,
        'real_batch_reading_completed':False,'transport':vision['transport'],
        'blind_target_figures_without_planned_points':[r for r in planning_inventory if not r['diagnostic'] and not r['planned_points']]}
    save(DEST/'vision_coverage.json',coverage)
    meanblock=collections.Counter(k for s in stats for k,n in s.get('remaining_mean_blockers',{}).items() for _ in range(n))
    weightblock=collections.Counter(k for s in stats for k,n in s.get('remaining_weighted_blockers',{}).items() for _ in range(n))
    perpaper='\n\n'.join(f"{s['paper_id']}：均值档 {s['mean_pairs']} 对，加权档 {s['weighted_pairs']} 对；正文/表格 {s.get('mean_text_table',0)} 对，图值 {s.get('mean_figure',0)} 对；DeepSeek {s.get('deepseek_requests',0)} 次、¥{s.get('deepseek_cny',0):.4f}；OpenAI ${s.get('openai_plan_usd',0)+s.get('openai_read_usd',0):.5f}。零产出原因：{s.get('zero_reason') or '已有产出'}。" for s in stats)
    batchlines='\n\n'.join(f"{b['phase']}（{b['batch_id']}）：{b['status']}，从创建至终态 {b['total_seconds']} 秒；成功 {b['requests'].get('completed',0)} 条、失败 {b['requests'].get('failed',0)} 条；按回执计费 ${b['cost_usd']:.6f}。" for b in batches)
    partial=sum(s.get('status')!='complete' for s in stats)
    peak_note='峰时估算已超过 ¥800 软停线，因此不能按峰时连续派发到全量结束；需要遵守低谷优先与既有熔断。' if projection['deepseek_2x_cny']>800 else '两档 DeepSeek 估算均低于 ¥800 软停线，实际派发仍受持久化账本约束。'
    report=f'''# 10 篇 Terra 标准接口彩排报告

按用户追加授权，已取消等待中的 Batch，复用已有 DeepSeek 文本/表格结果，使用同一 gpt-6.1-terra 标准 Responses 接口完成本次视觉流程。1,874 篇全量继续冻结。本次没有取得成功的真实 Batch 读图回执，不将标准接口结果记为真实 Batch 验收通过。

固定种子 {policy['seed']}，10 篇新论文含 2 篇 observational_survey、8 篇 field_experiment；排除旧 50 篇与前轮 25 篇，并核验 PDF SHA256、DOI 和标题重复，无换样。使用原 v1.9.0-dev OCR 归档，无 OCR 重跑、Mac Claude Code、人工看新样本改值或生产代码按 paper_id 特判。凭据输入和接口切换属于运行控制，不属于科学数值人工干预。

## 逐篇产出与通过率

均值档 {summary['mean_pairs']} 对，加权档 {summary['weighted_pairs']} 对。具有均值档产出的论文 {summary['papers_with_mean']}/10，具有加权档产出的论文 {summary['papers_with_weighted']}/10。候选配对共 {summary['candidate_pairs']} 条，均值档通过比例 {summary['mean_pair_rate']:.1%}，加权档通过比例 {summary['weighted_pair_rate']:.1%}。候选分母含被阻断的歧义组合，不等于独立效应量数或原文正确率。

{perpaper}

文本 {10-partial}/10 篇完整结束，{partial} 篇部分完成，成功分块已保留。文本请求上限触发后未偷偷增加请求或换样；缺少目标数值与文章资格分开，未因零产出删除主队列文献。处理臂、地点、年份、土层和测量基准的配对仍接受门禁约束。

## 图值与旧例通用规则核验

新样本归档共 {coverage['raw_figure_regions']} 个图框，文本筛选后 {coverage['filtered_target_regions']} 个目标图框，整合成 {coverage['blind_full_figures']} 张完整统计图。自动规划 {coverage['blind_planned_slots']} 个固定 item_id，读值状态：{packed(coverage['blind_read_statuses'])}。全部通过本次图像从零规划，没有使用旧视觉数值；模糊、重叠、无法定位的点保留空值和具体原因。

旧语义键缓存回归由 0 对恢复为 {regression['mean_pairs']} 对均值档，0 新增 API 费用，原数值未改。旧图诊断另计 ${diagusd:.6f}，不计入新 10 篇成绩或全量均摊成本。原局部图已含面板标题与 Obs/Mod 图例，不能直接断言旧失败来自标题缺失。新规则使用同一整图的相邻面板上下文，诊断规划及读值见《旧图上下文诊断.json》和便携对照页；自动成功不能替代原图真值核验。

规划未解决/失败记录：{packed(vision.get('planning_errors',[]))}。视觉请求状态：{packed(vision.get('reading_statuses',{}))}。

已被文本筛为目标图、但规划没有产生点位的范围：{packed(coverage['blind_target_figures_without_planned_points'])}。这是需要复核的覆盖缺口，不能仅因请求成功就记为已完整提取；全部逐图规划说明见《自动图点规划与未解决范围.json》。

## 时间与实际用量计费

DeepSeek 共 {summary['deepseek_calls']} 次，篇均 {summary['deepseek_calls']/10:.1f} 次，耗时 {text['wall_seconds']/60:.2f} 分钟；按实际用量计费 ¥{cost['deepseek_cny']:.6f}。相同用量按 1× 低谷为 ¥{sum(s.get('deepseek_1x_cny',0) for s in stats):.6f}，2× 峰时为 ¥{sum(s.get('deepseek_2x_cny',0) for s in stats):.6f}。每篇最多 12 次请求、¥1，默认正文整块与单张表整块；真实截断或校验失败才二分。价格与时段依据 [DeepSeek 官方价格表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing)。

标准 Terra 规划 {phases['plan']['requests']} 次，成功 {phases['plan']['complete']} 次，${phases['plan']['usd']:.6f}，墙钟 {phases['plan']['wall_seconds']/60:.2f} 分钟；标准读值 {phases['read']['requests']} 次，成功 {phases['read']['complete']} 次，${phases['read']['usd']:.6f}，墙钟 {phases['read']['wall_seconds']/60:.2f} 分钟。标准接口从首次请求至末次回执共 {standard_seconds/60:.2f} 分钟，包含两阶段之间固定点位冻结和计数准备，使用 2 个视觉并发位。

此前真实 Batch 的等待与取消记录如下，仍计入本轮实际耗时与账本：

{batchlines}

从首个 Batch 创建至末次标准接口回执，总经历 {coverage['all_transport_elapsed_seconds']/60:.2f} 分钟。不能用标准接口的分钟级时间代替 Batch 排队耗时，也不能声称本轮验证了 Batch 完成速度。

OpenAI 本轮累计 ${cost['openai_usd']:.6f}，规划合计 ${planusd:.6f}、读值合计 ${readusd:.6f}，包含旧图诊断与全部取消/重试费用。金额按原始 API 用量回执乘对应 Standard 或 Batch 费率逐条计算，Standard 未套用 50% 折扣；未取得账户后台账单，account_invoice_verified=false。[Terra 官方价格](https://developers.openai.com/api/docs/models/gpt-6.1-terra)；[Batch 文档](https://developers.openai.com/api/docs/guides/batch)。

人民币参考合计 ¥{cost['actual_cny_reference']:.4f}，采用历史参考汇率 6.6825，非银行卡结算汇率。按保守汇率 8，并计入所有未知费用的预占上界，为 ¥{cost['maximum_cny']:.4f}。未结清项 {cost['unsettled']} 条，OpenAI 上界 ${cost['openai_maximum_usd']:.6f}。DeepSeek ≤¥8、OpenAI ≤$0.80、总计 ≤¥15 三项限制均未突破。

## 1,874 篇预算更新与验收边界

按总体 1,740 篇 field_experiment、134 篇 observational_survey 分层加权，本轮强度推算 DeepSeek 1× 低谷 ¥{projection['deepseek_1x_cny']:.2f}，2× 峰时 ¥{projection['deepseek_2x_cny']:.2f}。OpenAI 若走 Standard 为 ${projection['openai_standard_usd']:.2f}；按官方 50% Batch 费率折算为 ${projection['openai_batch_usd']:.2f}，加 15% 余量为 ${projection['openai_15pct_contingency_usd']:.2f}。Batch 金额是基于本次用量的价格外推，不是已经完成的 Batch 实付账单。

{peak_note}

该估算只覆盖本次实际处理强度；未完成文本、图点规划遗漏、未解析曲线和后续重试会增加成本，不能用低成本证明全量覆盖完整。文本理想 12 并发为 {projection['deepseek_ideal_12way_hours']:.2f} 小时，20 并发为 {projection['deepseek_ideal_20way_hours']:.2f} 小时，不含低谷窗口等待。Batch 排队没有可用的完成样本，暂不提供伪精确全量完成时间。

全量独立账本保持零派发。DeepSeek ¥800 停止常规派发、¥1,000 硬停；OpenAI $90 停止常规派发、$100 硬停。未知费用继续占用最高额度，重启不清零。仅本轮 10 篇按用户追加授权切到 Standard，全量仍冻结，未自动更改全量 Batch 路线。

均值档阻断：{packed(dict(meanblock))}。均值已通过记录的加权阻断：{packed(dict(weightblock))}。等土质量 SOC、原始与经济调整产量、不同精度的重复报告需要保留区分，不能强行选择一个值解除冲突。缺少原文 SD/SE、独立 n 或配对协方差仍如实阻断。

## 交付范围

五张核心表、一级配对.csv、management_joined.csv、10篇逐篇盘点.csv、逐请求账单、Batch 取消回执、Standard 用量回执和 5 篇便携 HTML 原图表复核页已提供。逐行保留物理页、图表号、原文引文及 PDF SHA256，HTML 原图内嵌可离线打开。

所有结果 source_accuracy_verified=false、analysis_ready=false。固定 ID、模型一致和自动门禁通过均不等于原文科学准确性通过。本轮在报告点停下，不启动全量。
'''
    reportname='10篇Terra标准接口彩排报告.md';(DEST/reportname).write_text(report,encoding='utf8')
    for name in ('text_summary.json','vision_summary.json','run_policy.json','blind10_manifest.json',
                 'standard_switch_authorization.json','standard_switch_budget_preflight.json',
                 'planning_errors.json','standard_progress.json'):
        shutil.copyfile(OUT/name,DEST/name)
    receipts=DEST/'provider_receipts';receipts.mkdir(exist_ok=True)
    for p in (OUT/'batches').glob('*/batch_receipt.json'):shutil.copyfile(p,receipts/(p.parent.name+'_batch_receipt.json'))
    for p in (OUT/'standard_requests').glob('*/provider_receipt.json'):shutil.copyfile(p,receipts/(p.parent.name+'.json'))
    save(DEST/'code_manifest.json',{'files':{str(p.relative_to(ROOT)):sha256(p) for p in (ROOT/'tools/production_extraction_v3').glob('*.py')},'utc':utc(),'paper_id_specific_branches':False,'paid_full_requests':0})
    (OUT/'STOP_NEW_REQUESTS').write_text('Rehearsal finished under authorized Standard switch; full 1874 remains frozen.\n',encoding='utf8')
    archive=OUT/'10篇Terra标准接口彩排交付包_20261124.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(DEST.rglob('*')):
            if p.is_file():z.write(p,p.relative_to(DEST))
    manifest={'archive':str(archive),'sha256':sha256(archive),'bytes':archive.stat().st_size,
              'summary':summary,'cost':cost,'full_1874_frozen':True,'utc':utc(),
              'report_relative':'delivery/'+reportname,'actual_transport':vision['transport']}
    save(OUT/'delivery_manifest.json',manifest)
    print(packed({'archive':str(archive),'summary':summary,'cost':cost,'projection':projection,'vision':coverage}))


if __name__=='__main__':main()
