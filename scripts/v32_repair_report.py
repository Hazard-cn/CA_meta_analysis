"""Account for immutable repair attempts and audit the latest ten deliveries."""
import argparse,csv,json,collections
from pathlib import Path
from v32_common import load,save,digest,utc

def rows(path):
    if not path.exists():return []
    with path.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))

def csv_out(path,data):
    if not data:return
    keys=list(dict.fromkeys(k for r in data for k in r))
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=keys);w.writeheader()
        for row in data:w.writerow({k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in row.items()})

def run(root):
    root=Path(root);out=root/'summary';out.mkdir(exist_ok=True);manifest=load(root/'pilot_manifest.json')
    sources=[];papers=[];requests=[];audits=[];findings=[];changes=[];checks=[]
    for entry in manifest['papers']:
        pid=entry['paper_id'];folder=root/'papers'/pid
        for filename,sha in entry['input_hashes'].items():sources.append({'paper_id':pid,'path':filename,'unchanged':digest(filename)==sha,'sha256':sha})
        latest=load(sorted(folder.glob('retest_[0-9][0-9].json'))[-1]);candidate=Path(latest['candidate'])
        if candidate!=sorted(folder.glob('candidate_[0-9][0-9].json'))[-1]:raise ValueError('Stale retest '+pid)
        delivery=Path(latest['delivery']);core=rows(delivery/'arm_observations.csv');byid={r['arm_observation_id']:r for r in core}
        derived=rows(delivery.parent/'v3_triage/v3_observations.csv');v3={r['arm_observation_id']:r for r in derived}
        types={r['arm_observation_id']:r['result_type'] for r in rows(delivery/'observation_result_types.csv')}
        holds=load(delivery/'v32_mapping_holds.json') if (delivery/'v32_mapping_holds.json').exists() else []
        pending=load(delivery/'v32_pending_table_cells.json') if (delivery/'v32_pending_table_cells.json').exists() else []
        for h in holds:checks.append({'paper_id':pid,'record_id':h['arm_observation_id'],'check':'source_mapping_stays_unassigned','pass':v3[h['arm_observation_id']]['v3_outcome_id']=='' and v3[h['arm_observation_id']]['v3_grade']=='C'})
        for oid,kind in types.items():
            if kind=='relative_contrast':checks.append({'paper_id':pid,'record_id':oid,'check':'relative_contrast_does_not_inherit_n','pass':byid[oid]['n']=='' and v3[oid]['v3_n']==''})
        if pid=='A9009':
            for pair in rows(delivery.parent/'v3_triage/v3_pairs.csv'):
                a,b=byid[pair['treatment_obs_id']],byid[pair['control_obs_id']]
                checks.append({'paper_id':pid,'record_id':pair['pair_id'],'check':'same_reported_fraction_method','pass':a['measurement_method']==b['measurement_method']})
        if pid=='A9007':checks.append({'paper_id':pid,'check':'six_original_table_standard_errors_retained','pass':len([r for r in core if r['table_figure_id']=='Table 1' and r['uncertainty_type']=='SE' and r['uncertainty_value']!=''])==6})
        auditfiles=sorted((root/'codex_audit'/pid).glob('high_retest_*/usage.json'));matching=[]
        for path in auditfiles:
            u=load(path);record={'paper_id':pid,'folder':str(path.parent),'status':u['status'],'seconds':u['seconds'],**u['usage'],'usage_complete':u['usage_complete']}
            stderr=(path.parent/'stderr.log').read_text('utf8',errors='replace')
            record['input_rejected_before_turn']='input_too_large' in stderr
            audits.append(record)
            if u['status']!='complete':continue
            inputs=load(path.parent/'inputs.json')
            fresh=inputs['candidate_sha256']==digest(candidate) and all((delivery/name).exists() and digest(delivery/name)==sha for name,sha in inputs['compiled_files'].items())
            if fresh:matching.append(path.parent)
        final_audit=matching[-1] if matching else None
        if final_audit:
            for i,f in enumerate(load(final_audit/'response.json')['findings']):findings.append({'paper_id':pid,'finding_index':i,'audit':str(final_audit),**f,'independent_gold':False})
        paper={'paper_id':pid,'original_paper_id':entry['original_paper_id'],'title':entry['title'],'candidate':str(candidate),'delivery':str(delivery),
            'structure_valid':latest.get('structure_valid',False),'validation_errors':latest['triage']['legacy_counts']['errors'],
            'observations':len(core),'reported_se_or_sd':sum(r['uncertainty_type'] in ('SE','SD','SEM') and r['uncertainty_value']!='' for r in core),
            'mapping_held_records':len(holds),'pending_table_cells':len(pending),'formula_records':len(rows(delivery/'outcome_formula_evidence.csv')),
            'pairs':latest['triage']['pairs'],'current_candidate_audited':final_audit is not None,'final_audit':str(final_audit) if final_audit else None,
            'source_accuracy_verified':False,'analysis_ready':False}
        papers.append(paper)
        for path in sorted((folder/'calls').glob('*/usage.json')):
            u=load(path);usage=u.get('usage') or {}
            requests.append({'paper_id':pid,'call':path.parent.name,'path':str(path),'effort':u.get('effort_requested'),'returned_model':u.get('model_returned'),
                'estimated_cost_cny':u.get('estimated_cost_cny'),'input_tokens':usage.get('prompt_tokens'),'cache_hit_tokens':usage.get('prompt_cache_hit_tokens'),
                'cache_miss_tokens':usage.get('prompt_cache_miss_tokens'),'output_tokens':usage.get('completion_tokens'),
                'reasoning_tokens':usage.get('completion_tokens_details',{}).get('reasoning_tokens'),'seconds':u.get('seconds'),'error':u.get('error')})
        for path in sorted(folder.glob('semantic_changes_*.json')):
            for change in load(path):changes.append({'paper_id':pid,'application_log':str(path),'candidate_application_may_replay_same_paid_response':True,**change})
    if len(papers)!=10 or not all(s['unchanged'] for s in sources):raise ValueError('Pilot source/scope integrity failed')
    if not all(c['pass'] for c in checks):raise ValueError('Confirmed correction regressed; inspect checks')
    package=Path(__file__).resolve().parents[1];parent=Path(r'D:\CA_meta_analysis\releases\CA_meta_extraction_v3.1.0-dev')
    protected=['config/analysis_scope.json','scripts/numeric_contract.py',*[f'codebook/{n}.csv' for n in ('papers','experiments','treatment_arms','arm_observations','comparisons')]]
    protected_checks={name:digest(package/name)==digest(parent/name) for name in protected}
    if not all(protected_checks.values()):raise ValueError('Scientific rules or core header changed')
    complete=[a for a in audits if a['usage_complete']]
    summary={'generated_at':utc(),'version':'V3.2','unique_papers':10,'effort':'high','full_library_run':False,'new_ocr_calls':0,
      'accepted_ocr_tables_reused':sum(e['accepted_tables'] for e in manifest['papers']),'original_source_files_unchanged':len(sources),
      'structure_valid_papers':sum(p['structure_valid'] for p in papers),'current_candidates_audited':sum(p['current_candidate_audited'] for p in papers),
      'deepseek_requests':len(requests),'deepseek_cost_cny_estimate':sum(r['estimated_cost_cny'] or 0 for r in requests),
      'unmetered_deepseek_requests':sum(r['estimated_cost_cny'] is None for r in requests),
      'deepseek_tokens':{k:sum(r[k] or 0 for r in requests) for k in ('input_tokens','cache_hit_tokens','cache_miss_tokens','output_tokens','reasoning_tokens')},
      'codex_attempts':len(audits),'codex_completed':sum(a['status']=='complete' for a in audits),'codex_pre_turn_input_rejections':sum(a['input_rejected_before_turn'] for a in audits),
      'codex_tokens_measured_calls_only':{k:sum(a[k] or 0 for a in complete) for k in ('input_tokens','cached_input_tokens','output_tokens')},
      'codex_reasoning_tokens_separately_available':False,'quota':load(root/'quota_snapshots.json'),'protected_files_unchanged':protected_checks,
      'confirmed_correction_checks':len(checks),'final_audit_findings':len(findings),'findings_are_model_flags_not_error_rate':True,
      'source_accuracy_verified':False,'analysis_ready':False,'papers':papers}
    save(out/'repair_acceptance.json',summary,overwrite=True);save(out/'source_integrity.json',sources,overwrite=True);save(out/'confirmed_correction_checks.json',checks,overwrite=True)
    for name,data in [('paper_results',papers),('deepseek_requests',requests),('codex_audits',audits),('remaining_model_findings',findings),('applied_corrections',changes)]:
        save(out/(name+'.json'),data,overwrite=True);csv_out(out/(name+'.csv'),data)
    text=f'''# V3.2 high 修复与十篇复测\n\n同一组 10 篇中，{summary['structure_valid_papers']} 篇通过结构校验，{summary['current_candidates_audited']} 篇当前版本已完成 Codex 审计。未运行全库，未重新 OCR；复用 {summary['accepted_ocr_tables_reused']} 张已接受表格，{len(sources)} 个来源文件指纹未变。结构通过与模型审计均不等于已证实完整准确。\n\n本轮 DeepSeek high 共 {len(requests)} 次定向修正请求，费用估算 ¥{summary['deepseek_cost_cny_estimate']:.6f}，失败和重复提交记录均计入。本报告只计本轮，上一轮 high/max 试点费用不重复计入。逐次缓存命中、未命中、输出和思考 token 在 deepseek_requests.csv。\n\nCodex 共完成 {summary['codex_completed']} 次审计，调用尝试 {len(audits)} 次；其中输入长度超限的预提交拒绝 {summary['codex_pre_turn_input_rejections']} 次，已将重复原句无损合并后补审。逐调用可观测 token 在 codex_audits.csv。账户额度快照与归因限制见 repair_acceptance.json；共享账户差额包含本对话和其他任务，不能等同于审计独占消耗。未使用 OpenAI API 密钥或额度重置券。\n\n修正涵盖原报 SE/SD 的读取、数字与字母脚注、年份区间和科学记数法、来源引用与补丁接口、重复数适用性、累计及跨年统计身份、公式旁表、总碳映射限制、处理身份冲突和跨粒级配对。原始字符串、证据与每次更改均保留，五张核心表结构及科学配置未改。\n\n仍有图形待数字化、部分来源自相矛盾、缺失独立重复、处理身份或结局口径待定等事项。剩余模型意见在 remaining_model_findings.csv，须结合其证据和 certainty 阅读，不能将条数当作真实错误数。10 篇为修复试点，不能据此估计全库正确率，也不标记为分析就绪。\n\n每篇最终候选、交付及审计位置见 paper_results.csv。所有中间版本和失败记录保留，修正记录见 applied_corrections.csv，其中离线重放会重复记录同一已付费补丁，不能将应用行数当作独立错误数。\n'''
    (out/'修复复测报告.md').write_text(text,encoding='utf8')
    print(json.dumps({k:summary[k] for k in ('structure_valid_papers','current_candidates_audited','deepseek_requests','deepseek_cost_cny_estimate','codex_completed','final_audit_findings')},ensure_ascii=False))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);run(p.parse_args().root)
