"""Five core tables, Level-1 exports, reproducible review packet and measured report."""
import copy,csv,html,random,shutil
from collections import Counter,defaultdict
from datetime import datetime
from pathlib import Path
from common import *
from gate import build_pairs,deduplicate
from sources import figure_image

def csv_write(path,rows,base=()):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);keys=list(dict.fromkeys(list(base)+[k for r in rows for k in r]))
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=keys);w.writeheader()
        for row in rows:w.writerow({k:packed(v) if isinstance(v,(dict,list)) else v for k,v in row.items()})

def sources_columns(r):
    r=copy.deepcopy(r);ev=r.get('provenance',[])
    r['source_pdf_pages']=sorted({e['physical_page'] for e in ev if e.get('physical_page')})
    r['source_quotes']=[e['quote'] for e in ev];r['human_verification_status']='not_reviewed';r['analysis_ready']=False
    return r

def make_review(rows,stats,pairs,allobs):
    dest=OUT/'delivery/review_html';dest.mkdir(parents=True,exist_ok=True);rng=random.Random(20261124);by={r['paper_id']:r for r in rows};eligible=[s for s in stats if s['paper_id'] in by];chosen=[]
    for label,pred,n in [('survey',lambda s:s['study_design_class']=='observational_survey',2),('figure',lambda s:s['figure_observations']>0,3),('table',lambda s:s['table_observations']>0,3)]:
        pool=sorted([s['paper_id'] for s in eligible if pred(s) and s['paper_id'] not in chosen]);chosen+=rng.sample(pool,min(n,len(pool)))
    pool=sorted(s['paper_id'] for s in eligible if s['paper_id'] not in chosen);chosen+=rng.sample(pool,min(9-len(chosen),len(pool)));rng.shuffle(chosen)
    save(dest/'selection.json',{'seed':20261124,'papers':chosen,'method':'random survey 2, figure 3, table 3, fill to 9 without replacement','ground_truth_completed':False})
    def esc(x):return html.escape(str(x if x is not None else '未报告'))
    style='<style>body{font:16px/1.65 system-ui;margin:28px auto;max-width:1450px;padding:0 18px;color:#18283a;background:#f5f7fb}article,section{background:white;padding:24px;margin:20px 0;border:1px solid #dce4ec;border-radius:12px}h1,h2,h3{line-height:1.3}table{border-collapse:collapse;width:100%;font-size:13px}td,th{border:1px solid #dde4eb;padding:8px;vertical-align:top;overflow-wrap:anywhere}th{background:#edf2f8}img{max-width:100%;height:auto}blockquote{border-left:4px solid #8aabc8;margin:10px 0;padding-left:12px}code{overflow-wrap:anywhere}.split{display:grid;grid-template-columns:1fr 1fr;gap:20px}small{color:#536779}a{color:#1963a2}@media(max-width:1000px){.split{display:block}}@media print{article{break-before:page}body{max-width:none}}</style>'
    index=['<!doctype html><meta charset="utf-8">'+style,'<h1>25 篇盲测：9 篇来源复核包</h1><p>本包供人工核验，尚未形成独立人工金标准。引文定位和模型一致不能证明数值正确。复核不回写本次盲测结果。先核对处理、年份/土层、单位和误差类型，再核对均值及独立 n。</p>']
    for pid in chosen:
        paper=by[pid];bundle=read(OUT/'papers'/pid/'source_bundle.json');folder=OUT/'papers'/pid;inv=read(folder/'inventory.json') if (folder/'inventory.json').exists() else {};observations=[o for o in allobs if o['paper_id']==pid];pp=[p for p in pairs if p['paper_id']==pid]
        sections=['<!doctype html><meta charset="utf-8">'+style,f'<h1>{esc(paper["title"])}</h1>',f'<p>{esc(pid)} · {esc(paper["sample_design"])} · PDF SHA256 <code>{esc(paper["pdf_sha256"])}</code></p>',f'<p><a href="{Path(paper["pdf_path"]).as_uri()}">原始 PDF</a> · <a href="index.html">返回目录</a></p>','<p>□ 处理定义正确　□ 数值正确　□ 单位与误差正确　□ 独立 n 正确　□ 配对年份/土层正确</p>']
        for region in ['body']+[a['region_id'] for a in bundle['assets'] if a['kind'] in ('table','figure')]:
            obs=[o for o in observations if o.get('source_region_id')==region];asset=next((a for a in bundle['assets'] if a['region_id']==region),None)
            plan=next((a for a in inv.get('assets',[]) if a['region_id']==region),{})
            if not obs and plan.get('action') not in ('read_figure','extract_table'):continue
            sections.append(f'<section><h2>{esc(region)} · {esc(plan.get("table_figure_id","正文"))}</h2><p>{esc(plan.get("caption",""))}</p>')
            if asset:
                try:
                    crop,_=figure_image(bundle,asset);image_name=pid+'_'+region+'.png';shutil.copyfile(crop,dest/image_name)
                    sections.append(f'<div class="split"><div><p>原 PDF 物理页 {asset["physical_page"]}，原裁切：</p><a href="{image_name}"><img loading="lazy" src="{image_name}" alt="原始图表裁切"></a></div><div>')
                except Exception as exc:sections.append('<p>裁切暂不可用：'+esc(type(exc).__name__)+'</p><div class="split"><div></div><div>')
            sections.append('<table><tr><th>处理/结局/时空</th><th>原值及误差</th><th>溯源与状态</th></tr>')
            for o in obs:
                ev=''.join(f'<blockquote>物理页 {esc(e.get("physical_page"))}，{esc(e.get("location"))}<br>{esc(e.get("quote"))}</blockquote>' for e in o.get('provenance',[]))
                sections.append('<tr><td>'+esc(o['arm_id'])+'<br>'+esc(o['outcome_metric'])+'<br>'+esc(o['measurement_year'])+' '+esc(o['season_label'])+'<br>'+esc(o['soil_depth_top_cm'])+' 至 '+esc(o['soil_depth_bottom_cm'])+' cm</td><td>'+esc(o['mean_value'])+' '+esc(o['unit_reported'])+'<br>'+esc(o['uncertainty_type'])+': '+esc(o['uncertainty_value'])+'<br>n='+esc(o['independent_n'])+'<br>图读数区间 '+esc(o['reading_interval_low'])+' 至 '+esc(o['reading_interval_high'])+'</td><td>'+ev+'<small>'+esc(o.get('visual_locator',''))+'<br>'+esc(o.get('quality_flags',[]))+'</small></td></tr>')
            sections.append('</table>'+('</div></div>' if asset else '')+'</section>')
        sections.append('<section><h2>本篇配对门禁</h2><table><tr><th>配对</th><th>均值档</th><th>加权档</th><th>阻断原因</th></tr>')
        for p in pp:sections.append(f'<tr><td>{esc(p["pair_id"])}<br>{esc(p["outcome_metric"])} {esc(p["year"])}</td><td>{esc(p["mean_tier_pass"])}</td><td>{esc(p["weighted_tier_pass"])}</td><td>{esc(p["weighted_blockers"])}</td></tr>')
        sections.append('</table></section>');(dest/f'{pid}.html').write_text('\n'.join(sections),encoding='utf8')
        index.append(f'<article><h2><a href="{pid}.html">{esc(paper["title"])}</a></h2><p>{esc(paper["sample_design"])} · {len(observations)} 条观测 · {len(pp)} 个候选配对</p></article>')
    (dest/'index.html').write_text('\n'.join(index),encoding='utf8');return chosen

def main():
    manifest=read(OUT/'blind25_manifest.json');rows=manifest['papers'];delivery=OUT/'delivery';delivery.mkdir(exist_ok=True)
    tables={k:[] for k in ['papers','experiments','treatment_arms','arm_observations','comparisons']};pairs=[];management=[];stats=[];receipts=Budget().records();allobs=[];duplicates=[]
    for r in rows:
        pid=r['paper_id'];folder=OUT/'papers'/pid;done=read(folder/'text_done.json') if (folder/'text_done.json').exists() else {};inv=read(folder/'inventory.json') if (folder/'inventory.json').exists() else None
        raw=[]
        for name in ['text_observations.json','figure_observations.json']:
            if (folder/name).exists():raw.extend(read(folder/name))
        obs,dups=deduplicate(raw);duplicates.extend(dups);allobs.extend(obs);pp=build_pairs(pid,inv,obs) if inv else [];pairs.extend(pp)
        if inv:
            tables['papers'].append(sources_columns({**inv['paper'],'paper_id':pid,'full_text_file':r['pdf_path']}))
            for group in ['experiments','treatment_arms','comparisons']:
                tables[group].extend(sources_columns({**x,'paper_id':pid}) for x in inv[group])
            tables['arm_observations'].extend(sources_columns(o) for o in obs)
            arms={a['arm_id']:a for a in inv['treatment_arms']}
            for p in pp:management.append({**p,'treatment_management':arms[p['treatment_arm_id']]['management'],'control_management':arms[p['control_arm_id']]['management']})
        else:tables['papers'].append({'paper_id':pid,'title':r['title'],'study_design_class':r['sample_design'],'source_pdf_sha256':r['pdf_sha256'],'full_text_file':r['pdf_path'],'extraction_status':done.get('status'),'analysis_ready':False,'source_accuracy_verified':False})
        costs=[c for c in receipts if c['paper_id']==pid and not c['phase'].startswith('ingress')];vr=[read(p) for p in (folder/'vision_results').glob('*.json')] if (folder/'vision_results').exists() else []
        blockers=Counter(b for p in pp for b in p['weighted_blockers']);mean=sum(p['mean_tier_pass'] for p in pp);weighted=sum(p['weighted_tier_pass'] for p in pp)
        stats.append({'paper_id':pid,'title':r['title'],'study_design_class':inv['paper']['study_design_class'] if inv else r['sample_design'],'sample_design_class':r['sample_design'],'text_status':done.get('status','not_started'),'candidate_pairs':len(pp),'mean_tier_pairs':mean,'weighted_tier_pairs':weighted,'tillage_only_mean_pairs':sum(p['mean_tier_pass'] and p['contrast_class']=='tillage_only' for p in pp),'joint_mean_pairs':sum(p['mean_tier_pass'] and p['contrast_class']=='joint_intervention' for p in pp),'unclear_management_mean_pairs':sum(p['mean_tier_pass'] and p['contrast_class']=='unclear' for p in pp),'text_table_mean_pairs':sum(p['mean_tier_pass'] and p['data_location_type']=='table_or_text' for p in pp),'figure_mean_pairs':sum(p['mean_tier_pass'] and p['data_location_type']=='figure' for p in pp),'text_observations':sum(o['data_location_type']=='text' for o in obs),'table_observations':sum(o['data_location_type']=='table' for o in obs),'figure_observations':sum(o['data_location_type']=='figure' for o in obs),'figures_before_filter':done.get('figures_before_filter',0),'target_figures_after_filter':done.get('target_figures_after_filter',0),'vision_jobs_complete':sum(v['status']=='complete' for v in vr),'vision_jobs_failed':sum(v['status']!='complete' for v in vr),'text_wall_seconds':done.get('seconds',0),'vision_request_seconds':sum(v.get('luna_seconds',0)+v.get('terra_seconds',0) for v in vr),'deepseek_cny':sum(c['actual_cny'] or 0 for c in costs if c['provider']=='deepseek'),'vision_usd':sum(c['usd'] or 0 for c in costs if c['provider']=='openai'),'vision_cny_reference':sum(c['actual_cny'] or 0 for c in costs if c['provider']=='openai'),'router_vision_usd':sum(v.get('route_usd',0) for v in vr),'comparison_extra_usd':sum(v.get('comparison_extra_usd',0) for v in vr),'zero_output_reason':None if mean else ('; '.join(blockers) if pp else done.get('reason') or done.get('error') or 'no_exact_compatible_comparison_pair'),'blocker_counts':dict(blockers),'source_accuracy_verified':False,'analysis_ready':False})
    for table,data in tables.items():
        # Paper namespaces are part of every composite key; no cross-paper local ID joins.
        for x in data:
            for key in ['experiment_id','arm_id','comparison_id','treatment_arm_id','control_arm_id']:
                if key in x and x[key]:x[key+'_local']=x[key];x[key]=x['paper_id']+':'+x[key]
        csv_write(delivery/'core_tables'/f'{table}.csv',data,('paper_id',))
    csv_write(delivery/'一级配对.csv',pairs,('pair_id','paper_id','mean_tier_pass','weighted_tier_pass'));csv_write(delivery/'management_joined.csv',management,('pair_id','paper_id'));csv_write(delivery/'25篇一级盘点.csv',stats,('paper_id','title'))
    save(delivery/'core_tables.json',tables);save(delivery/'duplicate_source_rows.json',duplicates)
    review=make_review(rows,stats,pairs,allobs)
    blockers=Counter(x for p in pairs for x in p['weighted_blockers']);costs=defaultdict(float)
    for r in receipts:costs[r['provider']+('入口' if r['phase'].startswith('ingress') else '提取')]+=r['actual_cny'] or 0
    strata={}
    accepted=[r for r in read(STAGE1/'delivery/全部2789篇结构化判定.json') if r['cohort']=='main'];counts=Counter(r['decision']['study_design_class'] for r in accepted)
    for design,count in counts.items():
        group=[s for s in stats if s['sample_design_class']==design]
        if group:strata[design]={'population':count,'sample':len(group),'text_cny_per_paper':sum(s['deepseek_cny'] for s in group)/len(group),'vision_router_usd_per_paper':sum(s['router_vision_usd'] for s in group)/len(group),'text_seconds_per_paper':sum(s['text_wall_seconds'] for s in group)/len(group),'vision_seconds_per_paper':sum(s['vision_request_seconds'] for s in group)/len(group),'filtered_figures_per_paper':sum(s['target_figures_after_filter'] for s in group)/len(group)}
    projected_text=sum(s['population']*s['text_cny_per_paper'] for s in strata.values());projected_vision=sum(s['population']*s['vision_router_usd_per_paper']*FX_ACTUAL for s in strata.values())
    textsummary=read(OUT/'text_run_summary.json') if (OUT/'text_run_summary.json').exists() else {};visionsummary=read(OUT/'vision_run_summary.json') if (OUT/'vision_run_summary.json').exists() else {};jobs=visionsummary.get('jobs',[]);comparisons=[j for j in jobs if j.get('comparison_paper') and j.get('comparison',{}).get('comparable')];matched=[m for j in comparisons for m in j['comparison']['matched_rows']]
    summary={'papers':25,'candidate_pairs':len(pairs),'mean_tier_pairs':sum(p['mean_tier_pass'] for p in pairs),'weighted_tier_pairs':sum(p['weighted_tier_pass'] for p in pairs),'papers_with_mean_pairs':sum(s['mean_tier_pairs']>0 for s in stats),'papers_with_weighted_pairs':sum(s['weighted_tier_pairs']>0 for s in stats),'figures_before':sum(s['figures_before_filter'] for s in stats),'figures_filtered':sum(s['target_figures_after_filter'] for s in stats),'blockers':dict(blockers),'api_cost_cny_reference':dict(costs),'budget':Budget().totals(),'text_wall_seconds':textsummary.get('started_to_finished_seconds'),'vision_wall_seconds':visionsummary.get('wall_seconds'),'vision_comparison_papers':len(set(j['paper_id'] for j in comparisons)),'vision_comparison_figures':len(comparisons),'vision_matched_rows':len(matched),'vision_interval_overlap_rows':sum(m['intervals_overlap'] is True for m in matched),'vision_independent_accuracy':None,'vision_comparison_direct_usd':sum(j.get('terra_usd',0) for j in comparisons),'vision_comparison_router_usd':sum(j.get('route_usd',0) for j in comparisons),'review_papers':review,'projection_1877':{'strata':strata,'text_cny':projected_text,'vision_router_cny_reference':projected_vision,'total_cny_reference':projected_text+projected_vision,'text_hours_at_12_workers_ideal':sum(s['population']*s['text_seconds_per_paper'] for s in strata.values())/12/3600,'vision_hours_at_4_workers_upper_route_and_comparison':sum(s['population']*s['vision_seconds_per_paper'] for s in strata.values())/4/3600,'provisional_sample_based':True,'full_batch_started':False},'source_accuracy_verified':False,'analysis_ready':False}
    save(delivery/'summary.json',summary);csv_write(delivery/'API费用明细.csv',[{k:v for k,v in r.items() if k!='audit'} for r in receipts]);save(delivery/'25篇逐篇完整盘点.json',stats)
    rate=lambda n,d:f'{n/d:.1%}' if d else '不适用'
    report=f'''# 25 篇生产提取盲测报告

固定种子 20261124，20 篇 field_experiment、5 篇 observational_survey。排除旧 50 篇的 PDF SHA256；未按提取表现换样。复用 v1.9.0-dev 归档，未重跑表格 OCR。DeepSeek 文本 12 并发、high；视觉只接收文字筛选后的图块，Luna/ Terra 均为 medium。未启动全量 1,877 篇。

## 一级盘点

共 {len(pairs)} 个精确匹配候选配对。均值档通过 {summary['mean_tier_pairs']} 个（候选中 {rate(summary['mean_tier_pairs'],len(pairs))}），加权档通过 {summary['weighted_tier_pairs']} 个（候选中 {rate(summary['weighted_tier_pairs'],len(pairs))}）。有均值档产出的论文 {summary['papers_with_mean_pairs']}/25，有加权档产出的论文 {summary['papers_with_weighted_pairs']}/25。分母仅为已建立候选，不能解释为全文召回率或正确率。

归档图框 {summary['figures_before']} 个，文本筛选后目标图 {summary['figures_filtered']} 个。逐篇纯耕作/联合干预、表格/图值、零产出原因见 `25篇一级盘点.csv`。未明确共同管理的比较保留 unclear；调查独立 n 不默认为重复小区数；配对调查缺协方差时阻断加权档。变化量、零基线与非正均值不进入 logRR 候选。此处未计算项目效应量。

主要阻断分布：{packed(dict(blockers))}。

## 视觉路由比较

随机比较 {summary['vision_comparison_papers']} 篇、{summary['vision_comparison_figures']} 个目标图。Luna 和 Terra 独立读取同一图，未把 Luna 数值传给 Terra。语义键可唯一匹配的数值 {len(matched)} 个，其中读数区间重合 {summary['vision_interval_overlap_rows']} 个。它们仅反映模型一致性；本次没有人工金标准，不能据此报告真实精度或宣布最优模型。直接 Terra 比较成本 ${summary['vision_comparison_direct_usd']:.6f}，两级路由相同子集成本 ${summary['vision_comparison_router_usd']:.6f}。未匹配行、误差类型和模糊图仍需原图核验。

## 耗时与费用

文本阶段墙钟 {((summary['text_wall_seconds'] or 0)/60):.2f} 分钟；视觉阶段墙钟 {((summary['vision_wall_seconds'] or 0)/60):.2f} 分钟。逐篇耗时和 API 明细已随包提供。入口复核及提取全部纳入本次硬预算，费用分项人民币参考值：{packed(dict(costs))}。

本次累计参考人民币费用 {Budget().totals()['actual_cny']:.6f} 元；预算计费 {Budget().totals()['budget_charge_cny']:.6f} 元，硬上限 80 元。DeepSeek 依实际 token/缓存和时段定价计费；OpenAI 保存美元原额，按 6.6825 折算用于报告，预算按 8 元/美元预占。参考折算不是银行卡结算账单。

按签收主队列的研究设计构成分层外推 1,877 篇，文本约 {projected_text:.2f} 元、两级图值约 {projected_vision:.2f} 元，合计约 {projected_text+projected_vision:.2f} 元。小样本图量、失败和重试会影响外推；详见 summary.json。均为估算，未执行全量。

## 复核范围与交付

仅保留五张科学核心表；一级配对及 management_joined 是核心表派生交付。每条记录保存物理页、原句、表图位置与 PDF SHA256。原值和标准化值分开；单位转换后 SD 按系数、方差按系数平方转换。来源定位、结构验证与配对成功不等于原文数值正确。当前 source_accuracy_verified=false、analysis_ready=false。

随机 9 篇的 HTML 来源复核包含原图表裁切及逐行抄录，入口为 review_html/index.html。本轮没有人工修正盲测观测。入口通用复核结果见 ingress_results.json；阶段1签收清单及副队列未修改。归档不足的未抽中篇须在正式生产前按原 v1.9.0-dev 流程补齐。

价格依据：[DeepSeek官方](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)、[Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra)、[Luna](https://developers.openai.com/api/docs/models/gpt-6-luna)。汇率参考：[中国银行牌价](https://www.boc.cn/sourcedb/whpj/index_1.html)，2026-11-24 21:33:33。
'''
    (delivery/'盲测报告.md').write_text(report,encoding='utf8');print(packed(summary))

if __name__=='__main__':main()
