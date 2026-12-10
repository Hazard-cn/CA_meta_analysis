"""Package the bounded rerun, original image evidence and per-cell audit."""
from pathlib import Path
from collections import Counter,defaultdict
import csv,hashlib,html,json,shutil,sys,zipfile
from source_geometry_guard import canonical,parse_table
from prepare_regions import html_grid

ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr6_L4_repair_v141'
INPUT=OUT/'input_bundle';RAW=OUT/'raw_results'
def load(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def save(p,x):Path(p).write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8')

def main():
    manifest=load(INPUT/'manifest.json');run=load(RAW/'summary.json');audit=load(OUT/'all_cell_comparisons.json')
    old=load(ROOT/'reports/ocr20_L4_review_20261111/archive_and_table_audit.json')
    oldtimes={(t['paper'],t['id']):t['predict_seconds'] for t in old['tables']}
    byregion=defaultdict(list)
    for r in run['tiles']:byregion[r['region']].append(r)
    retry=load(OUT/'retry_raw_results/summary.json') if (OUT/'retry_raw_results/summary.json').exists() else {'tiles':[],'sum_predict_seconds':0,'worker_wall_seconds':0}
    for r in retry['tiles']:byregion[r['region']].append(r)
    rows=[];cards=[];index=[]
    sys.path.insert(0,str(ROOT/'reports/ocr20_L4_20261111/runner_v140'))
    from run_vl_tables import export_cells
    for region in manifest['regions']:
        key=region['key'];dest=OUT/'reconciled'/key;ref=load(INPUT/key/'source_grid.json')
        (INPUT/key/'source_grid.html').write_text('<meta charset="utf-8"><style>td{border:1px solid #bbb;padding:5px;white-space:nowrap}table{border-collapse:collapse}</style>'+html_grid(ref),encoding='utf-8')
        content=(dest/'source_reconciled_table.html').read_text(encoding='utf-8')
        exported=export_cells(content,dest,'source_reconciled_table')
        assert sum(len(t['cells']) for t in exported)==len(ref['cells'])
        checks=load(dest/'cell_audit.json')['tile_checks'];rr=[r for r in audit if r['region']==key]
        row={'region':key,'old_predict_seconds':oldtimes[(region['paper'],region['region'])],'new_predict_seconds':sum(t.get('predict_seconds',0) for t in byregion[key]),'tiles':len(region['tiles']),'predict_calls':len(byregion[key]),'shape_pass_tiles':sum(c['positional_binding_allowed'] for c in checks),'source_cells':len(rr),'ocr_text_matches_at_bound_positions':sum(r['decision']=='ocr_agrees_with_source' for r in rr),'source_bound_reconstruction_cells':sum(r['decision']!='ocr_agrees_with_source' for r in rr)}
        rows.append(row)
        table_html='<style>table{border-collapse:collapse;font:16px/1.7 Georgia}td{border:1px solid #aaa;padding:6px;white-space:nowrap}sup,sub{font-size:70%}</style>'+content
        (dest/'corrected_preview.html').write_text('<!doctype html><meta charset="utf-8">'+table_html,encoding='utf-8')
        diffrows=[]
        for cell in rr:
            observations='<hr>'.join(html.escape(o['html']) for o in cell['observations']) or '结构检查未通过，不做强行位置绑定'
            diffrows.append(f'<tr><td>{cell["row"]+1}</td><td>{cell["column"]+1}</td><td>{cell["source_html"]}</td><td>{observations}</td><td>{"一致" if cell["decision"]=="ocr_agrees_with_source" else "按来源重建，保留原输出"}</td></tr>')
        review='<h2>逐格来源对照</h2><table><tr><th>行</th><th>列</th><th>来源</th><th>模型原文</th><th>处置</th></tr>'+''.join(diffrows)+'</table>'
        page=f'<!doctype html><meta charset="utf-8"><title>{key} 来源核对</title><style>body{{font:15px/1.7 system-ui;margin:24px}}img{{max-width:100%}}table{{border-collapse:collapse}}td,th{{border:1px solid #bbb;padding:5px}}td{{max-width:550px;overflow-wrap:anywhere}}.scroll{{overflow:auto}}</style><h1>{key}</h1><p>原始模型预测与来源重建分开保存。行列编号从1开始；合并单元格只计锚点。</p><img src="../../input_bundle/{key}/original_300dpi.png"><h2>来源重建副本</h2><div class="scroll">{content}</div>{review}'
        (dest/'打开查看_逐格核对.html').write_text(page,encoding='utf-8')
        cards.append(f'<li><a href="reconciled/{key}/打开查看_逐格核对.html">{key}：{len(rr)}格</a>，推理{row["new_predict_seconds"]:.2f}秒，{row["shape_pass_tiles"]}/{row["tiles"]}个图块形状匹配</li>')
    with (OUT/'逐区域速度与检查.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    save(OUT/'region_comparison.json',rows)
    with (OUT/'逐项核对.csv').open('w',encoding='utf-8-sig',newline='') as f:
        cols=['region','row','column','source_html','decision','source_status','manual_review_status','observations'];w=csv.DictWriter(f,fieldnames=cols,extrasaction='ignore');w.writeheader()
        for cell in audit:w.writerow({**cell,'observations':json.dumps(cell['observations'],ensure_ascii=False)})
    summary={'regions':6,'tiles':len(run['tiles']),'predict_calls_including_retry':len(run['tiles'])+len(retry['tiles']),'source_cells':len(audit),'old_predict_seconds':sum(r['old_predict_seconds'] for r in rows),'new_predict_seconds':run['sum_predict_seconds']+retry['sum_predict_seconds'],'worker_wall_seconds':run['worker_wall_seconds']+retry['worker_wall_seconds'],'shape_pass_tiles':sum(r['shape_pass_tiles'] for r in rows),'ocr_text_matches_at_bound_positions':sum(r['ocr_text_matches_at_bound_positions'] for r in rows),'source_bound_reconstruction_cells':sum(r['source_bound_reconstruction_cells'] for r in rows),'source_accuracy_verified':False,'analysis_ready':False,'scope':'Only selected six table transcriptions; no effect-size/statistical definitions review and no all-library execution.'}
    save(OUT/'repair_summary.json',summary)
    index='<!doctype html><meta charset="utf-8"><title>6个区域重跑复核</title><style>body{max-width:1050px;margin:40px auto;font:17px/1.8 system-ui;color:#203040}a{color:#1465a4}</style><h1>6个区域重跑与来源核对</h1><p>本包保留原图、分块输入、全部模型原始输出及独立来源重建副本。A5784原判断已更正，作为防误改对照。source_accuracy_verified=false / analysis_ready=false表示没有认证整篇文献及正式Meta分析可用性。</p><p><a href="更正说明.md">上一轮判断更正</a> · <a href="复跑与逐项核对报告.md">本轮报告</a> · <a href="逐项核对.csv">逐项CSV</a></p><ul>'+''.join(cards)+'</ul>'
    (OUT/'打开查看_6区域复核.html').write_text(index,encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False))

if __name__=='__main__':main()
