"""Build the pilot's final source-integrity, accounting and comparison report."""
import argparse
import csv
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from v32_common import load,save,digest,utc,known_sum
from v32_report import summarize
from v32_audit_dispositions import run as dispositions
from v32_replay import latest_plan
from v32_pipeline import bind_plan,PACKAGE
from v32_body_sources import index_body

def csv_file(path,rows):
    fields=list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)

def run(root):
    root=Path(root);current=root/'refinement_source_refs'
    overall=summarize(root);final=summarize(current)
    dispositions(root);disposition=dispositions(current)
    manifest=load(root/'pilot_manifest.json')
    delivery={(x['paper_id'],x['effort']):x for x in load(current/'delivery_index.json')['records']}
    input_records=[]
    for entry in manifest['papers']:
        for name,sha in entry['input_hashes'].items():
            path=Path(name);actual=digest(path) if path.exists() else None
            input_records.append({'paper_id':entry['paper_id'],'path':name,'expected_sha256':sha,'current_sha256':actual,'unchanged':actual==sha})
    if not all(r['unchanged'] for r in input_records):
        raise ValueError('An original source changed; inspect input verification before reporting')
    save(root/'summary/source_integrity.json',{'checked_at':utc(),'files':input_records,'changed':0,
         'mutable_completed_index_excluded':True,'reason':'Other OCR chat continues updating the shared completion index; frozen selected sources are checked individually'},overwrite=True)
    rows=[]
    for entry in manifest['papers']:
        for effort in ('high','max'):
            folder=current/'extractions'/entry['paper_id']/effort
            d=delivery[(entry['paper_id'],effort)]
            usages=[load(p) for p in folder.glob('calls/*/usage.json')]
            initial=load(folder/'calls/initial/usage.json')
            triage=d.get('triage',{})
            row={'paper_id':entry['paper_id'],'original_paper_id':entry['original_paper_id'],'ocr_code':entry['ocr_code'],
                 'title':entry['title'],'effort':effort,'requests':len(usages),'current_status':d['current_status'],
                 'initial_valid_json':(folder/'calls/initial/response.json').exists(),
                 'estimated_cost_cny':known_sum(u.get('estimated_cost_cny') for u in usages),
                 'initial_cost_cny':initial.get('estimated_cost_cny'),
                 'request_seconds_sum':known_sum(u.get('seconds') for u in usages),
                 'input_tokens':known_sum((u.get('usage') or {}).get('prompt_tokens') for u in usages),
                 'cache_hit_tokens':known_sum((u.get('usage') or {}).get('prompt_cache_hit_tokens') for u in usages),
                 'cache_miss_tokens':known_sum((u.get('usage') or {}).get('prompt_cache_miss_tokens') for u in usages),
                 'output_tokens':known_sum((u.get('usage') or {}).get('completion_tokens') for u in usages),
                 'reasoning_tokens':known_sum((u.get('usage') or {}).get('completion_tokens_details',{}).get('reasoning_tokens') for u in usages),
                 'structure_valid':triage.get('structure_valid'),
                 'validation_errors':triage.get('legacy_counts',{}).get('errors'),
                 'delivery':d.get('delivery'),'observations':None,
                 'error':json.dumps(d.get('error'),ensure_ascii=False),'analysis_ready':False}
            if d.get('delivery'):
                with (Path(d['delivery'])/'arm_observations.csv').open(encoding='utf-8-sig',newline='') as f:row['observations']=sum(1 for _ in csv.DictReader(f))
            rows.append(row)
    save(root/'summary/final_paired_results.json',rows,overwrite=True);csv_file(root/'summary/final_paired_results.csv',rows)
    groups={}
    for effort in ('high','max'):
        subset=[r for r in rows if r['effort']==effort]
        sums={key:known_sum(r[key] for r in subset) for key in ('estimated_cost_cny','initial_cost_cny','request_seconds_sum','input_tokens','cache_hit_tokens','cache_miss_tokens','output_tokens','reasoning_tokens')}
        groups[effort]={**sums,'papers':len(subset),'requests':sum(r['requests'] for r in subset),
            'initial_valid_json':sum(r['initial_valid_json'] for r in subset),
            'compiled':sum(r['current_status']=='compiled' for r in subset),
            'structure_valid':sum(r['structure_valid'] is True for r in subset),
            'cache_hit_fraction':sums['cache_hit_tokens']/sums['input_tokens'],
            'analysis_ready':0}
    snapshots=[json.loads(line) for line in (root/'codex_account_snapshots.jsonl').read_text(encoding='utf-8-sig').splitlines() if line.strip()]
    first=next(x for x in snapshots if x['phase']=='before_first_codex_audit')
    last=next(x for x in reversed(snapshots) if x['phase']=='after_all_30_audits')
    begin=Decimal(first['credits_balance']);end=Decimal(last['limits']['codex']['credits']['balance'])
    quota={'start_credit_balance':str(begin),'end_credit_balance':str(end),'shared_account_credit_drop':str(begin-end),
           'exact_audit_attribution':False,'scope':'first audit pre-snapshot to final audit post-snapshot; includes parent and other account work',
           'ordinary_quota_already_exhausted_at_start':not first['ordinaryUsageAllowed'],'reset_credits_used':0}
    adjudicated=[]
    for pid,effort,pointer,note in [
      ('A9002','max','plan.outcomes.soc_stock.fields.outcome_id','原报总碳且计划自认无无机碳证据，仍填 SC02/soc_stock，不满足锁定的 SOC 映射条件。'),
      ('A9007','high','plan.table_groups[0].uncertainty.mode','原文表注明确 mean ± standard error，计划说明也承认已报告，却用 not_reported 表示解析器不能绑定。来源未报告与接口未支持被混淆。')]:
        folder=current/'extractions'/pid/effort;path=latest_plan(folder);plan=bind_plan(load(path),folder)
        body,sha=index_body(folder)
        refs=(['b_p003_l0042','b_p003_l0043','b_p003_l0044'] if pid=='A9002' else ['b_p004_l0068','b_p004_l0069','b_p004_l0070','b_p004_l0071'])
        findings=load(current/'codex_audit'/pid/'compare/response.json')['findings']
        finding=next(f for f in findings if f['effort']==effort and pointer in f['plan_path'])
        adjudicated.append({'paper_id':pid,'effort':effort,'scope':'targeted Codex source-and-rule adjudication; not human gold or exhaustive audit',
            'judgment':'source_or_locked_rule_conflict_confirmed','reason':note,'plan_file':str(path),'plan_sha256':digest(path),
            'old_value':plan['outcomes']['soc_stock'] if pid=='A9002' else [g['uncertainty'] for g in plan['table_groups'][:2]],
            'source_body_sha256':sha,'source_fragments':[{'id':k,**body[k]} for k in refs],
            'source_pdf_page':3 if pid=='A9002' else 4,'original_audit_finding':finding,
            'action':'preserve candidate; correction suggested, not silently applied','analysis_ready':False})
    save(root/'summary/targeted_source_adjudications.json',adjudicated,overwrite=True)
    parent=Path(r'D:\CA_meta_analysis\releases\CA_meta_extraction_v3.1.0-dev')
    unchanged={str(p.relative_to(PACKAGE)):digest(p)==digest(parent/p.relative_to(PACKAGE)) for p in
        [PACKAGE/'config/analysis_scope.json',PACKAGE/'scripts/validate_extraction.py',PACKAGE/'scripts/numeric_contract.py',
         *[PACKAGE/'codebook'/f'{name}.csv' for name in ('papers','experiments','treatment_arms','comparisons','arm_observations')]]}
    if not all(unchanged.values()):raise ValueError('Protected baseline file drift')
    regression=load(root/'triage_regression_final/regression_verification.json')
    result={'generated_at':utc(),'unique_papers':10,'accepted_ocr_tables':sum(e['accepted_tables'] for e in manifest['papers']),
        'original_source_files_unchanged':len(input_records),'new_ocr_calls':0,'new_table_transcription_calls':0,
        'campaigns':{'initial_interface_paired_runs':20,'source_reference_paired_runs':20,'output_cap_probes':2},
        'all_deepseek_requests':overall['deepseek_requests_including_failed_probes'],
        'all_deepseek_estimated_cost_cny':overall['deepseek_estimated_cost_cny'],'all_deepseek_tokens':overall['deepseek_tokens'],
        'unmetered_deepseek_requests':overall['deepseek_unmetered_requests'],
        'source_reference_cost_cny':final['deepseek_estimated_cost_cny'],'paired_groups':groups,
        'codex_invocations':overall['codex_invocations'],'codex_tokens':overall['codex_tokens'],'quota':quota,
        'initial_audit_findings':overall['source_audit_findings'],'final_audit_findings':final['source_audit_findings'],
        'final_finding_dispositions':dict(Counter(x['disposition'] for x in disposition)),
        'targeted_adjudicated_conflicts':len(adjudicated),'protected_files_unchanged':unchanged,
        'tests':{'full_suite':'1222 passed, 1 skipped, 480 subtests passed; 1 inherited warning',
                 'final_targeted_suite':'22 passed after evidence-cache binding fix'},
        'regression':{k:regression[k] for k in ('original_observations_compared','original_field_changes','input_files_changed')},
        'full_library_run':False,'source_accuracy_verified':False,'analysis_ready':False,
        'recommendation':'Prefer high as the next development baseline; max has no demonstrated accuracy advantage. Fix interfaces and freeze held-out evaluation before scaling.'}
    save(root/'acceptance_summary.json',result,overwrite=True)
    h,m=groups['high'],groups['max'];cost_more=(m['estimated_cost_cny']/h['estimated_cost_cny']-1)*100
    output_cost_share=overall['deepseek_tokens']['output_tokens']*4/1_000_000/overall['deepseek_estimated_cost_cny']
    text=f'''# V3.2 十篇试点报告

V3.2 已建立，十篇 DeepSeek Flash high/max 试点及 Codex 额度审计已完成，未启动全库。本轮证明了来源复用、来源引用和成本计量可以接通，但当前提取流程尚不具备全库运行条件。最新版两档共 20 个结果，{h['compiled']+m['compiled']} 个能生成五张核心表，{h['structure_valid']+m['structure_valid']} 个通过结构校验；全部保留未分析就绪状态。生成表格、结构通过和科学正确是三个不同判断。

## 实际范围与改动

选择同样十篇作为工程压力样本，共复用 {result['accepted_ocr_tables']} 个既有 OCR 表格。新 OCR 调用 0，重做表格转录调用 0；{len(input_records)} 个原 PDF、OCR 结果及来源记录指纹未变。A9001 至 A9010 只是本试点别名，必须通过 pilot_manifest.json 关联原筛选 ID，不能连接历史同名 A 编号。

先进行了第一篇两档的输出上限探测，再完成首次接口迁移的 20 个提取结果。根据实际格式问题改为稳定正文行号与冻结表格格号，再对相同十篇完成 20 个结果。两轮都保留，前一轮不是 v3.1 成本基线，后一轮不是独立留出测试。输出上限探测使用 32768，正式两轮统一使用 131072；high/max 是实际 reasoning_effort 参数，返回模型名称为 deepseek-flash。未获得锁定具体权重快照的标识。

固定协议放在前缀，论文放在后面。DeepSeek 返回语义绑定，程序填 ID、哈希、引文、页码，按冻结格读取数值并展开共享事实。每篇每档先一次提取，明确错误至多补一次；完整 JSON 的格式修复也占这一次机会，不自动重试截断或网络失败。纯本地回放不增加模型调用。原值、修改建议、失败、格式适配和来源关系分别保留。五表表头、科学配置、旧数值校验器均未改。

## 费用与 high/max 比较

全部 {result['all_deepseek_requests']} 次 DeepSeek 请求的估算费用为 ¥{result['all_deepseek_estimated_cost_cny']:.6f}，包括探测、两轮提取、失败和修复。未知计费请求 {result['unmetered_deepseek_requests']} 次。输入 {overall['deepseek_tokens']['input_tokens']:,} token，其中缓存命中 {overall['deepseek_tokens']['cache_hit_tokens']:,}、未命中 {overall['deepseek_tokens']['cache_miss_tokens']:,}；输出 {overall['deepseek_tokens']['output_tokens']:,}，其中推理 {overall['deepseek_tokens']['reasoning_tokens']:,}，推理已包含在输出内。

来源引用改进轮费用合计 ¥{final['deepseek_estimated_cost_cny']:.6f}。high 的十篇含修复为 ¥{h['estimated_cost_cny']:.6f}，max 为 ¥{m['estimated_cost_cny']:.6f}，max 高 {cost_more:.1f}%。high 生成核心表 {h['compiled']}/10，max 为 {m['compiled']}/10；结构校验分别通过 {h['structure_valid']}/10、{m['structure_valid']}/10。缓存命中占输入分别为 {h['cache_hit_fraction']:.1%}、{m['cache_hit_fraction']:.1%}。逐篇调用、耗时和 token 见 summary/final_paired_results.csv。串行/并行调度与缓存先后顺序影响实际费用，耗时列为各请求耗时之和，不是整批墙钟时间。

按本轮单价分解，输出（包含推理）占全部 DeepSeek 估算费用的 {output_cost_share:.1%}。这批样本的主要费用已经是推理与回答输出，仅提高输入缓存命中率不足以解决主要开销。固定前缀有助于缓存，文献主题相似本身不构成精确前缀命中。

本轮没有证据表明 max 提高了提取准确率，后续开发可先以 high 为默认候选。当前首要瓶颈是协议与数字格式接口，以及统计口径判断。不能从这十篇工程样本计算全库准确率，也不能据此宣称相对 v3.1 节省了某个百分比。费用按 [DeepSeek 官方价格](https://api-docs.deepseek.com/quick_start/pricing) 的本轮冻结人民币单价估算：每百万缓存命中输入 0.02、未命中输入 1、输出 4；最终以账户账单为准。

## Codex 额度与发现

使用已登录 ChatGPT/Codex 账户完成 {overall['codex_invocations']} 次审计：十次只看来源建立参考，首次与改进轮各十次候选比较。没有 OpenAI API 调用。审计子进程合计输入 {overall['codex_tokens']['input_tokens']:,} token，其中缓存输入 {overall['codex_tokens']['cached_input_tokens']:,}；输出 {overall['codex_tokens']['output_tokens']:,}。这些是可归属审计子进程的实测用量，不包括本聊天开发。

首个审计前至全部审计后，共享账户 credits 从 {begin} 降至 {end}，净减少 {begin-end}。普通周额度开始时已用满，实际使用已有 credits。此余额差包含主聊天和其他工作，不能全部归因于这 30 次审计，也不能换算成人民币；逐次审计 credits 的精确换算不可取得。未购买额度、未使用重置券。

改进轮保存 {final['source_audit_findings']} 条审计意见，其中 {dict(Counter(x['disposition'] for x in disposition)).get('uncertain',0)} 条标为不确定。它们可能重叠，也包含接口意见，不等于这么多已证实错误。初始轮另保存 {overall['source_audit_findings']} 条意见，明确的旧 figure_pages 口径误报单列；两轮不能简单相加作为错误数。审计当时看见的原始计划和构建状态在各 prompt.txt 中保留，部分意见早于后续无科学字面值变化的格式修复和本地回放。

已针对来源和锁定规则复核两项典型冲突。A9002 的 max 将 Table 3 的 soil total C 填为 SC02/soc_stock，同时备注承认没有无机碳证据，违反当前 SOC 映射条件。A9007 的 high 承认表注明报标准误，却将解析器未支持的同格 SE 写成 not_reported，混淆来源缺失与接口限制。完整旧值、来源片段、页码、出处哈希和建议见 summary/targeted_source_adjudications.json。这是 Codex 的定向来源裁决，不是人工金标准，也未自动改写候选结果。

## 未解决项与交付

剩余接口问题包括混合数学上标及扩展字母注释、括号内误差、个别计划缺失 factors 或使用错误枚举，以及第十篇两档输出经一次格式修复仍无可用 JSON。已经生成的核心表也有时间范围误填数值列、必要字段缺失、来源/管理证据不足等校验问题。没有通过改写原数字、猜测 n 或将报告误差改成缺失来提高通过率。目标图形在 figure_pending，尚未数字化，不算完成。

完整测试 1222 通过、1 跳过、480 个子测试通过；最后一个来源检查缓存修正后另有 22 项专项测试通过。保留 1 个旧测试警告。旧库只读回归 4,245 条观测原字段改动 0，826 个旧输入文件未变；15 篇仍为 356 对、C 125，独立 A0339 仍为 28 对、C 5。

当前发行包位于 D:/CA_meta_analysis/releases/CA_meta_extraction_v3.2.0。最新版五表及失败索引见 refinement_source_refs/delivery_index.json；逐篇对照见 summary/final_paired_results.csv；完整 API 和 Codex 用量见 summary/deepseek_calls.csv、summary/codex_calls.csv；审计发现见 refinement_source_refs/summary/audit_findings.csv。所有产物都在本报告目录及其子目录，原论文和已有 OCR 保持不变。
'''
    (root/'试点报告.md').write_text(text,encoding='utf-8')
    print(json.dumps({k:result[k] for k in ('all_deepseek_estimated_cost_cny','paired_groups','quota','original_source_files_unchanged')},ensure_ascii=False,indent=2))
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--pilot',type=Path,required=True);run(p.parse_args().pilot)
