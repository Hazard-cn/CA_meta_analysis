from assemble import *
import fitz
def embed(path):
    p=Path(path);mime='image/jpeg' if p.suffix.lower() in ('.jpg','.jpeg') else 'image/png';return 'data:'+mime+';base64,'+base64.b64encode(p.read_bytes()).decode()
def table(rows,fields):
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(k)+'</th>' for k in fields)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+html.escape(str(r.get(k,'')))+'</td>' for k in fields)+'</tr>' for r in rows)+'</tbody></table></div>'
STYLE='body{font:15px/1.65 system-ui;max-width:1300px;margin:0 auto;padding:26px;color:#192b3a;background:#f6f8fa}section{padding:20px;background:white;border:1px solid #d8e1e8;margin:22px 0}img{max-width:100%;height:auto}table{border-collapse:collapse;font-size:12px}th,td{border:1px solid #d8e1e8;padding:7px;vertical-align:top}th{background:#edf4f9}.scroll{overflow:auto}p,blockquote{overflow-wrap:anywhere}code{overflow-wrap:anywhere}.badge{color:#8d4000}'
def review(stats):
    chosen=[p['paper_id'] for p in read(OUT/'wave_manifest.json')['papers']];dest=DEST/'review';dest.mkdir(exist_ok=True)
    links=[]
    for pid in chosen:
        folder=OUT/'papers'/pid;b=read(folder/'source_bundle.json');inv=read(folder/'inventory.json') if (folder/'inventory.json').exists() else {'paper':{'title':Path(b['pdf_path']).name},'assets':[],'experiments':[],'treatment_arms':[]};pairs=read(folder/'pairs.json');obs=read(folder/'merged_observations.json');stat=next(s for s in stats if s['paper_id']==pid);sections=[]
        for a in b['assets']:
            plan=next((x for x in inv['assets'] if x['region_id']==a['region_id']),{})
            if a['kind']!='table' or plan.get('action')!='extract_table':continue
            image='<img loading="lazy" src="'+embed(a['crop_path'])+'">' if a.get('crop_path') and Path(a['crop_path']).exists() else '<p>归档无表格裁图。</p>'
            relevant=[r for r in obs if str(r.get('source_region_id','')).startswith(a['region_id'])]
            src=next((s for s in b['sources'] if s['source_id']=='table_'+a['region_id']),{})
            sections.append('<section><h2>物理页 '+str(a['physical_page'])+' · '+html.escape(plan.get('table_figure_id',a['region_id']))+'</h2><blockquote>'+html.escape(plan.get('caption',''))+'</blockquote>'+image+'<details><summary>已归档结构化表格与模型观测</summary>'+src.get('text','')+table(relevant,['arm_observation_id','arm_id','outcome_metric','measurement_year','soil_depth_top_cm','soil_depth_bottom_cm','mean_value','uncertainty_value','unit_reported','provenance'])+'</details></section>')
        jobs=read(folder/'figure_jobs.json') if (folder/'figure_jobs.json').exists() else []
        frozen=read(folder/'frozen_figure_slots.json') if (folder/'frozen_figure_slots.json').exists() else []
        jobs=[{**j,**next((x for x in frozen if x['job_id']==j['job_id']),{'planning_unresolved':['No complete planning receipt']})} for j in jobs]
        for j in jobs:
            if j['paper_id']!=pid:continue
            relevant=[r for r in obs if r.get('source_region_id')==j['job_id']]
            sections.append('<section><h2>物理页 '+str(j['physical_page'])+' · '+html.escape(j['table_figure_id'])+'</h2><blockquote>'+html.escape(j['caption'])+'</blockquote><img loading="lazy" src="'+embed(j['crop_path'])+'">'+table(relevant,['item_id','arm_id','panel_locator','x_label','measurement_year','mean_value','reading_interval_low','reading_interval_high','uncertainty_value','uncertainty_type','visual_locator'])+'<p>规划未解决项：'+html.escape(packed(j['planning_unresolved']))+'</p></section>')
        if not sections:
            imagefile=dest/(pid+'_source_page.png')
            with fitz.open(b['pdf_path']) as doc:doc[0].get_pixmap(matrix=fitz.Matrix(1.5,1.5),alpha=False).save(imagefile)
            sections.append('<section><h2>原文物理页1</h2><p>本篇本轮没有可展示的目标图表提取结果；保留原文首页供定位。</p><img src="'+embed(imagefile)+'"></section>')
        changes=[r for r in read(DEST/'field_corrections_comparison.json') if r['paper_id']==pid]
        sections.insert(0,'<section><h2>修复前后逐字段对照</h2>'+table(changes,['original_record_id','field','old_value','proposed_value','new_record_id','new_value','repair_status','source_location'])+'</section>')
        for imagefile in sorted((ROOT/'reports/production_wave01_audit3_20261125/evidence').glob(stat['production_id']+'_*.png')):
            sections.append('<section><h2>原抽查来源裁图 · '+html.escape(imagefile.stem)+'</h2><img loading="lazy" src="'+embed(imagefile)+'"></section>')
        body='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>'+pid+' 原图表复核</title><style>'+STYLE+'</style><h1>'+pid+' · 原图表复核</h1><p>'+html.escape(inv['paper']['title'])+'</p><p>PDF SHA256：'+b['pdf_sha256']+'</p><p class="badge">页面内嵌原图，离线可打开。自动门禁通过不等于原文数值已人工核准；本轮未人工改值。</p>'+table([stat],['sample_design','extracted_design','status','candidate_pairs','mean_pairs','weighted_pairs','deepseek_requests','deepseek_cny','openai_plan_usd','openai_read_usd','zero_reason','text_errors','vision_errors'])+'<section><h2>方法与处理原文依据</h2>'+table([{'kind':group,'record':r.get('experiment_id',r.get('arm_id')),'quote':r['provenance']} for group in ('experiments','treatment_arms') for r in inv[group]],['kind','record','quote'])+'</section>'+''.join(sections)+'<section><h2>一级配对与门禁</h2>'+table(pairs,['pair_id','outcome_domain','year','treatment_arm_id','control_arm_id','treatment_mean_raw','control_mean_raw','mean_tier_pass','weighted_tier_pass','mean_blockers','weighted_blockers','treatment_provenance','control_provenance'])+'</section></html>'
        (dest/(pid+'.html')).write_text(body,encoding='utf8');links.append('<p><a href="'+pid+'.html">'+stat['production_id']+'</a> · '+html.escape(inv['paper']['title'])+'</p>')
    (dest/'index.html').write_text('<!doctype html><meta charset="utf-8"><title>三篇修复原图表复核</title><style>'+STYLE+'</style><h1>三篇修复便携原图表复核</h1><p>仅本次授权的三篇修复验证，不新增盲抽。原图已内嵌各页，无外部依赖。</p>'+''.join(links),encoding='utf8');save(DEST/'review_selection.json',{'selection':'user_authorized_repair_only','paper_ids':chosen,'count':len(chosen)})
