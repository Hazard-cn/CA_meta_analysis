"""Build a local source/result gallery and explicit, non-accuracy run metrics."""
from pathlib import Path
from collections import Counter
import json,hashlib,csv,html,zipfile
import pymupdf as fitz
from PIL import Image
from bs4 import BeautifulSoup
ROOT=Path(__file__).resolve().parents[3];CODE=Path(__file__).parent
OUT=ROOT/'reports/ocr_v160_local_20261112/round_01';RESULTS=OUT/'results'
def read(p):return json.loads(p.read_text(encoding='utf-8'))
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def safe_table(raw):
    soup=BeautifulSoup(raw,'html.parser')
    for tag in soup.find_all(['script','style','iframe','object','embed','link','meta']):tag.decompose()
    for tag in soup.find_all(True):
        tag.attrs={k:v for k,v in tag.attrs.items() if k in {'rowspan','colspan'}}
    return str(soup)
def main():
    summary=read(RESULTS/'summary.json');sample=read(OUT/'selection_manifest.json')
    release=read(OUT/'frozen_release.json');oldhashes=read(OUT/'preserved_inputs_sha256.json')
    assert all(digest(Path(p))==h for p,h in oldhashes.items()),'predecessor modified'
    assert all(digest(CODE/n)==h for n,h in release['runtime_code_sha256'].items()),'frozen code changed'
    evidence=OUT/'evidence';evidence.mkdir(exist_ok=True)
    pages=[];rows=[];checks=[]
    for source in sample['selected']:
        pdf=OUT/'input'/source['pdf'];assert digest(pdf)==source['sha256']
        targets=read(RESULTS/source['code']/'targets.json')
        assert targets['source_sha256']==source['sha256']
        with fitz.open(pdf) as doc:
            for target in targets['targets']:
                key=source['code']+'_'+target['id'];rd=RESULTS/source['code']/target['id'];rec=read(rd/'record.json')
                page=doc[target['pdf_page']-1];rotation=target['orientation']['rotation_clockwise']
                for kind,bbox in [('crop',target['source_bbox_points']),('context',target.get('context_bbox_points',target['source_bbox_points']))]:
                    pix=page.get_pixmap(dpi=200,colorspace=fitz.csRGB,clip=fitz.Rect(bbox),alpha=False)
                    im=Image.frombytes('RGB',[pix.width,pix.height],pix.samples).rotate(-rotation,expand=True)
                    im.save(evidence/(key+'_'+kind+'.png'))
                call=read(rd/'baseline/call.json') if (rd/'baseline/call.json').exists() else {}
                checks.append({'id':key,'regenerated_crop_sha256_matches_model_input':digest(evidence/(key+'_crop.png'))==call.get('input_sha256')})
                d=read(rd/'diagnostics.json') if (rd/'diagnostics.json').exists() else {}
                issues=d.get('validation',{}).get('suspected_content_conflicts',[])
                row={k:rec.get(k) for k in ['paper','region','pdf_page','status','panel_count','parse_error','geometry_reliable','validation_route','suspected_conflicts','changes','wall_seconds']}
                row['name']=source['name'];rows.append(row)
                raw=(rd/'baseline/raw_table.html').read_text(encoding='utf-8') if (rd/'baseline/raw_table.html').exists() else ''
                candidate=(rd/'candidate_table.html').read_text(encoding='utf-8') if (rd/'candidate_table.html').exists() else ''
                reviewed_dir=OUT/'reviewed'/key
                reviewed_html=''
                if (reviewed_dir/'review.json').exists():
                    rv=read(reviewed_dir/'review.json')
                    reviewed_html='<h3>原图复核副本</h3><p>'+html.escape(rv['scope'])+'<br>状态：'+html.escape(rv['classification'])+'；复核修改 '+str(rv['changes'])+' 项。</p>'+safe_table((reviewed_dir/'reviewed_table.html').read_text(encoding='utf-8'))
                pages.append(f'<section id="{key}"><h2>{key} · PDF第{target["pdf_page"]}页</h2><p>{html.escape(source["name"])}</p>'
                  f'<p>状态：{html.escape(str(rec.get("status")))}；路线：{html.escape(str(rec.get("validation_route")))}；自动修改：{rec.get("changes",0)}。原图准确性未自动认证。</p>'
                  f'<img loading="lazy" src="evidence/{key}_crop.png"><details><summary>查看更大范围原图</summary><img loading="lazy" src="evidence/{key}_context.png"></details>'
                  f'<div class="columns"><div><h3>原始OCR</h3>{safe_table(raw)}</div><div><h3>v1.6候选结果</h3>{safe_table(candidate)}</div></div>'
                  f'{reviewed_html}<details><summary>自动警报及修改依据</summary><pre>{html.escape(json.dumps({"conflicts":issues,"changes":d.get("changes",[]),"limits":rec.get("capability_limits",[])},ensure_ascii=False,indent=2))}</pre></details></section>')
    scan=read(RESULTS/'scan_summary.json');queue=read(RESULTS/'detection_review_queue.json')
    paper_metrics=[]
    for s in sample['selected']:
        targets=read(RESULTS/s['code']/'targets.json');subset=[r for r in rows if r['paper']==s['code']]
        paper_metrics.append({'code':s['code'],'paper_id':s['paper_id'],'name':s['name'],'pages':s['pages'],'tables':len(targets['targets']),
            'figures_detected_only':len(targets.get('figures',[])),'failed_regions':sum(r['status']!='processed' for r in subset),
            'regions_with_automatic_alerts':sum(bool(r.get('suspected_conflicts')) for r in subset),
            'regions_with_changes':sum(bool(r.get('changes')) for r in subset)})
    cost=read(OUT/'session_cost.json') if (OUT/'session_cost.json').exists() else {}
    review=read(OUT/'visual_review.json') if (OUT/'visual_review.json').exists() else {'reviewed_regions':0,'scope':'not_yet_reviewed'}
    sessions=[read(p) for p in sorted((OUT/'sessions').glob('*/resource_summary.json'))]
    timing={'successful_session_wall_seconds':sum(s['wall_seconds'] for s in sessions if s['exit_code']==0),
            'unique_40_region_prediction_seconds':sum(read(p)['predict_seconds'] for p in RESULTS.glob('N*/p*/baseline/call.json')),
            'fresh_calls_in_continuation':sum(bool(t.get('calls')) for t in summary['tables']),
            'cached_pilot_calls_in_continuation':sum(bool(t.get('cached_call')) for t in summary['tables']),
            'sessions':sessions,'scope':'Pilot plus continuation; no double counting cached OCR calls. Setup, visual review and initial failed DLL attempt excluded.'}
    patch=read(OUT.parent/'patch_replay_v2_final/summary.json')
    metrics={'version':'1.6.0','status':summary['status'],'papers':len(paper_metrics),'pages':sum(s['pages'] for s in sample['selected']),
        'regions':len(rows),'panels':sum(r.get('panel_count') or 0 for r in rows),'regions_failed':sum(r['status']!='processed' for r in rows),
        'validation_routes':dict(Counter(r.get('validation_route') for r in rows)),
        'regions_with_parse_errors':sum(bool(r.get('parse_error')) for r in rows),
        'regions_with_full_geometry':sum(bool(r.get('geometry_reliable')) for r in rows),
        'regions_with_automatic_alerts':sum(bool(r.get('suspected_conflicts')) for r in rows),'regions_with_changes':sum(bool(r.get('changes')) for r in rows),
        'automatic_changes':sum(r.get('changes') or 0 for r in rows),'possible_detection_gaps':queue,
        'timing':timing,
        'tests_passed_before_frozen_run':56,'tests_passed_after_alert_patch':63,'patch_replay_regions':len(patch['records']),
        'prior_regions_replayed':31,'original_inputs_preserved':True,'frozen_runtime_code_unchanged':True,
        'crop_regeneration':checks,'visual_review':review,'cost':cost,'source_accuracy_verified':False,'analysis_ready':False,'full_corpus_run':False}
    (OUT/'performance_and_quality.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2),encoding='utf-8')
    (OUT/'per_paper_metrics.json').write_text(json.dumps(paper_metrics,ensure_ascii=False,indent=2),encoding='utf-8')
    with (OUT/'region_results.csv').open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    titles='\n\n'.join(f'{s["code"]}：{s["name"]}，{s["pages"]}页。' for s in sample['selected'])
    md=f'''# v1.6.0 十篇新文献本地测试

已处理{metrics['papers']}篇、{metrics['pages']}页，检测到{metrics['regions']}个表格区域，输出{metrics['panels']}个面板；失败区域{metrics['regions_failed']}个。这是流程完成统计，不是准确率。

运行前56项测试通过，旧31区域离线回放完成。新十篇排除此前55份来源，代码和样本在推理前冻结。首轮结果完整保留；后续独立local2补丁新增重复行与单位指数括号警报，63项测试通过，31个旧区域加40个新区的CPU回放确认候选文本与几何结果未改变。原始版本、输入PDF和历史输出校验未变化。

自动内容警报涉及{metrics['regions_with_automatic_alerts']}个区域，自动修改{metrics['automatic_changes']}项，涉及{metrics['regions_with_changes']}个区域。可能定位缺口{len(queue)}页，需对照原图；表题代理可能包含正文引用，不能直接视为漏表。

单篇试跑与十篇续跑合计{timing['successful_session_wall_seconds']/60:.2f}分钟，其中40个区域的唯一模型推理合计{timing['unique_40_region_prediction_seconds']:.2f}秒。续跑复用3个已完成区域，新推理37个。进程内存峰值{max(s['peak_process_tree_rss_bytes'] for s in sessions)/1024**3:.2f} GiB，最低可用内存{min(s['minimum_available_ram_bytes'] for s in sessions)/1024**3:.2f} GiB。GPU占用接近6 GiB，含桌面占用；本次无显存或内存中断。时间不含环境准备、原图复核与最初DLL加载失败的45秒。

本轮本地测试新增云端费用为0；本地电费未测量。此前按用户要求终止的Colab准备阶段费用单独记录，不计入本地运行。

助手原图复核19/40个区域，覆盖十篇以及全部10个自动警报区域。14处在核对范围内未发现实质错误；1处上下两段列结构不同，数值正确但绑定仍待分段；4处在独立复核副本中更正，共37项单元格或行修改。其余21处尚未逐格核对。

4处更正分别为：N005第10页将OCR擅自补点的0.004恢复为原图0004，标准化数值留空待确认；N008第5页修正两个R平方表头；N010第5页修正28个单位指数中的多余右括号；N010第6页修正行标签错配并移除两条经原图确认的重复输出。更正不写回原始OCR，也不作为通用脚本的固定答案。

定位核查为98页概览加争议区域放大。初始概览漏记N004两处表格，其中一处是Figure 3内PCA嵌表，修正后40个区域的页码和数量吻合。此范围不能证明所有标题、裁框外脚注及像素边界完整。

下一阶段目标已确定为Google Colab L4。local2的通用CPU模块可移植，Windows DLL补丁仅用于本机。全量输出应作为候选表和待复核队列，不能直接认证为可分析数据。本次未启动全库运行。

完整对照见同目录HTML。未完整核对全部数据格、裁框外脚注、误差定义、独立重复数或试验家族；未进行图形数值提取、效应估计或全库运行。所有source_accuracy_verified和analysis_ready保持false。

## 新文献清单

{titles}
'''
    (OUT/'REPORT.md').write_text(md,encoding='utf-8')
    style='body{font:16px/1.6 system-ui;margin:28px;color:#172631}section{border-top:2px solid #52728a;padding:20px 0}img{max-width:100%}table{border-collapse:collapse;font-size:13px}td,th{border:1px solid #bbc8d0;padding:4px}pre{white-space:pre-wrap;overflow-wrap:anywhere}.columns{display:grid;grid-template-columns:1fr 1fr;gap:24px}.columns>div{overflow:auto}h1,h2{color:#17465c}'
    intro='<h1>v1.6.0 十篇新文献本地测试与原图对照</h1><p>自动检查不构成准确率认证；所有原始OCR与修改依据保留。</p><pre>'+html.escape(md.split('## 新文献清单')[0])+'</pre>'
    (OUT/'REPORT.html').write_text('<!doctype html><meta charset="utf-8"><title>v1.6 十篇测试</title><style>'+style+'</style>'+intro+''.join(pages),encoding='utf-8')
    print(json.dumps({k:v for k,v in metrics.items() if k not in ['crop_regeneration','visual_review','cost']},ensure_ascii=False))
if __name__=='__main__':main()
