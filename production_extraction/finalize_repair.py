"""Freeze completed repair artifacts and make a portable review package."""
import collections,html,re,shutil,zipfile
from datetime import datetime
from common import *
from offline_replay import csv_write
from bs4 import BeautifulSoup

def main():
    dest=OUT/'delivery';offline=read(OUT/'step1_offline/summary.json');combined=read(dest/'combined_summary.json');v=read(dest/'vision_metrics.json');p=read(dest/'full1874_budget_projection.json');records=Budget().records();cost=Budget().totals()
    assert cost['inflight']==cost['unknown_requests']==0 and cost['openai_usd']<=1 and cost['actual_cny']<=15
    ds=[r for r in records if r['provider']=='deepseek'];vs=[r for r in records if r['provider']=='openai'];dscost=sum(r['actual_cny'] for r in ds);vcost=sum(r['actual_cny'] for r in vs)
    dsseconds=(max(datetime.fromisoformat(r['ended']) for r in ds)-min(datetime.fromisoformat(r['started']) for r in ds)).total_seconds()
    perpaper=[]
    for pid in sorted({r['paper_id'] for r in records}):
        d=[r for r in records if r['paper_id']==pid];a=[r for r in d if r['provider']=='deepseek'];b=[r for r in d if r['provider']=='openai']
        perpaper.append({'paper_id':pid,'deepseek_calls':len(a),'deepseek_cny':sum(r['actual_cny'] for r in a),'openai_calls':len(b),'openai_usd':sum(r['usd'] for r in b),'openai_cny_reference':sum(r['actual_cny'] for r in b),'api_window_seconds':(max(datetime.fromisoformat(r['ended']) for r in d)-min(datetime.fromisoformat(r['started']) for r in d)).total_seconds()})
    csv_write(dest/'逐篇新增费用与耗时.csv',perpaper)
    focus=[r for r in read(OUT/'step1_offline/papers.json') if r['weighted_pairs'] or r['old_candidate_pairs']>r['candidate_pairs']]
    csv_write(dest/'离线重点门禁与分层核验.csv',focus)
    reg=next(r for r in read(OUT/'registry_repair_summary.json')['papers'] if r['status']=='complete');regpid=reg['paper_id'];finalobs=read(OUT/'papers'/regpid/'text_observations.json');marginal=[r for r in finalobs if r['is_marginal_mean'] is True]
    csv_write(dest/'边际均值处理绑定核验.csv',marginal)
    # Preserve the original offline evidence and numerical state separately.
    step=dest/'step1_offline';step.mkdir(exist_ok=True)
    for name in ('25篇离线回放盘点.csv','一级配对.csv','management_joined.csv','summary.json','source_receipt_hashes.json'):
        shutil.copyfile(OUT/'step1_offline'/name,step/name)
    texts=read(dest/'paper_summary.json');paid=set(read(OUT/'task_scope.json')['text_retest_ids']);paidtext='；'.join(f"{r['paper_id']}：{r.get('mean_pairs',0)} 对均值档、{r.get('weighted_pairs',0)} 对加权档" for r in texts if r['paper_id'] in paid)
    weightedtext='；'.join(f"{r['paper_id']} 为 {r['mean_pairs']} / {r['weighted_pairs']} 对" for r in focus if r['weighted_pairs'])
    zerotext='；'.join(f"{r['paper_id']} 已恢复 {r['observations']} 条结构化观测" for r in texts if r['paper_id'] in paid and r.get('candidate_pairs')==0)
    report=f'''本轮按两步完成，1,877 篇签收主队列继续冻结，1,874 篇生产入口未启动。没有重跑全部 25 篇，没有重跑表格 OCR，没有修改原盲测目录和原 OCR 归档。

第一步只回放缓存，新增 API 费用 0 元。原来 137 / 0 对的均值档 / 加权档现为 {offline['new_mean_pairs']} / {offline['new_weighted_pairs']} 对，覆盖 {offline['papers_with_mean']} 篇有均值配对论文、{offline['papers_with_weighted']} 篇有加权配对论文。地点、轮作交互层和分组均值按原表区分后，候选配对从 1,102 降到 {offline['new_candidate_pairs']}。回放用时 {offline['seconds']:.2f} 秒；原观测数值、原误差、原 n、原始计量标记以及缓存文件 SHA256 均未改动。

引文匹配仅容忍排版差异，包括连字符、破折号、乘号、空白、换行和经约束的 PDF 字体控制符。保留数字、数值正负号及真实文字差异；“include / included”这类词语差异仍记录不匹配。若气候描述引文有文字误差，但独立的试验设计及重复数引文已定位，只解除该附属引文对核心设计证据的连带阻断，不把错误引文改写成通过。

SE 与独立 n 分开诊断，SE 缺少 n 时标记 SE_requires_independent_n；不再误报误差类型不支持。已明确 independent_units_per_arm 的裂区允许使用对应每处理独立 n，不用总小区数或技术重复替代。正均值且非变化量的观测不因 is_baseline_zero=null 被剔除；真实非正值、明确零基线及变化量的限制保留。重点加权论文结果：{weightedtext}。原 54 个候选中包含跨轮作混配的论文最终为 36 个真实候选，不能把 54 全部当成真实加权对。

第二步只对指定 3 篇做文本补测，Schema 回吐与截断问题通过拆分元数据任务、数据模板、严格本地校验和递归拆块恢复。实际输出截断后不再原样重复大请求，最深拆分 5 层，已完成回执直接复用。最终逐篇结果为：{paidtext}。零配对论文：{zerotext}，但地点/分层、指标及测量基准的模型表达仍不一致，尚无同键候选配对；这属于剩余通用语义归一问题，不将“Schema 完成”算成“可用于 Meta”。

36 条原未绑定观测来自因子主效应的边际均值。自动扩展 6 个边际处理、2 个真实边际耕作对比，并按原表重新提取，最终保留 {len(marginal)} 条已绑定边际均值。没有把它们塞入某个完整施肥与耕作组合，也没有推算边际 n。另有 3 个分块从参考表头重复抄值，已增加“当前目标行必须含对应数值引文”的校验，限定重试后移除了 48 条重复扩出的记录。最终全部 25 篇的缓存合并库无未定义处理编号，均值档为 {combined['mean_pairs']} 对，加权档为 {combined['weighted_pairs']} 对。此处 330 / 44 是加入 3 篇付费文本补测后的数目，不能与 0 费用的 283 / 44 混报。

图值对照实验固定随机种子 20261124，6 篇、12 张图、258 个 item_id。清单从已有回执的非数值元数据生成，旧均值、误差值和旧视觉读数定位语句均未回传。两个模型使用完全相同的点位清单；请求只包含裁切图、图注、精简处理表及当次点位，没有整篇正文。12 张图均完成，258 / 258 个 ID 一致；Luna 读出 232 个点，Terra 读出 209 个点，207 个点双方均可读且单位一致。其中 166 / 207（80.2%）读数相差不超过 5%，173 / 207（83.6%）读数区间重叠。这是模型间一致性，不是独立原图真值准确率。

升级规则只看具体点：模糊、重叠、可见误差棒不清，或读数区间全宽超过绝对均值的 10%。缺 n、误差类型未注明、无误差棒、文字引文问题不触发视觉升级。实际触发 84 / 258 个点（32.6%），涉及 6 / 12 张图（50%）。仍有 15 个未触发升级的可比点在两模型之间相差超过 5%，所以不能凭 Luna 自报清晰就把两级路线当作已验收的生产默认方案。代码的两级接口只发送被标记的 item_id；本次为同键比较而对所有点运行两模型，子集升级费用没有另行实测，报告给出整张疑难图 Terra 费用作为保守上界。

同一批图的 Terra 输入 token 合计从 166,574 降到 81,624，减少 51.0%；新请求平均 3,548.9 input tokens。大图按每次最多 16 个点拆为 23 个请求，每个模型各 23 次，已经把重复传图的成本计入。Luna 实测费用 ${v['luna_usd']:.6f}，Terra 实测 ${v['terra_usd']:.6f}，合计 ${cost['openai_usd']:.6f}。图值墙钟时间 {v['wall_seconds']/60:.2f} 分钟，含两个模型的对照调用。

新增调用共 {len(records)} 次，其中 DeepSeek {len(ds)} 次、{dscost:.6f} 元；OpenAI {len(vs)} 次、${cost['openai_usd']:.6f}，按原试验汇率参考 6.6825 折合 {vcost:.6f} 元。总计 {cost['actual_cny']:.6f} 元。DeepSeek 首次到最后回执的时间窗口为 {dsseconds/60:.2f} 分钟，包含分块恢复；两个供应商有并行时间，不能简单相加。费用按供应商回执用量乘官方单价核算，人民币换算不是银行卡结算账单。没有未知计费请求或在途预留。总费用 15 元、OpenAI 1 美元两个硬限制均通过；预算层按 8 元/美元保守记账为 {cost['budget_charge_cny']:.6f} 元。

OpenAI 官方模型页均列明 Terra、Luna 支持 Batch，Batch 为 Standard 的 50%，官方批次完成窗口为 24 小时：[Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra)、[Luna](https://developers.openai.com/api/docs/models/gpt-6-luna)、[Batch 指南](https://developers.openai.com/api/docs/guides/batch)。本轮实际测试的是标准 Responses 调用，Batch 折扣已核实文档但没有提交真实 Batch 作业。

以原 25 篇筛出 39 张图的密度推算，1,874 篇约需处理 2,923 张图。按此次同键点位密度与实测费用，Terra 直接读图 Standard 约 ${p['direct_terra_standard_usd']:.2f}，Batch 约 ${p['direct_terra_batch_usd']:.2f}；另预留 5 美元用于自动点位清单、10 美元用于连接及失败重试，Batch 预算约 ${p['direct_terra_batch_with_reserves_usd']:.2f}。两级路由 Batch 的保守费用加相同预留约 ${p['router_batch_with_reserves_upper_usd']:.2f}，其质量仍待原图核验。作为本轮之后的候选预算方案，优先考虑直接 Terra Batch，避免把未经验证的自信读数作为默认放行依据。

若沿用本次图点密度，把每个请求按 max_output_tokens 的最高可能费用预留，Batch 加上述 15 美元预留为 ${p['batch_max_token_reservation_at_projected_graph_density_usd']:.2f}，仍低于 100 美元。按实测费用翻倍压力情景则为 ${p['double_observed_graph_cost_batch_with_reserves_usd']:.2f}。未来执行必须在提交每个批次之前预占最高费用，未知或未完成请求继续占用额度；90 美元停止常规派发，100 美元硬停止。剩余任务保持待处理状态，不能把预算耗尽算作完成。最终图数、完整点位数或重试量若超过样本外推，完成覆盖率不由这份预算预测保证。当前 full_batch_authorized=false。

验收边界：本次图值样本要求已有可识别槽位，原来零槽位的图未覆盖；258 个槽位是否涵盖原图全部目标点尚未独立验证。两模型相同不证明正确，图值对照结果单独交付，未混入 330 / 44 配对库。原图复核包包含全部 12 张裁切图、原图注、物理页码、PDF SHA256 和同键值。原始缺误差、缺独立 n、配对协方差未知、重复观测冲突及地点/指标语义不一致仍有阻断。source_accuracy_verified=false，analysis_ready=false，未运行效应量估计。

文件入口：`一级配对.csv`、`management_joined.csv` 是本轮文本修复合并版；`step1_offline/` 保留 0 费用回放版本；`five_core_tables/` 只有五张核心数据表；`图值同键复核.html` 是便携原图对照包；逐篇盘点、逐请求账单、逐图费用及 full1874_budget_projection.json 提供明细。
'''
    (dest/'修复与控费补测报告.md').write_text(report,encoding='utf8')
    # Validate portable HTML resources without operating or capturing the desktop.
    soup=BeautifulSoup((dest/'图值同键复核.html').read_text(encoding='utf8'),'html.parser');assert len(soup.find_all('img'))==12
    assert all((dest/i['src']).is_file() for i in soup.find_all('img'))
    code=ROOT/'tools/production_extraction_v2'
    ids=re.compile(r'\b(?:A97\d+|S[0-9a-f]{15,16})\b')
    assert not any(ids.search(f.read_text(encoding='utf8')) for f in code.glob('*.py')),'No paper-specific production code'
    freeze=read(BASE/'production_code_freeze.json');original_ok=all(sha256(ROOT/'tools/production_extraction'/n)==h for n,h in freeze['code_hashes'].items());assert original_ok
    originals_ok=all(sha256(r['path'])==r['sha256'] for r in read(OUT/'step1_offline/source_receipt_hashes.json'));assert originals_ok
    (OUT/'STOP_NEW_REQUESTS').write_text('Repair acceptance point reached. Full 1877 / 1874 batch remains frozen.\n',encoding='utf8')
    audit={'utc':utc(),'complete':True,'original_code_unchanged':original_ok,'original_receipts_unchanged':originals_ok,'production_paper_id_hardcoding':False,'tests_passed':12,'portable_review_images':12,'new_cost_cny':cost['actual_cny'],'new_openai_usd':cost['openai_usd'],'full_batch_authorized':False,'manual_numeric_binding_used':False,'source_accuracy_verified':False,'analysis_ready':False,'code_hashes':{f.name:sha256(f) for f in code.glob('*.py')}}
    save(dest/'验收校验.json',audit);save(OUT/'final_freeze.json',audit)
    package=OUT/'门禁修复与控费补测交付包_20261124.zip'
    with zipfile.ZipFile(package,'w',zipfile.ZIP_DEFLATED) as z:
        for f in dest.rglob('*'):
            if f.is_file():z.write(f,str(f.relative_to(dest)))
        for f in code.glob('*'):
            if f.is_file():z.write(f,'production_code/'+f.name)
        for name in ('task_scope.json','compact_vision_plan.json','final_freeze.json','target_scope_repair_summary.json'):
            z.write(OUT/name,'run_manifests/'+name)
    with zipfile.ZipFile(package) as z:assert z.testzip() is None
    print(packed({'report':str(dest/'修复与控费补测报告.md'),'package':str(package),'package_mb':package.stat().st_size/1e6,'zip_sha256':sha256(package),'frozen':True}))
if __name__=='__main__':main()
