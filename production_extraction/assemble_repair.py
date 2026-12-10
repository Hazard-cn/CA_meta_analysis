"""Read-only assembly of offline/paid results; never makes API calls."""
import collections,copy,html,math,statistics,shutil,zipfile
from common import *
from gate import build_pairs,deduplicate,unit_info
from provenance import bind_provenance
from strata import infer_stratum
from offline_replay import csv_write
from vision_compact import LUNA,TERRA,escalate,chunk_items

def combine_text():
    dest=OUT/'delivery';dest.mkdir(exist_ok=True);scope=read(OUT/'task_scope.json');changed=set(scope['text_retest_ids']);allpairs=[];stats=[];manager=[];core=collections.defaultdict(list)
    for paper in read(BASE/'blind25_manifest.json')['papers']:
        pid=paper['paper_id'];repaired=OUT/'papers'/pid;old=OUT/'step1_offline/papers'/pid
        use_new=pid in changed and (repaired/'inventory.json').exists() and (repaired/'text_observations.json').exists()
        invpath=(repaired if use_new else old)/'inventory.json'
        if not invpath.exists():stats.append({'paper_id':pid,'mean_pairs':0,'weighted_pairs':0,'status':'no_inventory'});continue
        inv=read(invpath);bundle=read(BASE/'papers'/pid/'source_bundle.json')
        if use_new:
            rows=read(repaired/'text_observations.json');p=BASE/'papers'/pid/'figure_observations.json'
            if p.exists():rows+=read(p)
            for r in rows:bind_provenance(r,bundle);infer_stratum(r,bundle)
        else:rows=read(old/'observations.json')
        for r in rows:r.pop('value_conflict',None);r.pop('duplicate_observation_ids',None)
        clean,dups=deduplicate(rows);pairs=build_pairs(pid,inv,clean);allpairs.extend(pairs)
        arms={a['arm_id']:a for a in inv['treatment_arms']};exps={e['experiment_id'] for e in inv['experiments']};orphans=[r for r in clean if r['arm_id'] not in arms or r['experiment_id'] not in exps]
        reason=';'.join(sorted({x for r in pairs for x in r['mean_blockers']})) if not any(r['mean_tier_pass'] for r in pairs) else ''
        if not pairs:reason='no_shared_observation_keys_across_declared_comparison' if inv['comparisons'] else 'no_eligible_declared_comparison'
        stats.append({'paper_id':pid,'study_design_class':inv['paper']['study_design_class'],'text_retested':use_new,'observations':len(clean),'orphan_observations':len(orphans),'candidate_pairs':len(pairs),'mean_pairs':sum(r['mean_tier_pass'] for r in pairs),'weighted_pairs':sum(r['weighted_tier_pass'] for r in pairs),'zero_reason':reason})
        core['papers'].append({'paper_id':pid,**inv['paper']})
        for group in ('experiments','treatment_arms','comparisons'):core[group].extend({'paper_id':pid,**r} for r in inv[group])
        core['observations'].extend(clean)
        manager.extend({**r,'treatment_management':arms[r['treatment_arm_id']]['management'],'control_management':arms[r['control_arm_id']]['management']} for r in pairs)
    csv_write(dest/'25篇修复后盘点.csv',stats);csv_write(dest/'一级配对.csv',allpairs);csv_write(dest/'management_joined.csv',manager)
    for name,rows in core.items():csv_write(dest/'five_core_tables'/f'{name}.csv',rows)
    save(dest/'pairs.json',allpairs);save(dest/'paper_summary.json',stats)
    result={'candidate_pairs':len(allpairs),'mean_pairs':sum(r['mean_tier_pass'] for r in allpairs),'weighted_pairs':sum(r['weighted_tier_pass'] for r in allpairs),'orphan_observations':sum(r.get('orphan_observations',0) for r in stats),'new_vision_values_merged':False,'notes':'Paid visual comparison is a separate development benchmark; old 25-paper figure receipts retained in these pairing outputs.'}
    save(dest/'combined_summary.json',result);return result

def vision_metrics():
    plan=read(OUT/'compact_vision_plan.json');run=read(OUT/'compact_vision_summary.json');byjob={(j.get('paper_id'),j.get('region_id')):j for j in run['jobs']};rows=[];figures=[];tokens=[]
    for job in plan['jobs']:
        result=byjob.get((job['paper_id'],job['region_id']),{});models=result.get('models',{});a={r['item_id']:r for r in models.get(LUNA,{}).get('items',[])};b={r['item_id']:r for r in models.get(TERRA,{}).get('items',[])};itemrows=[]
        for item in job['items']:
            x=a.get(item['item_id']);y=b.get(item['item_id']);both=bool(x and y and x['status']=='read' and y['status']=='read' and x['mean'] is not None and y['mean'] is not None)
            unit_agreement=bool(x and y and x['actual_unit'] and y['actual_unit'] and unit_info(x['actual_unit'])==unit_info(y['actual_unit']))
            both=both and unit_agreement
            error=abs(x['mean']-y['mean']) if both else None;den=max(abs(x['mean']),abs(y['mean'])) if both else None
            r={'paper_id':job['paper_id'],'region_id':job['region_id'],'physical_page':job['physical_page'],'figure':job['table_figure_id'],**item,'luna_status':x['status'] if x else 'request_failed','terra_status':y['status'] if y else 'request_failed','luna_mean':x['mean'] if x else None,'terra_mean':y['mean'] if y else None,'luna_interval':[x['lo'],x['hi']] if x else None,'terra_interval':[y['lo'],y['hi']] if y else None,'shared_item_id':bool(x and y),'luna_actual_unit':x['actual_unit'] if x else None,'terra_actual_unit':y['actual_unit'] if y else None,'unit_agreement':unit_agreement,'both_numeric':both,'absolute_difference':error,'relative_difference':error/den if den else None,'within_5pct':error/den<=.05 if den else None,'intervals_overlap':max(x['lo'],y['lo'])<=min(x['hi'],y['hi']) if both else None,'luna_escalation_reasons':escalate(x) if x else [],'luna_error_type':x['error_type'] if x else None,'terra_error_type':y['error_type'] if y else None,'source_accuracy_verified':False};rows.append(r);itemrows.append(r)
        # Entire Terra response cost is a conservative upper bound for rerouting a subset.
        anyup=any(r['luna_escalation_reasons'] for r in itemrows);costs={m:models.get(m,{}).get('usd',0) for m in (LUNA,TERRA)}
        oldtokens={};newtokens={};outtokens={}
        for model in (LUNA,TERRA):
            pp=BASE/'vision_requests'/job['paper_id']/job['region_id']/model/'provider_receipt.json';oldrec=read(pp) if pp.exists() else {};oldtokens[model]=(oldrec.get('usage') or {}).get('input_tokens')
            reqs=list((OUT/'compact_vision'/job['paper_id']/job['region_id']/model).glob('*/request.json'))
            newtokens[model]=sum(read(p)['input_count']['input_tokens'] for p in reqs)
            for p in reqs:tokens.append({'paper_id':job['paper_id'],'region_id':job['region_id'],'model':model,'input_tokens':read(p)['input_count']['input_tokens'],'slots':len(read(p)['payload']['target_items'])})
            outtokens[model]=sum((p.get('usage') or {}).get('output_tokens',0) for p in models.get(model,{}).get('parts',[]))
        figures.append({'paper_id':job['paper_id'],'region_id':job['region_id'],'slots':len(itemrows),'shared_item_ids':sum(r['shared_item_id'] for r in itemrows),'both_numeric':sum(r['both_numeric'] for r in itemrows),'within_5pct':sum(r['within_5pct'] is True for r in itemrows),'intervals_overlap':sum(r['intervals_overlap'] is True for r in itemrows),'escalate_points':sum(bool(r['luna_escalation_reasons']) for r in itemrows),'escalate_figure':anyup,'luna_usd':costs[LUNA],'terra_usd':costs[TERRA],'router_usd_upper':costs[LUNA]+(costs[TERRA] if anyup else 0),'luna_seconds':models.get(LUNA,{}).get('seconds',0),'terra_seconds':models.get(TERRA,{}).get('seconds',0),'old_input_tokens':oldtokens[TERRA],'new_input_tokens_total':newtokens[TERRA],'new_output_tokens_total':outtokens[TERRA],'old_input_tokens_luna':oldtokens[LUNA],'new_input_tokens_total_luna':newtokens[LUNA]})
    total=len(rows);numeric=sum(r['both_numeric'] for r in rows);oldinput=sum(f['old_input_tokens'] or 0 for f in figures);newinput=sum(f['new_input_tokens_total'] for f in figures)
    summary={'figures':len(figures),'papers':len({f['paper_id'] for f in figures}),'frozen_slots':total,'shared_item_ids':sum(r['shared_item_id'] for r in rows),'shared_item_rate':sum(r['shared_item_id'] for r in rows)/total,'both_numeric':numeric,'within_5pct':sum(r['within_5pct'] is True for r in rows),'within_5pct_rate':sum(r['within_5pct'] is True for r in rows)/numeric if numeric else None,'interval_overlap_count':sum(r['intervals_overlap'] is True for r in rows),'interval_overlap_rate':sum(r['intervals_overlap'] is True for r in rows)/numeric if numeric else None,'luna_read':sum(r['luna_status']=='read' for r in rows),'terra_read':sum(r['terra_status']=='read' for r in rows),'luna_statuses':dict(collections.Counter(r['luna_status'] for r in rows)),'terra_statuses':dict(collections.Counter(r['terra_status'] for r in rows)),'escalated_points':sum(bool(r['luna_escalation_reasons']) for r in rows),'escalated_figures':sum(f['escalate_figure'] for f in figures),'escalation_reasons':dict(collections.Counter(x for r in rows for x in r['luna_escalation_reasons'])),'luna_usd':sum(f['luna_usd'] for f in figures),'terra_usd':sum(f['terra_usd'] for f in figures),'router_usd_upper':sum(f['router_usd_upper'] for f in figures),'old_input_tokens_same_figures':oldinput,'new_input_tokens_same_figures':newinput,'input_reduction_fraction':1-newinput/oldinput if oldinput else None,'new_mean_input_per_request':statistics.mean(t['input_tokens'] for t in tokens),'wall_seconds':run['wall_seconds'],'source_accuracy_verified':False,'independent_accuracy':None,'subset_router_cost_measured':False,'coverage_caveat':plan['selection_condition'],'old_numeric_values_sent':False}
    summary['unflagged_comparable_points']=sum(r['both_numeric'] and not r['luna_escalation_reasons'] for r in rows)
    summary['unflagged_difference_above_5pct']=sum(r['within_5pct'] is False and not r['luna_escalation_reasons'] for r in rows)
    summary['unit_mismatch_points']=sum(r['shared_item_id'] and not r['unit_agreement'] for r in rows)
    csv_write(OUT/'delivery/12张图费用与路由.csv',figures);csv_write(OUT/'delivery/图点同键对照.csv',rows);csv_write(OUT/'delivery/图值逐请求token.csv',tokens);save(OUT/'delivery/vision_metrics.json',summary)
    return summary,figures,rows

def projection(v,figures):
    pool=1874;expected_graphs=39/25*pool
    avg_t=v['terra_usd']/len(figures);avg_r=v['router_usd_upper']/len(figures);avg_l=v['luna_usd']/len(figures)
    # Planning reserve is deliberately explicit and not claimed as a measured API cost.
    planning_reserve=5;production_reserve=10
    result={'pool_papers':pool,'original_account_balance_usd':131.46,'graph_intensity_source':'original 25-paper filter: 39 regions / 25 papers','expected_graphs':expected_graphs,'direct_terra_standard_usd':avg_t*expected_graphs,'direct_terra_batch_usd':avg_t*expected_graphs*.5,'router_standard_upper_usd':avg_r*expected_graphs,'router_batch_upper_usd':avg_r*expected_graphs*.5,'luna_only_standard_usd':avg_l*expected_graphs,'planning_budget_reserve_usd':planning_reserve,'transport_retry_reserve_usd':production_reserve,'batch_discount_documented_not_benchmarked':True,'batch_turnaround_hours':24,'hard_cap_usd':100,'soft_stop_usd':90,'not_full_coverage_or_accuracy_guarantee':True,'full_batch_authorized':False}
    result['direct_terra_batch_with_reserves_usd']=result['direct_terra_batch_usd']+planning_reserve+production_reserve
    result['router_batch_with_reserves_upper_usd']=result['router_batch_upper_usd']+planning_reserve+production_reserve
    result['direct_batch_graph_capacity_at_current_average']=(100-planning_reserve-production_reserve)/(avg_t*.5) if avg_t else None
    result['direct_batch_cost_headroom_multiplier']=(100-planning_reserve-production_reserve)/(result['direct_terra_batch_usd']) if avg_t else None
    result['mechanical_control']='Reserve worst-case image input + max output cost for every batch request before submission. Pending and unknown requests consume full reservation. At USD90 stop ordinary scheduling; no reservation may exceed aggregate USD100. Remaining items stay queued, never silently counted complete.'
    bound=sum(read(p)['max_usd'] for p in (OUT/'compact_vision').glob('*/*/'+TERRA+'/*/request.json'))
    result['sample_terra_request_maximum_usd']=bound
    result['batch_max_token_reservation_at_projected_graph_density_usd']=bound/len(figures)*expected_graphs*.5+planning_reserve+production_reserve
    result['double_observed_graph_cost_batch_with_reserves_usd']=result['direct_terra_batch_usd']*2+planning_reserve+production_reserve
    result['standard_fallback_with_reserves_usd']=result['direct_terra_standard_usd']+planning_reserve+production_reserve
    save(OUT/'delivery/full1874_budget_projection.json',result);return result

def review_html(v,rows,figures):
    dest=OUT/'delivery';assets=dest/'review_images';assets.mkdir(exist_ok=True);plan=read(OUT/'compact_vision_plan.json');sections=[]
    for job in plan['jobs']:
        name=job['paper_id']+'_'+job['region_id']+Path(job['crop_path']).suffix;shutil.copyfile(job['crop_path'],assets/name)
        rr=[r for r in rows if r['paper_id']==job['paper_id'] and r['region_id']==job['region_id']]
        table=''.join('<tr>'+''.join('<td>'+html.escape(str(x))+'</td>' for x in [r['item_id'],r['arm_id'],r['outcome_metric'],r['measurement_year'],r['timepoint_within_year'],r['luna_mean'],r['terra_mean'],r['intervals_overlap'],r['luna_escalation_reasons']])+'</tr>' for r in rr)
        sections.append(f'<section><h2>{html.escape(job["paper_id"])} · 物理页 {job["physical_page"]} · {html.escape(job["table_figure_id"])}</h2><p>PDF SHA256: {job["source_pdf_sha256"]}</p><blockquote>{html.escape(job["caption"])}</blockquote><img loading="lazy" src="review_images/{name}"><details><summary>展开 {len(rr)} 个同键点位</summary><table><thead><tr><th>item_id</th><th>处理</th><th>指标</th><th>年份</th><th>时点</th><th>Luna</th><th>Terra</th><th>区间重叠</th><th>升级原因</th></tr></thead><tbody>{table}</tbody></table></details></section>')
    body='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>图值同键补测复核包</title><style>body{font:16px/1.65 system-ui;max-width:1280px;margin:auto;padding:24px;background:#f5f6f8;color:#172331}section{background:white;padding:24px;margin:24px 0;border:1px solid #ddd;border-radius:8px}img{max-width:100%;max-height:850px;object-fit:contain}table{border-collapse:collapse;font-size:13px;width:100%}td,th{border:1px solid #ddd;padding:6px;text-align:left}details{overflow:auto}blockquote{margin:12px 0;color:#40566b}p{overflow-wrap:anywhere}</style><h1>6 篇、12 张图的同键补测</h1><p>保留原图、原图注、物理页码和 PDF SHA256。旧均值没有作为输入。本页面供用户独立复核；模型一致性不等于原图真值准确率。当前点位清单沿用已有非数值元数据，未验证是否覆盖原图所有点位。</p>'+''.join(sections)+'</html>'
    (dest/'图值同键复核.html').write_text(body,encoding='utf8')

def main():
    assert (OUT/'text_retest_summary.json').exists() and (OUT/'compact_vision_summary.json').exists()
    combined=combine_text();v,figures,rows=vision_metrics();p=projection(v,figures);review_html(v,rows,figures)
    budget=Budget();records=budget.records();assert not any(r['state']=='reserved' for r in records)
    csv_write(OUT/'delivery/API逐请求账单.csv',[{k:r[k] for k in ('request_key','provider','phase','paper_id','state','reserved','cost','actual_cny','usd','started','ended')} for r in records])
    save(OUT/'delivery/api_cost_summary.json',budget.totals())
    print(packed({'offline':read(OUT/'step1_offline/summary.json'),'combined':combined,'vision':v,'projection':p,'budget':budget.totals()}))
if __name__=='__main__':main()
