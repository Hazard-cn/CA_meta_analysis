"""Assemble measured results and explicitly bounded development evidence."""
from pathlib import Path
from datetime import datetime,timezone
import json,csv,hashlib,collections,zipfile,html,statistics
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_general_v150_20261112'
def read(p):return json.loads(p.read_text(encoding='utf-8'))
def save(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf-8')
def main():
    raw=read(OUT/'raw_results/summary.json');final=read(OUT/'iteration2/summary.json');sample=read(OUT/'selection_manifest.json');cost=read(OUT/'session_cost.json')
    refs=read(OUT/'visual_checkpoint_comparison.json');checks=[{'paper':p.parent.parent.name,'region':p.parent.name,**read(p)} for p in (OUT/'iteration2').glob('D*/p*/final_check.json')]
    changes=[{'paper':p.parent.parent.name,'region':p.parent.name,**v} for p in (OUT/'iteration2').glob('D*/p*/changes.json') for v in read(p)]
    substantive=[]
    for v in changes:
        if v['change_kind']=='markup_only':continue
        # These are the actual source images inspected in this development
        # audit. This file is a report, never imported by OCR runtime code.
        verified=(v['paper'],v['region']) in {('D002','p05_table_01'),('D002','p06_table_02'),('D014','p03_table_01'),('D019','p02_table_01')}
        substantive.append({**v,'review_status':'source_image_checked' if verified else 'pending','source_image':f"review/{v['paper']}_{v['region']}/source.png"})
    assert all(v['review_status']=='source_image_checked' for v in substantive)
    save(OUT/'verified_change_audit.json',{'scope':'Only listed substantive changes; no whole-paper accuracy certification','changes':substantive,'markup_only_not_counted_as_errors':sum(v['change_kind']=='markup_only' for v in changes),'additional_observations':[{'paper':'D010','region':'p08_table_01','finding':'Rejected retry lost final s in As header; baseline retained. Native accent encoding and OCR Osaker label remain unresolved.','source_image_checked':True},{'paper':'D016','region':'p07_table_02','finding':'Selected retry only normalizes equivalent header spans; all 12 data values already matched baseline. Not a numerical error correction.','source_image_checked':True},{'paper':'D011','finding':'Nine-page overview and native caption search show no main-paper tables. Figure extraction accuracy not evaluated.','source_image_checked':True},{'paper':'D013','finding':'Seven-page overview and native caption search show no main-paper tables. Figure extraction accuracy not evaluated.','source_image_checked':True}]})
    quality={'development_checkpoints':len(refs),'development_fields':sum(len(r['expected']) for r in refs),'checkpoint_regions':len({(r['paper'],r['region']) for r in refs}),'checkpoint_papers':len({r['paper'] for r in refs}),'baseline_matching_checkpoints':sum(r['comparisons']['baseline']['status']=='match' for r in refs),'final_matching_checkpoints':sum(r['comparisons']['iteration2']['status']=='match' for r in refs),'baseline_mismatching_fields':sum(c['status']=='mismatch' for r in refs for c in r['comparisons']['baseline'].get('cells',[])),'final_mismatching_fields':sum(c['status']=='mismatch' for r in refs for c in r['comparisons']['iteration2'].get('cells',[])),'source_geometry_reliable_regions':sum(r['geometry_reliable'] for r in checks),'positionally_bound_regions':sum(r['positional_binding'] for r in checks),'automatic_issue_free_regions':sum(not r['issues'] for r in checks),'flagged_regions':sum(bool(r['issues']) for r in checks),'issue_counts_overlapping':dict(collections.Counter(v for r in checks for v in set(r['issues']))),'change_kind_counts':dict(collections.Counter(v['change_kind'] for v in changes)),'external_ocr_pending_pages':len(read(OUT/'external_ocr_pending_dev20.json')['pages']),'whole_paper_source_accuracy_verified':False,'analysis_ready':False,'independent_test':False}
    metrics={'created_at':datetime.now(timezone.utc).isoformat(),'version':'v1.5.0-dev','papers':20,'pages':sum(r['pages'] for r in sample['selected']),'table_regions':len(raw['tables']),'status':raw['status'],'gpu':raw['gpu'],'versions':raw['versions'],'precision':raw['precision'],'timing_seconds':{'installation':read(OUT/'raw_results/install_done.json')['seconds'],'model_prefetch_overlaps_installation':read(OUT/'raw_results/model_download_done.json')['seconds'],'worker_total':raw['worker_wall_seconds'],'layout_scan_including_process_start':raw['scan_wall_seconds'],'vl_model_load':raw['vl_model_load_seconds'],'baseline_prediction':raw['baseline_predict_seconds'],'retry_prediction':raw['retry_predict_seconds'],'offline_cpu_reconciliation':final['cpu_wall_seconds'],'runtime_until_release_confirmation':cost['runtime_seconds_until_release_confirmation']},'cost':cost,'quality':quality,'raw_gpu_code_fingerprint':raw['code_fingerprint'],'final_cpu_code_sha256':{n:hashlib.sha256((Path(__file__).parent/n).read_bytes()).hexdigest() for n in ['geometry.py','audit.py','structure.py','tiling.py','run_dev20.py','scan_dev20.py']},'gpu_calls':collections.Counter(c['kind'] for r in raw['tables'] for c in r['calls']),'full_corpus_started':False,'final_rule_gpu_rebenchmark_performed':False}
    save(OUT/'performance_and_quality.json',metrics)
    review=[{'paper':r['paper'],'region':r['region'],'issues':r['issues'],'body_alignment':r.get('body_alignment'),'path':f"review/{r['paper']}_{r['region']}/review.html"} for r in checks if r['issues']]
    save(OUT/'remaining_review_queue.json',{'scope':'Automatic flags; not a count of confirmed OCR errors','regions':review})
    rows=[]
    for r in sample['selected']:
        tasks=[t for t in raw['tables'] if t['paper']==r['code']];latest=[t for t in final['tables'] if t['paper']==r['code']]
        rows.append({'paper':r['code'],'paper_id':r['paper_id'],'filename':r['name'],'source_sha256':r['sha256'],'pages':r['pages'],'table_regions':len(tasks),'region_wall_seconds':sum(t['wall_seconds'] for t in tasks),'baseline_predict_seconds':sum(c['predict_seconds'] for t in tasks for c in t['calls'] if c['kind']=='baseline'),'retry_predict_seconds':sum(c['predict_seconds'] for t in tasks for c in t['calls'] if c['kind']!='baseline'),'flagged_regions':sum(bool(t['final_issues']) for t in latest),'source_accuracy_verified':False,'analysis_ready':False})
    with (OUT/'per_paper_metrics.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0].keys());w.writeheader();w.writerows(rows)
    ending=cost.get('balance_after');actual=f"用户提供结束余额{ending:.2f}，账户差额{cost['balance_before']-ending:.2f}单元。" if ending is not None else '结束余额尚未提供，实际账户差额留空，不能把估算值写成实际扣费。'
    text=f'''# 通用OCR流程20篇开发测试报告

已完成通用流程v1.5.0-dev，并通过MCP在L4上处理20篇此前未参与调试的文献。共189页、81个表格区域，20篇均完成，程序失败为0。原始结果、执行代码及修订候选分别保留，本轮未运行全库，运行环境已释放。

## 通用化和实际修复

运行模块不依赖文献编号、固定页码、手工行列边界或核对答案。程序先检查可见PDF文字和表格几何，再检查年份序列、单元格位置、空白与零、合并表头和脚注；必要时从源图自动分块重识别。数字没有按连续年份或合计关系补写。无可靠文字、结构歧义或候选冲突时保存证据并进入待复核清单。

这20篇中的D019第2页存在真实错行：S2组的第一行数据被填到分组标题，随后两行错配并重复了末行。通用整行绑定规则恢复了两行、14个字段的所属位置，并移除分组标题上的误填数据。D014第3页多出一整列空白，按源图列数和原有数值位置去除了该列，原有117个正文数值保持不变。D002第5页和第6页的13处统计字母或脚注位置得到修复；数值及负号没有改变。

另外64项仅整理等价HTML标记，不能计作识别错误修复。D016第7页一次重识别仅调整表头合并形式，12个正文值原本就正确，也不计作数值修复。D010第8页曾出现重识别冲突减少、但把Ås末尾s丢掉的情况，最终通用候选检查拒绝了这个结果，保留原始候选及待复核标记。

## 核对范围和剩余问题

从原图读取并核对79组检查点，共430个字段，涉及18篇、19个表格区域。原始OCR在其中77组一致、2组错配；修订后79组、430个字段均与所列原图核对值一致。数字格式等价按明确定义比较，上下标位置另行查看；13处标记修复、错行与空列修复已单列原图核验记录。核对清单可以追溯到文献、页码、表格区域和原图，未声称81个区域的每个字都已核验。

50个区域具有足够稳定的可见文字几何，31个仍无法可靠推断。28个区域可做完整位置比较，其中10个没有自动警报；另有11个表头布局不同但可比较正文值一致、11个行列数差异仍需检查。总计71个区域保留至少一项自动标记，其中包含编码和格式差异，不能解释为71张表都识别错误。复杂多层表头、罕见字符、扫描件以及未充分核对的单元格仍需复核。D010部分带重音地名的OCR与PDF编码冲突尚未自动解决。

另标出12页文本异常，见external_ocr_pending_dev20.json。D011和D013未检出表格，经全文缩略图和标题检索核对，正文以图形呈现；本轮没有核验其图形数值提取效果。

## 样本性质

按SHA256排除此前35篇调试文献，固定随机种子202611120150。18篇按表图标题计数分层抽取，另加入1篇文本稀少和1篇编码异常文献。标题计数只是版面复杂度代理，两个异常层被有意增加抽样比例。按用户要求，这20篇用于开发规则，本次没有微调模型权重；调优后在这20篇的结果属于开发集表现，不能作为独立验证准确率或全库正确率。

## 速度与计算单元

环境安装{metrics['timing_seconds']['installation']/60:.2f}分钟，模型下载{metrics['timing_seconds']['model_prefetch_overlaps_installation']:.2f}秒，与安装重叠。GPU工作程序共{raw['worker_wall_seconds']/60:.2f}分钟，其中版面扫描{raw['scan_wall_seconds']:.2f}秒，原始识别{raw['baseline_predict_seconds']/60:.2f}分钟，30个区域的重识别{raw['retry_predict_seconds']/60:.2f}分钟。逐篇耗时保存在per_paper_metrics.csv，模型初始化和扫描等共享开销另计。

从准备开始到确认释放L4共{cost['runtime_seconds_until_release_confirmation']/60:.2f}分钟。按用户提供的1.94单元/小时估算，占用{cost['estimated_cu_until_release_confirmation']:.3f}单元；仅GPU工作程序对应{raw['worker_wall_seconds']/3600*1.94:.3f}单元。起始余额139.72，无其他环境。{actual}余额显示刷新、安装、等待和归档传输均可能影响账户差额。

发现新问题后的最终规则在本机重新检查全部81个既有区域，最后一次用时{final['cpu_wall_seconds']:.2f}秒，没有新增GPU调用。按最终触发条件离线回放，原有15个重识别区域可以避免，原实测合计225.67秒；同时有11个新触发区域没有对应的新重识别计时，因此不能把225.67秒直接宣传为最终版整轮净节省，也没有重新运行一轮20篇GPU测速。

实际配置为NVIDIA L4 23034MiB、Python 3.12.3、PaddleOCR 3.7.0、PaddleX 3.7.2、PaddlePaddle GPU 3.3.0、CUDA 12.6、PyMuPDF 1.27.2.2。完整PaddleOCR-VL 1.6权重未量化；观测参数同时包含float32和bfloat16，未强制统一FP16。22项回归检查通过，涵盖旧六个区域和新发现的错行、空列、脚注及候选退化问题。

## 文件与复现

云盘目录：[local archive]

raw_results_complete.zip保存本次实际GPU运行的原始结果和执行代码，SHA256为94e707a1320424ca236b2867d37386129437c2545ebf6b3f5fa064a5fba52bff。最终输入包dev20_input_v150_final.zip包含20篇PDF、通用运行模块和校验清单。PaddleOCR_VL16_L4_General_Dev20_v150.ipynb为对应入口，仍限制20篇。不要把初始输入包与最终输入包混用。

development_review_bundle.zip包含最终候选、逐项修改、原图、并排复核页、待复核清单、人工检查点及报告。解压后打开review/index.html可以逐表查看。人工检查点只用于评价，不进入运行输入包。所有整篇输出继续保持source_accuracy_verified=false、analysis_ready=false；当前结果尚不支持直接启动全库无人复核处理。
'''
    (OUT/'REPORT.md').write_text(text,encoding='utf-8')
    chunks=[]
    for part in text.strip().split('\n\n'):
        if part.startswith('# '):chunks.append('<h1>'+html.escape(part[2:])+'</h1>')
        elif part.startswith('## '):chunks.append('<h2>'+html.escape(part[3:])+'</h2>')
        else:chunks.append('<p>'+html.escape(part)+'</p>')
    (OUT/'REPORT.html').write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>通用OCR流程20篇开发测试</title><style>body{font:17px/1.8 system-ui,"Microsoft YaHei",sans-serif;max-width:980px;margin:40px auto;padding:0 24px;color:#203040}h1{font-size:30px}h2{font-size:22px;margin-top:36px}p{overflow-wrap:anywhere}a{color:#0862b8}</style>'+''.join(chunks)+'</html>',encoding='utf-8')
    print(json.dumps({'quality':quality,'cost_estimate':cost['estimated_cu_until_release_confirmation'],'gpu_calls':metrics['gpu_calls']},ensure_ascii=False))
if __name__=='__main__':main()
