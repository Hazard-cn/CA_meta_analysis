"""Offline five-table assembly, reproducible accounting and portable reviews."""
import copy,csv,collections,statistics,html,base64,random,math
from common import *
from gate import deduplicate,build_pairs,unit_info
from semantics import normalize_row,normalize_unit,validate_locations
from provenance import bind_provenance

DEST=OUT/'delivery'
def csv_write(path,rows):
    path.parent.mkdir(parents=True,exist_ok=True);fields=list(dict.fromkeys(k for r in rows for k in r))
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for r in rows:w.writerow({k:packed(v) if isinstance(v,(dict,list)) else v for k,v in r.items()})

def figure_rows(pid,inv,b):
    frozen=read(OUT/'frozen_figure_slots.json') if (OUT/'frozen_figure_slots.json').exists() else []
    results=read(OUT/'reading_results.json') if (OUT/'reading_results.json').exists() else []
    values={x['item_id']:(x,r) for r in results if r['status']=='complete' and r['paper_id']==pid for x in r['data']['items']};rows=[]
    arms={a['arm_id']:a for a in inv['treatment_arms']}
    for j in frozen:
        if j['paper_id']!=pid or j['diagnostic']:continue
        for item in j['items']:
            v,receipt=values.get(item['item_id'],({},{}));arm=arms[item['arm_id']]
            site=next((x for x in inv['site_registry'] if x['site_id']==item['site_id']),{})
            stratum=next((x for x in inv['stratum_registry'] if x['stratum_id']==item['stratum_id']),{})
            row={**item,'paper_id':pid,'arm_observation_id':pid+':'+j['job_id']+':'+item['item_id'],'outcome_name_reported':item['outcome_metric'],'site_name_reported':site.get('site_name',''),'stratum_label_reported':stratum.get('stratum_label',''),'mean_value':v.get('mean'),'uncertainty_value':v.get('error'),'uncertainty_type':v.get('error_type','unknown'),'mean_status':'read' if v.get('status')=='read' else 'unreadable','error_status':'read' if v.get('error_status')=='read' else ('not_reported' if v.get('error_status')=='not_reported' else 'ambiguous'),'independent_n':arm.get('independent_n'),'n_unit':arm.get('n_unit','unknown'),'table_figure_id':j['table_figure_id'],'row_context':item['panel_locator'],'column_context':item['x_label'],'visual_locator':v.get('locator',''),'reading_interval_low':v.get('lo'),'reading_interval_high':v.get('hi'),'value_raw':'Terra Batch digitization; not a printed numerical table cell','quality_flags':[] if v.get('status')=='read' else ['unreadable_'+v.get('status','missing_batch_result')],'provenance':copy.deepcopy(j['provenance']),'data_location_type':'figure','source_region_id':j['job_id'],'crop_path':j['crop_path'],'crop_sha256':j['crop_sha256'],'source_pdf_sha256':b['pdf_sha256'],'batch_id':receipt.get('batch_id'),'response_id':receipt.get('response_id'),'extractor':MODEL,'extraction_method':'direct_Terra_Batch_fixed_slots','source_accuracy_verified':False,'analysis_ready':False}
            transport=receipt.get('transport','OpenAI_Batch' if receipt.get('batch_id') else 'unavailable')
            row.update(vision_transport=transport,extraction_method='direct_Terra_fixed_slots_'+transport,
                       value_raw='Terra figure digitization via '+transport+'; not a printed numerical table cell')
            if not v:row['quality_flags']=['unreadable_missing_vision_result']
            actual=v.get('actual_unit')
            if actual:
                if normalize_unit(actual)!=normalize_unit(item['unit_reported']):row['quality_flags'].append('ambiguous_unit_between_planning_and_reading')
                row['unit_reported']=actual
            row=normalize_row(row,inv);validate_locations([row],inv);bind_provenance(row,b);rows.append(row)
    return rows

def scope_guard(row):
    # Universal outcome safety checks preserve raw data; they never repair values.
    text=' '.join(str(row.get(k,'')) for k in ('outcome_name_reported','outcome_metric','measurement_basis','crop_name')).casefold()
    if row['outcome_domain']=='Yield' and any(x in text for x in ('silage','straw','whole plant','biomass yield','forage')):
        row.setdefault('quality_flags',[]).append('ambiguous_target_yield_non_grain_or_seed')
    if row['outcome_domain']=='Yield' and any(x in str(row.get('column_context','')).casefold() for x in ('adjusted','equivalent','price converted')):
        row.setdefault('quality_flags',[]).append('ambiguous_target_yield_adjusted_or_equivalent')
    return row

def assemble():
    DEST.mkdir(exist_ok=True);records=Budget().records();manifest=read(OUT/'blind10_manifest.json')['papers'];frozen=read(OUT/'frozen_figure_slots.json') if (OUT/'frozen_figure_slots.json').exists() else []
    allpairs=[];stats=[];manager=[];core={x:[] for x in ('papers','experiments','treatment_arms','comparisons','observations')}
    for paper in manifest:
        pid=paper['paper_id'];folder=OUT/'papers'/pid;done=read(folder/'text_done.json');reqs=[r for r in records if r['paper']==pid and r['provider']=='deepseek'];oa=[r for r in records if r['paper']==pid and r['provider']=='openai'];b=read(folder/'source_bundle.json')
        inv=read(folder/'inventory.json') if (folder/'inventory.json').exists() else None
        if not inv:stats.append({'paper_id':pid,'sample_design':paper['sample_design'],'mean_pairs':0,'weighted_pairs':0,'status':done['status'],'zero_reason':done.get('error','inventory_unavailable')});continue
        # All completed leaf receipts survive a later sibling budget stop.
        leaves=sorted((folder/'text_parts').glob('*.json'))
        textrows=[r for p in leaves for r in read(p)['observations']] if leaves else read(folder/'text_observations.json')
        rows=textrows+figure_rows(pid,inv,b);rows=[scope_guard(r) for r in rows]
        for r in rows:validate_locations([r],inv)
        clean,duplicates=deduplicate(rows);pairs=build_pairs(pid,inv,clean);save(folder/'merged_observations.json',clean);save(folder/'pairs.json',pairs);save(folder/'duplicates.json',duplicates)
        arms={a['arm_id']:a for a in inv['treatment_arms']};assert all(r['arm_id'] in arms and arms[r['arm_id']]['experiment_id']==r['experiment_id'] for r in clean)
        allpairs+=pairs;core['papers'].append({'paper_id':pid,**inv['paper'],'stage1_main_retained':True,'current_data_admission':inv['admission_confirmed'],'current_admission_reason':inv['admission_reason'],'analysis_ready':False})
        for group in ('experiments','treatment_arms','comparisons'):core[group]+=[{'paper_id':pid,**r} for r in inv[group]]
        core['observations']+=clean;manager.extend({**r,'treatment_management':arms[r['treatment_arm_id']]['management'],'control_management':arms[r['control_arm_id']]['management']} for r in pairs)
        mean=sum(r['mean_tier_pass'] for r in pairs);weighted=sum(r['weighted_tier_pass'] for r in pairs);figurejobs=[j for j in frozen if j['paper_id']==pid and not j['diagnostic']]
        source_reason='; '.join(sorted({v for r in pairs for v in r['mean_blockers']}))
        if not pairs:source_reason='no_shared_observation_key' if inv['comparisons'] and clean else ('no_target_values_in_available_source' if not clean else 'no_declared_tillage_comparison')
        stat={'paper_id':pid,'sample_design':paper['sample_design'],'extracted_design':inv['paper']['study_design_class'],'status':done['status'],'current_data_admission':inv['admission_confirmed'],'observations':len(clean),'candidate_pairs':len(pairs),'mean_pairs':mean,'weighted_pairs':weighted,'mean_pair_pass_rate':mean/len(pairs) if pairs else 0,'weighted_pair_pass_rate':weighted/len(pairs) if pairs else 0,'mean_tillage_only':sum(r['mean_tier_pass'] and r['contrast_class']=='tillage_only' for r in pairs),'mean_joint_intervention':sum(r['mean_tier_pass'] and r['contrast_class']=='joint_intervention' for r in pairs),'mean_unclear_management':sum(r['mean_tier_pass'] and r['contrast_class']=='unclear' for r in pairs),'mean_text_table':sum(r['mean_tier_pass'] and r['data_location_type']=='table_or_text' for r in pairs),'mean_figure':sum(r['mean_tier_pass'] and r['data_location_type']=='figure' for r in pairs),'raw_figure_regions':sum(a['kind']=='figure' for a in b['assets']),'filtered_target_regions':sum(a['action']=='read_figure' for a in inv['assets']),'planned_full_figures':len(figurejobs),'planned_points':sum(len(j['items']) for j in figurejobs),'deepseek_requests':len(reqs),'deepseek_cny':sum(r['cost'] or 0 for r in reqs),'deepseek_1x_cny':sum(ds_cost(json.loads(r['audit']),1) or 0 for r in reqs if r['audit']),'deepseek_2x_cny':sum(ds_cost(json.loads(r['audit']),2) or 0 for r in reqs if r['audit']),'text_seconds':done['seconds'],'actual_failure_splits':done.get('actual_failure_splits',0),'openai_plan_usd':sum(r['cost'] or 0 for r in oa if r['phase']=='plan'),'openai_read_usd':sum(r['cost'] or 0 for r in oa if r['phase']=='read'),'zero_reason':source_reason if not mean else '', 'remaining_mean_blockers':dict(collections.Counter(v for r in pairs for v in r['mean_blockers'])),'remaining_weighted_blockers':dict(collections.Counter(v for r in pairs if r['mean_tier_pass'] for v in r['weighted_blockers'])),'source_accuracy_verified':False,'analysis_ready':False}
        standard_cost=sum(r['cost'] or 0 for r in oa if (json.loads(r['audit'] or '{}')).get('transport')=='OpenAI_Standard_Responses')
        batch_cost=sum(r['cost'] or 0 for r in oa)-standard_cost
        stat.update(openai_standard_usd=standard_cost,openai_batch_actual_usd=batch_cost,
                    openai_batch_equivalent_usd=batch_cost+standard_cost*.5,
                    openai_standard_equivalent_usd=standard_cost+batch_cost*2)
        stats.append(stat)
    csv_write(DEST/'10篇逐篇盘点.csv',stats);csv_write(DEST/'一级配对.csv',allpairs);csv_write(DEST/'management_joined.csv',manager)
    for name,rows in core.items():csv_write(DEST/'five_core_tables'/f'{name}.csv',rows)
    save(DEST/'paper_summary.json',stats);save(DEST/'pairs.json',allpairs)
    summary={'papers':10,'mean_pairs':sum(r['mean_tier_pass'] for r in allpairs),'weighted_pairs':sum(r['weighted_tier_pass'] for r in allpairs),'candidate_pairs':len(allpairs),'papers_with_mean':sum(s['mean_pairs']>0 for s in stats),'papers_with_weighted':sum(s['weighted_pairs']>0 for s in stats),'mean_pair_rate':sum(r['mean_tier_pass'] for r in allpairs)/len(allpairs) if allpairs else 0,'weighted_pair_rate':sum(r['weighted_tier_pass'] for r in allpairs)/len(allpairs) if allpairs else 0,'deepseek_calls':sum(s.get('deepseek_requests',0) for s in stats),'source_accuracy_verified':False,'analysis_ready':False,'full_1874_frozen':True,'new_vision_values_merged':True}
    summary['new_vision_values_merged']=(OUT/'reading_results.json').exists()
    save(DEST/'combined_summary.json',summary);return stats,summary

def account(stats):
    rows=[]
    for r in Budget().records():
        a=json.loads(r['audit']) if r['audit'] else {};u=a.get('usage') or {};rows.append({**{k:r[k] for k in ('key','provider','paper','phase','state','reserved','cost','started','ended')},'batch_id':a.get('batch_id'),'response_id':a.get('response_id'),'usage':u,'transport':a.get('transport','OpenAI_Batch' if a.get('batch_id') else r['provider']),'pricing':a.get('pricing'),'batch_discount_applied':(.5 if a.get('batch_id') else 1) if r['provider']=='openai' else None,'account_invoice_verified':False})
    csv_write(DEST/'API逐请求账单.csv',rows);save(DEST/'api_cost_summary.json',Budget().totals())
    batches=[]
    for p in sorted((OUT/'batches').glob('*/batch_receipt.json')):
        b=read(p);created=b.get('created_at');started=b.get('in_progress_at');ended=b.get('completed_at') or b.get('expired_at') or b.get('failed_at') or b.get('cancelled_at')
        result=read(p.parent/'results.json') if (p.parent/'results.json').exists() else []
        batches.append({'phase':p.parent.name,'batch_id':b['id'],'status':b['status'],'requests':b['request_counts'],'created_at':created,'in_progress_at':started,'completed_at':ended,'queue_seconds':started-created if created and started else None,'run_seconds':ended-started if ended and started else None,'total_seconds':ended-created if ended and created else None,'cost_usd':sum(r.get('cost_usd') or 0 for r in result),'input_tokens':sum((r.get('usage') or {}).get('input_tokens',0) for r in result),'output_tokens':sum((r.get('usage') or {}).get('output_tokens',0) for r in result)})
    csv_write(DEST/'真实Batch运行与账单.csv',batches);save(DEST/'batch_metrics.json',batches)
    standard=[]
    for p in sorted((OUT/'standard_requests').glob('*/result.json')):
        r=read(p);standard.append({k:r.get(k) for k in ('custom_id','paper_id','job_id','phase','status','diagnostic','response_id','cost_usd','usage','started_utc','finished_utc','seconds','maximum_usd','transport','error')})
    save(DEST/'standard_metrics.json',standard);csv_write(DEST/'标准接口运行与账单.csv',standard)
    gates={r['paper_id']:r['gate'] for r in read(BASE/'ingress_results.json')};pool=[r for r in read(STAGE1/'delivery/全部2789篇结构化判定.json') if r['cohort']=='main' and gates[r['paper_id']]['decision']=='retain'];counts=collections.Counter(gates[r['paper_id']].get('study_design_class',r['decision']['study_design_class']) for r in pool)
    projection={'pool_size':len(pool),'pool_design_counts':dict(counts),'strata':{},'full_batch_authorized':False,'openai_soft_stop_usd':90,'openai_hard_stop_usd':100,'deepseek_soft_stop_cny':800,'deepseek_hard_stop_cny':1000,'actual_account_invoice_verified':False,'not_coverage_or_accuracy_guarantee':True}
    for design,n in counts.items():
        sample=[s for s in stats if s['sample_design']==design];k=len(sample)
        projection['strata'][design]={'population_n':n,'sample_n':k,'deepseek_1x_cny':sum(s.get('deepseek_1x_cny',0) for s in sample)/k*n,'deepseek_2x_cny':sum(s.get('deepseek_2x_cny',0) for s in sample)/k*n,'openai_batch_usd':sum(s.get('openai_batch_equivalent_usd',0) for s in sample)/k*n,'openai_standard_usd':sum(s.get('openai_standard_equivalent_usd',0) for s in sample)/k*n,'target_full_figures':sum(s.get('planned_full_figures',0) for s in sample)/k*n,'deepseek_worker_seconds':sum(s.get('text_seconds',0) for s in sample)/k*n}
    for key in ('deepseek_1x_cny','deepseek_2x_cny','openai_batch_usd','openai_standard_usd','target_full_figures','deepseek_worker_seconds'):projection[key]=sum(s[key] for s in projection['strata'].values())
    projection.update(rehearsal_transport=read(OUT/'run_policy.json').get('vision_transport','Batch'),
                      batch_cost_basis='Usage-based estimate at documented 50 percent Batch rate; Standard results do not establish Batch completion latency or a paid Batch reading bill.')
    projection.update(deepseek_ideal_12way_hours=projection['deepseek_worker_seconds']/12/3600,deepseek_ideal_20way_hours=projection['deepseek_worker_seconds']/20/3600,openai_15pct_contingency_usd=projection['openai_batch_usd']*1.15,openai_budget_feasible_at_observed_intensity=projection['openai_batch_usd']*1.15<=90)
    projection['batch_elapsed_extrapolation']='Observed queue time is reported, not linearly scaled; two dependent Batch stages each allow up to 24h, plus extra bounded waves if escrow constrains dispatch.'
    save(DEST/'1874篇全量预算推算.json',projection);return batches,projection

def embed(path):
    p=Path(path);mime='image/jpeg' if p.suffix.lower() in ('.jpg','.jpeg') else 'image/png';return 'data:'+mime+';base64,'+base64.b64encode(p.read_bytes()).decode()
def table(rows,fields):
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(k)+'</th>' for k in fields)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+html.escape(str(r.get(k,'')))+'</td>' for k in fields)+'</tr>' for r in rows)+'</tbody></table></div>'
STYLE='body{font:15px/1.65 system-ui;max-width:1300px;margin:0 auto;padding:26px;color:#192b3a;background:#f6f8fa}section{padding:20px;background:white;border:1px solid #d8e1e8;margin:22px 0}img{max-width:100%;height:auto}table{border-collapse:collapse;font-size:12px}th,td{border:1px solid #d8e1e8;padding:7px;vertical-align:top}th{background:#edf4f9}.scroll{overflow:auto}p,blockquote{overflow-wrap:anywhere}code{overflow-wrap:anywhere}.badge{color:#8d4000}'
def review(stats):
    rng=random.Random(read(OUT/'run_policy.json')['seed']+1);chosen=[]
    for condition in (lambda s:s['sample_design']=='observational_survey',lambda s:s.get('filtered_target_regions',0)>0,lambda s:s.get('mean_text_table',0)>0):
        eligible=[s for s in stats if condition(s) and s['paper_id'] not in chosen]
        if eligible:chosen.append(rng.choice(eligible)['paper_id'])
    remaining=[s['paper_id'] for s in stats if s['paper_id'] not in chosen and (s.get('observations',0)>0 or s.get('filtered_target_regions',0)>0)]
    if len(remaining)<5-len(chosen):remaining=[s['paper_id'] for s in stats if s['paper_id'] not in chosen]
    chosen+=rng.sample(remaining,5-len(chosen));dest=DEST/'review';dest.mkdir(exist_ok=True)
    frozen=read(OUT/'frozen_figure_slots.json') if (OUT/'frozen_figure_slots.json').exists() else []
    jobs=read(OUT/'figure_jobs.json') if (OUT/'figure_jobs.json').exists() else []
    jobs=[{**j,**next((p for p in frozen if p['job_id']==j['job_id']),{'planning_unresolved':['No complete planning receipt; inspect planning errors']})} for j in jobs];links=[]
    for pid in chosen:
        folder=OUT/'papers'/pid;b=read(folder/'source_bundle.json');inv=read(folder/'inventory.json');pairs=read(folder/'pairs.json');obs=read(folder/'merged_observations.json');stat=next(s for s in stats if s['paper_id']==pid);sections=[]
        for a in b['assets']:
            plan=next((x for x in inv['assets'] if x['region_id']==a['region_id']),{})
            if a['kind']!='table' or plan.get('action')!='extract_table':continue
            image='<img loading="lazy" src="'+embed(a['crop_path'])+'">' if a.get('crop_path') and Path(a['crop_path']).exists() else '<p>归档无表格裁图。</p>'
            relevant=[r for r in obs if str(r.get('source_region_id','')).startswith(a['region_id'])]
            src=next((s for s in b['sources'] if s['source_id']=='table_'+a['region_id']),{})
            sections.append('<section><h2>物理页 '+str(a['physical_page'])+' · '+html.escape(plan.get('table_figure_id',a['region_id']))+'</h2><blockquote>'+html.escape(plan.get('caption',''))+'</blockquote>'+image+'<details><summary>已归档结构化表格与模型观测</summary>'+src.get('text','')+table(relevant,['arm_observation_id','arm_id','outcome_metric','measurement_year','soil_depth_top_cm','soil_depth_bottom_cm','mean_value','uncertainty_value','unit_reported','provenance'])+'</details></section>')
        for j in jobs:
            if j['paper_id']!=pid:continue
            relevant=[r for r in obs if r.get('source_region_id')==j['job_id']]
            sections.append('<section><h2>物理页 '+str(j['physical_page'])+' · '+html.escape(j['table_figure_id'])+'</h2><blockquote>'+html.escape(j['caption'])+'</blockquote><img loading="lazy" src="'+embed(j['crop_path'])+'">'+table(relevant,['item_id','arm_id','panel_locator','x_label','measurement_year','mean_value','reading_interval_low','reading_interval_high','uncertainty_value','uncertainty_type','visual_locator'])+'<p>规划未解决项：'+html.escape(packed(j['planning_unresolved']))+'</p></section>')
        body='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>'+pid+' 原图表复核</title><style>'+STYLE+'</style><h1>'+pid+' · 原图表复核</h1><p>'+html.escape(inv['paper']['title'])+'</p><p>PDF SHA256：'+b['pdf_sha256']+'</p><p class="badge">页面内嵌原图，离线可打开。自动门禁通过不等于原文数值已人工核准；本轮未人工改值。</p>'+table([stat],['sample_design','candidate_pairs','mean_pairs','weighted_pairs','deepseek_requests','deepseek_cny','openai_plan_usd','openai_read_usd'])+'<section><h2>方法与处理原文依据</h2>'+table([{'kind':group,'record':r.get('experiment_id',r.get('arm_id')),'quote':r['provenance']} for group in ('experiments','treatment_arms') for r in inv[group]],['kind','record','quote'])+'</section>'+''.join(sections)+'<section><h2>一级配对与门禁</h2>'+table(pairs,['pair_id','outcome_domain','year','treatment_arm_id','control_arm_id','treatment_mean_raw','control_mean_raw','mean_tier_pass','weighted_tier_pass','mean_blockers','weighted_blockers','treatment_provenance','control_provenance'])+'</section></html>'
        (dest/(pid+'.html')).write_text(body,encoding='utf8');links.append('<p><a href="'+pid+'.html">'+pid+'</a> · '+stat['sample_design']+'</p>')
    (dest/'index.html').write_text('<!doctype html><meta charset="utf-8"><title>5篇原图表复核</title><style>'+STYLE+'</style><h1>5篇便携原图表复核</h1><p>固定种子选取，覆盖调查、图值与表格。原图已内嵌各页，无外部依赖。</p>'+''.join(links),encoding='utf8');save(DEST/'review_selection.json',{'seed':read(OUT/'run_policy.json')['seed']+1,'paper_ids':chosen,'count':5})

def main():
    stats,summary=assemble();batches,projection=account(stats);review(stats);print(packed({'summary':summary,'budget':Budget().totals(),'projection':projection,'batches':batches}))
if __name__=='__main__':main()
