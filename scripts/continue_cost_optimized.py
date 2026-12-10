"""Continue a prepared extraction from source facts and unresolved validation groups.

Each attempt and checkpoint is retained. A successful process exit is never
treated as a completed extraction. No time or token limit is imposed.
"""
from __future__ import annotations
import argparse,json,shutil,time,csv,hashlib
from pathlib import Path
from datetime import datetime,timezone
from run_extraction import verify_prepared,PACKAGE
from cost_aware_io import compact_validate
from metered_codex import run,usage_total
from prepare_pdf import sha256

RULES='''本篇上一次模型调用已结束，但提取任务未完成。现在继续完成提取，不要仅列出计划或未完成清单就结束。
只读本篇来源、既有初次提取草稿和指定发行包；禁止读取其他版本的提取结果、评估答案、父目录报告或记忆。不得启用子代理或额外模型调用。保护 source/、source_index/、task_paths.json、task_prompt.md、scope_manifest.json、telemetry/；只修改本篇自己的未交付草稿。不要计算效应量。
复用已经生成的来源事实、坐标矩阵、映射和编译程序，避免重新逐格抄写。所有值仍须绑定原文。先写统一事实与语义，再用本地循环批量生成五张核心表及证据侧表。同一测量对象的已证实方法上下文须一致传递，例如根系的采样深度同时适用于其质量和元素含量；不能仅因结局名称变化就丢失该上下文，适用范围需有原文支持。字段和复杂规则按需精确查询发行包。不要打印大表或重复长验证输出。
本次必须完成可由现有 PDF 得到的数值写入与来源侧表，包含正文结果，不能只保留候选网格。表格候选不等于正式观察；有原文均值就不能因无 SD/SE 而漏提。LSD/ANOVA 不是 SD/SE，n 对应独立实验单位；边际汇总单独用 scope 绑定真实成员。原文冲突保留不同原串与出处，不计脚本问题，不自行统一，不反复尝试解决。
运行 cost_aware_io.py validate 执行全部原版校验，对分组失败逐类修复，再完整校验。不得删记录、改规则版本、伪造阅图/独立复核身份或写假证据以通过检查。仅当剩余全部属于真实来源限制时列明具体依据；尚未写表/没有实现某侧表不是来源限制。不要以模型一次回复结束代替本任务结束。请持续完成实际工作，不限时间或 token。
使用 C:/Python314/python.exe。保留 initial_extraction 模式、独立n与来源出处、SD/SE单位、真实零/未报/不适用分类；source_accuracy_verified=false、analysis_ready=false。不读取其他版本结果。完成后 summary.md 给出实际记录数、剩余来源限制和校验状态。
'''

def progress(folder):
    names=('papers','experiments','treatment_arms','comparisons','arm_observations','arm_scopes','observation_evidence','source_result_ledger','metadata_evidence')
    counts={}
    hashes={}
    for name in names:
        p=folder/f'{name}.csv'
        if p.exists():
            with p.open(encoding='utf-8-sig',newline='') as f:counts[name]=sum(1 for _ in csv.DictReader(f))
            hashes[name]=sha256(p)
    return {'counts':counts,'hashes':hashes}

def continue_batch(batch,model='gpt-6.1-terra',reasoning='xhigh',tier='default',once=False):
    batch=Path(batch).resolve(strict=True)
    prep=json.loads((batch/'batch_preparation.json').read_text(encoding='utf-8-sig'))
    if prep.get('execution_route')!='cost_optimized_v283':raise ValueError('Optimized batch required')
    history=[]
    for entry in prep['papers']:
        folder=batch/entry['folder'];stagnant=0
        while True:
            verify_prepared(entry,folder,allow_generated=True)
            for name,digest in entry['source_index_hashes'].items():
                if sha256(folder/'source_index'/name)!=digest:raise ValueError('Frozen source index changed')
            existing=sorted((folder/'telemetry').glob('attempt_*'))
            if any(not (p/'usage_summary.json').exists() for p in existing):
                raise RuntimeError('An earlier attempt is still active or lacks a usage summary; diagnose before resuming')
            number=max([int(p.name.split('_')[-1]) for p in existing]+[0])+1
            tag=f'attempt_{number:02d}'
            audit=batch/f'continuation_{entry["paper_id"]}_{number:02d}'
            prior_validation=compact_validate(folder,audit/'before')
            if prior_validation['extraction_complete']:
                break
            before=progress(folder)
            snapshots=audit/'checkpoint';snapshots.mkdir()
            for p in folder.iterdir():
                if p.is_file() and p.suffix in ('.csv','.json','.md','.py'):
                    shutil.copy2(p,snapshots/p.name)
            from review_queue_router import route_report
            from cost_aware_io import grouped_messages
            full_before=json.loads((audit/'before/full_validation.json').read_text(encoding='utf-8'))
            routed=route_report(full_before)
            if not routed['queues']['actionable_extraction'] and not full_before['errors']:
                (audit/'hold_state.json').write_text(json.dumps({'reason':'only_retained_review_holds',
                    'extraction_complete':False,'analysis_ready':False,'queues':routed},ensure_ascii=False,indent=2),encoding='utf-8')
                break
            slim={k:prior_validation[k] for k in ('issue_counts','row_counts','errors')}
            slim['actionable_blockers']=grouped_messages(routed['queues']['actionable_extraction'])
            slim['retained_review_holds']={k:grouped_messages(routed['queues'][k]) for k in ('ontology_review_hold','source_context_hold')}
            files=[p.name for p in folder.iterdir() if p.is_file() and not p.name.startswith('validation_')]
            prompt=RULES+'\n发行包：'+str(PACKAGE)+'\n本篇：'+str(folder)+'\n已有文件：'+json.dumps(files,ensure_ascii=False)+'\n完整校验分组：\n'+json.dumps(slim,ensure_ascii=False,indent=2)+'\nretained_review_holds继续保留，不算已解决；没有新来源时不要反复处理相同的词典映射或明确缺失语境。先完成actionable_blockers。不能把普通提取缺漏自行重命名为来源限制。\n'
            prompt_path=audit/'continuation_prompt.md';prompt_path.write_text(prompt,encoding='utf-8')
            meter=run(folder,prompt_path,folder/'telemetry'/tag,model,reasoning,tier,stage='incremental_completion',attempt_reason='previous_call_ended_with_incomplete_extraction')
            verify_prepared(entry,folder,allow_generated=True)
            after_validation=compact_validate(folder,audit/'after',audit/'before/compact_validation.json')
            after=progress(folder)
            result={'paper_id':entry['paper_id'],'attempt':number,'usage':meter,'before':before,'after':after,
                    'issue_counts_before':prior_validation['issue_counts'],'issue_counts_after':after_validation['issue_counts'],
                    'extraction_complete':after_validation['extraction_complete'],'source_accuracy_verified':False,'analysis_ready':False}
            (audit/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');history.append(result)
            if meter['process_exit_code'] != 0 or not meter['usage_complete']:
                print('CLI failure or missing usage: preserve the attempt and diagnose before resuming.',flush=True);break
            if after_validation['extraction_complete'] or once:break
            if before==after and prior_validation['issue_counts']==after_validation['issue_counts']:stagnant+=1
            else:stagnant=0
            if stagnant>=2:
                print('No progress across two attempts; retain incomplete state for operator diagnosis.',flush=True);break
    attempts=[]
    for p in sorted(batch.glob('A*/telemetry/attempt_*/usage_summary.json')):attempts.append(json.loads(p.read_text(encoding='utf-8')))
    aggregate={'attempt_count':len(attempts),'usage_complete':all(a['usage_complete'] for a in attempts),
               'model_active_wall_seconds':sum(a['duration_seconds'] for a in attempts),
               'raw_usage_events':[u for a in attempts for u in a['raw_usage_events']],
               'attempts':[{'stage':a['stage'],'duration_seconds':a['duration_seconds'],'prompt':a['prompt'],'usage_complete':a['usage_complete']} for a in attempts]}
    aggregate.update(usage_total(aggregate['raw_usage_events']))
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
    (batch/f'usage_aggregate_{stamp}.json').write_text(json.dumps(aggregate,ensure_ascii=False,indent=2),encoding='utf-8')
    return history

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--prepared-dir',type=Path,required=True)
    p.add_argument('--model',default='gpt-6.1-terra');p.add_argument('--reasoning',default='xhigh');p.add_argument('--tier',default='default');p.add_argument('--once',action='store_true')
    a=p.parse_args();continue_batch(a.prepared_dir,a.model,a.reasoning,a.tier,a.once)
if __name__=='__main__':main()
