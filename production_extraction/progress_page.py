"""Local read-only progress page. No API calls, no screen access."""
import html,collections
from common import *
def render():
    state=read(OUT/'run_status.json') if (OUT/'run_status.json').exists() else {}
    progress=read(OUT/'progress.json') if (OUT/'progress.json').exists() else {'papers':{},'counts':{}}
    totals=Budget().totals();manifest=read(OUT/'wave_manifest.json')['papers'];summaries=[]
    for p in manifest:
        f=OUT/'papers'/p['paper_id']/'paper_summary.json'
        summaries.append(read(f) if f.exists() else {'paper_id':p['paper_id'],'production_id':p['production_id']})
    labels={'queued':'等待','text_running':'文本提取中','vision_queued':'等待图值','vision_running':'图值处理中','text_persisted':'文本已入库','complete':'完成','partial':'部分完成','error':'失败','reused_complete':'复用完成'}
    rows=''.join('<tr>'+''.join('<td>'+html.escape(str(x))+'</td>' for x in [s['production_id'],s['paper_id'],labels.get(progress['papers'].get(s['paper_id'],''),'待启动'),s.get('mean_pairs',''),s.get('weighted_pairs',''),s.get('deepseek_requests',''),round(s.get('deepseek_cny',0),4),round(s.get('openai_standard_usd',0),4)])+'</tr>' for s in summaries)
    completed=sum((OUT/'papers'/p['paper_id']/'production_done.json').exists() for p in manifest)
    body=f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta http-equiv="refresh" content="15"><title>第1波100篇生产进度</title><style>body{{font:16px/1.7 system-ui;margin:35px auto;max-width:1150px;background:#f5f7fa;color:#153044}}section{{padding:20px;background:white;border-radius:8px}}table{{border-collapse:collapse;width:100%;font-size:13px}}td,th{{padding:7px;border-bottom:1px solid #ddd;text-align:left}}progress{{width:100%;height:24px}}</style><h1>第1波100篇正式生产</h1><section><p>已完成处理并落盘：{completed}/100。当前阶段：{html.escape(state.get('phase','准备中'))}。</p><progress value="{completed}" max="100"></progress><p>DeepSeek 已结 ¥{totals['deepseek_cny']:.4f}，含未结预占 ¥{totals['deepseek_cny_maximum']:.4f} / ¥60。OpenAI 已结 ${totals['openai_usd']:.4f}，含未结预占 ${totals['openai_usd_maximum']:.4f} / $8。</p><p>均值档 {sum(s.get('mean_pairs',0) for s in summaries)} 对，加权档 {sum(s.get('weighted_pairs',0) for s in summaries)} 对。统计会随图值合并更新。剩余1774篇仍冻结。</p><p>更新时间 UTC {utc()}。页面每15秒自动刷新，只读取本地进度，不发起API请求。</p></section><table><thead><tr><th>总库号</th><th>论文号</th><th>状态</th><th>均值对</th><th>加权对</th><th>DS请求</th><th>DS ¥</th><th>OpenAI $</th></tr></thead><tbody>{rows}</tbody></table></html>'''
    target=OUT/'实时进度.html';tmp=target.with_suffix('.tmp');tmp.write_text(body,encoding='utf8');os.replace(tmp,target)
    return state.get('phase') in ('finished','stopped','cancelled')
if __name__=='__main__':
    while True:
        if render():break
        time.sleep(15)
