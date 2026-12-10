"""Audit the frozen ten corrected high candidates and actual compiled records."""
import argparse,csv,json
from collections import Counter
from pathlib import Path
from v32_common import load,save,digest,fingerprint
from v32_audit import invocation
from v32_pipeline import source_payload
from v3_pipeline import scope_protocol
import v3_scope

GUIDE='''使用当前已登录的 Codex 账户审计 V3.2 high 修复后的计划和实际交付。
只使用下面提供的材料，不调用工具，不重新 OCR，不数字化图形。逐项对照已经接受的表格、正文与实际生成记录。
此次包含处理作用域、统计量、原始辅助格、完整非均值登记和实际分级。S编号可在arm_scopes解析，不可因它不是treatment_arms的A编号而报孤立处理。table_comparison_statistics为原报LSD等的正式旁表；auxiliary_table_cells保留未进入均值路线的原始差值，专门差值台账的不足归为接口限制，不能说原始值已丢失。full_source_nonmean_register保留有冲突或未解释的正文值。
uncertainty_policy仅指定表格/正文解析接口，不声明图形已报告或未报告误差。图形以figure_pending记录为准，不能仅因开关source_linked_sd_se或not_reported_source_declared要求再次修复全局策略。n_basis=not_reported在这里指尚未绑定独立实验单位数，设计重复和子样本信息另在metadata_source_review，不要把其混为一类。
重点检查：目标表格覆盖、来源格到观测的对应、均值/误差、SE/SD 类型、独立 n、时间/作物/土层/单位、边际均值、同一结果重复、成本组成与总额、Total C 与 SOC 区别、WUE/NUE 定义及分子分母。
科学配置和来源优先于此前任何模型审计参考。参考并非真值。结构通过不能证明原文正确。
figure_pending 是权威图形待办；figure_pages 空不表示漏图；已登记但未数字化的图是已知范围限制，不报为已确认新错误。正文相对比较不是独立处理均值，是否可配对由后续资格检查决定。不要要求把已报告跨年数值填成某一个年份。
计划 body_source/body_line_refs 是按来源指纹复制的原句，允许程序补齐；无需模型重抄。accepted_ocr_math_v1 是保留原字符串的数学与字母注释读取，不是再 OCR。核心 raw 与来源、编译值和误差必须对应。缺失字段可以来源明确地留空，不得用猜测通过检查。
完整核心记录和来源结果台账已附。检查真正的提取错误，不能只审计划文字。每条 finding 给出 effort=high，具体 plan_path 或 core record id、old_value、proposed_value、物理页与表行列 source_location、evidence、reason。severity=critical/major/minor；certainty=source_supported 或 uncertain。类别 numeric_binding/unit/treatment/year_crop_depth/statistical_level/n_or_uncertainty/omission/duplicate/metadata/interface/unsupported_claim。
把确定错误与需要更多信息的疑问分开；缺少证据不能使用 source_supported。说明实际核对范围和未核对项，不虚构准确率或人工复核。只返回指定 JSON。
'''

def compact_csv(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        return [{k:v for k,v in r.items() if v!=''} for r in csv.DictReader(f)]

def share_text(value):
    """Lossless factoring of repeated long quotes, not content truncation."""
    counts=Counter()
    def scan(x):
        if isinstance(x,str) and len(x)>120:counts[x]+=1
        elif isinstance(x,dict):
            if '$text' in x:raise ValueError('Reserved audit dictionary key')
            for v in x.values():scan(v)
        elif isinstance(x,list):
            for v in x:scan(v)
    scan(value);ids={s:f'S{i:05d}' for i,s in enumerate(s for s,n in counts.items() if n>1)}
    def pack(x):
        if isinstance(x,str) and x in ids:return {'$text':ids[x]}
        if isinstance(x,dict):return {k:pack(v) for k,v in x.items()}
        if isinstance(x,list):return [pack(v) for v in x]
        return x
    table={v:k for k,v in ids.items()};data=pack(value)
    def unpack(x):
        if isinstance(x,dict):return table[x['$text']] if set(x)=={'$text'} else {k:unpack(v) for k,v in x.items()}
        if isinstance(x,list):return [unpack(v) for v in x]
        return x
    if unpack(data)!=value:raise ValueError('Audit evidence factoring changed content')
    return {'shared_text':table,'data':data}

def run(root,papers):
    root=Path(root);manifest=load(root/'pilot_manifest.json')
    if len(manifest['papers'])!=10:raise ValueError('Exactly ten frozen papers only')
    for entry in manifest['papers']:
        pid=entry['paper_id']
        if papers and pid not in papers:continue
        folder=root/'papers'/pid;retest=load(sorted(folder.glob('retest_[0-9][0-9].json'))[-1])
        candidate=Path(retest['candidate'])
        if not retest.get('structure_valid'):raise ValueError(pid+' not structurally ready for compiled audit')
        delivery=Path(retest['delivery']);core={}
        for name in ('papers','experiments','treatment_arms','arm_scopes','arm_observations','comparisons','source_result_ledger','observation_evidence','metadata_evidence','observation_result_types','outcome_formula_evidence','table_comparison_statistics','metadata_source_review'):
            path=delivery/(name+'.csv')
            if path.exists():core[name]=compact_csv(path)
        # Metadata repeated for each observation is large; retain unique evidence
        # once with the exact linked record IDs, losing no content or links.
        for name in ('metadata_evidence','observation_evidence'):
            grouped={}
            for row in core.get(name,[]):
                record={k:v for k,v in row.items() if k not in ('record_id','arm_observation_id','evidence_id')}
                key=fingerprint(record);grouped.setdefault(key,{**record,'record_ids':[]})['record_ids'].append(row.get('record_id',row.get('arm_observation_id')))
            if name in core:core[name]=list(grouped.values())
        for name in ('v32_pending_table_cells.json','v32_table_coverage.json','v32_record_identities.json','v32_additional_formula_definitions.json','v32_mapping_holds.json','auxiliary_table_cells.json','text_comparison_statistics.json','full_source_nonmean_register.json'):
            if (delivery/name).exists():core[name]=load(delivery/name)
        triage_dir=delivery.parent/'v3_triage'
        if (triage_dir/'v3_observations.csv').exists():
            core['derived_classification']=[{k:v for k,v in row.items() if k=='arm_observation_id' or k.startswith('v3_')} for row in compact_csv(triage_dir/'v3_observations.csv')]
        if (triage_dir/'v3_pairs.csv').exists():
            core['derived_pairs']=[{k:v for k,v in row.items() if k in ('pair_id','family','outcome_id','treatment_obs_id','control_obs_id','pair_grade','pair_flags','pair_c_reasons','statistic_level')} for row in compact_csv(triage_dir/'v3_pairs.csv')]
        baseline=Path(manifest['audit_reference_root'])/'codex_audit'/pid/'blind/response.json'
        integrity=baseline.parent/'response_integrity.json'
        if integrity.exists():
            if digest(baseline)!=load(integrity)['sha256']:raise ValueError('Frozen source reference drift')
        else:
            prior=load(baseline.parent/'usage.json')
            if prior['status']!='complete' or prior['phase']!='blind' or prior['prompt_sha256']!=digest(baseline.parent/'prompt.txt'):raise ValueError('Unverified prior source audit')
        inputs={'paper_id':pid,'candidate':str(candidate),'candidate_sha256':digest(candidate),
                'compiled_files':{p.name:digest(p) for p in delivery.glob('*.csv')},'retest_key':retest['key'],
                'frozen_source_reference_sha256':digest(baseline),'historical_reference_checksum_present':integrity.exists(),'audit_payload_sha256':fingerprint(core)}
        key=fingerprint({k:v for k,v in inputs.items() if k!='retest_key'});audits=sorted((root/'codex_audit'/pid).glob('high_retest_*'))
        if any((p/'inputs.json').exists() and load(p/'inputs.json')['audit_key']==key and (p/'usage.json').exists() and load(p/'usage.json')['status']=='complete' for p in audits):
            print(pid,'unchanged_audit_reused',flush=True);continue
        out=root/'codex_audit'/pid/f'high_retest_{len(audits)+1:02d}'
        prompt=GUIDE+'\n'+scope_protocol(v3_scope.load_config())+'\n原文来源：\n'+source_payload(folder,'source_refs')
        prompt+='\n冻结的独立来源参考：\n'+baseline.read_text('utf8')
        if not integrity.exists():prompt+='\n该历史来源审计有成功调用和提示词指纹记录，但缺少当时的回复指纹；当前仅按本次读取值冻结，不声称已验证历史回复未变。'
        material=share_text({'current_plan':load(candidate),'compiled_records':core})
        prompt+='\n以下材料仅将重复的长原句放入shared_text词典，每个{"$text":"S编号"}精确指向该原句，内容和引用关系完整保留，未删减记录。data.current_plan为当前计划，data.compiled_records为实际交付。\n'+json.dumps(material,ensure_ascii=False)
        prompt+='\n实际校验结果：\n'+json.dumps(retest,ensure_ascii=False)
        result,usage=invocation(prompt,out,'high_retest')
        save(out/'inputs.json',{**inputs,'audit_key':key})
        print(pid,usage['status'],'findings='+str(len((result or {}).get('findings',[]))),flush=True)
        if usage['status']!='complete':break

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--papers',nargs='*',default=[])
    a=p.parse_args();run(a.root,a.papers)
