"""Read-only local status page. No HTTP server, credentials, or paid API calls."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import argparse
import html
import json
import os
import sqlite3
import time
import uuid

OUT = Path(__file__).resolve().parents[2] / 'reports/production_batch10_20261124'
PAGE = OUT / '实时进度.html'
try:
    from zoneinfo import ZoneInfo
    LOCAL = ZoneInfo('America/Chicago')
except Exception:
    LOCAL = timezone(timedelta(hours=-6))


def read(name, default=None):
    try:
        return json.loads((OUT / name).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {} if default is None else default


def escape(value):
    return html.escape(str(value))


def live_budget(fallback):
    """Read active reservations as well as completed responses, without writes."""
    try:
        with sqlite3.connect('file:'+(OUT/'trial_budget.sqlite').as_posix()+'?mode=ro',uri=True,timeout=1) as c:
            rows=c.execute('SELECT provider,state,reserved,cost FROM calls').fetchall()
        actual=lambda provider:sum(r[3] or 0 for r in rows if r[0]==provider)
        bound=lambda provider:sum(r[3] if r[1]=='settled' else r[2] for r in rows if r[0]==provider)
        return {**fallback,'deepseek_cny':actual('deepseek'),'openai_usd':actual('openai'),
                'openai_maximum_usd':bound('openai'),'maximum_cny':bound('deepseek')+8*bound('openai')}
    except sqlite3.Error:
        return fallback


def local(value):
    if not value:
        return '尚无回执'
    dt = datetime.fromtimestamp(value, timezone.utc) if isinstance(value, (int, float)) else datetime.fromisoformat(value)
    return dt.astimezone(LOCAL).strftime('%Y-%m-%d %H:%M:%S')


def render():
    now = datetime.now(timezone.utc)
    batch = read('batch_progress.json')
    worker = read('vision_secure_status.json')
    delivery = read('delivery_completion_status.json')
    text = read('text_summary.json')
    standard = read('standard_progress.json')
    active_standard = bool(standard) and read('run_policy.json').get('vision_transport') == 'Standard'
    terminal = delivery.get('state') in ('complete', 'blocked_by_worker', 'offline_finalization_failed', 'waiting_deadline_reached')
    counts = batch.get('counts') or {}
    complete, failed, total = (counts.get(k, 0) for k in ('completed', 'failed', 'total'))
    stage = '图值读取' if batch.get('phase', '').startswith('read') else '图点规划'
    names = {'validating': '校验中', 'in_progress': '处理中，可能仍含排队', 'finalizing': '整理回执中',
             'completed': '本批已完成', 'failed': '本批失败', 'expired': '本批已过期',
             'cancelling': '正在取消', 'cancelled': '本批已取消'}
    state = names.get(batch.get('status'), '等待状态')
    description = '先规划固定图点，再读取数值。这里的数量是 API 请求数，不是论文数。'
    if worker.get('phase') == 'cancelling_old_batch':
        stage, state = '切换接口', '正在取消旧 Batch 并核对费用'
        description = '取消终态确认后，复用已完成结果，继续用 Terra 标准接口处理。原费用上限不变。'
        batch = {**batch, 'utc':worker.get('utc')}
    if active_standard:
        complete, failed, total = (standard.get(k, 0) for k in ('completed','failed','total'))
        stage = 'Terra 标准接口 · ' + ('图点规划' if standard.get('phase') == 'plan' else '图值读取')
        state = '本阶段处理中' if standard.get('done',0) < total else '本阶段请求已结束'
        batch = {**standard, 'counts':{'completed':complete,'failed':failed,'total':total}, 'batch_id':'本轮已切换标准接口'}
        description = '数量为本阶段 API 请求数。图点先冻结后读值；保留此前文本结果，按标准接口全价计费。'
    if delivery.get('state') == 'complete':
        stage, state = '彩排交付', '交付包已生成并通过文件核验'
    elif delivery.get('state') == 'finalizing_offline':
        stage, state = '结果合并', '正在本机整理并核验交付包'
    elif worker.get('phase') in ('stopped', 'cancelled') or terminal:
        state = '流程已停止，请查看下方说明'
        description = escape(delivery.get('detail') or worker.get('detail') or worker.get('error_type') or delivery.get('state'))
    heartbeat = batch.get('utc')
    age = (now - datetime.fromisoformat(heartbeat)).total_seconds() if heartbeat else None
    freshness = ('最近一次请求进度更新：' if active_standard else '最近一次平台状态查询：') + local(heartbeat)
    if age is not None and age > 180 and not terminal:
        freshness += '。本阶段暂未收到新的请求结果。' if active_standard else '。超过 3 分钟未更新，显示的状态可能已过时。'
    papers = text.get('papers', [])
    text_complete = sum(p.get('status') == 'complete' for p in papers)
    text_partial = len(papers) - text_complete
    budget = read('delivery_manifest.json').get('cost', batch) if delivery.get('state') == 'complete' else batch
    budget = live_budget(budget)
    ds = budget.get('deepseek_cny', 0)
    oa = budget.get('openai_usd', 0)
    oa_max = budget.get('openai_maximum_usd', 0)
    history = []
    for receipt in sorted((OUT / 'batches').glob('*/batch_receipt.json')):
        b = read(receipt.relative_to(OUT))
        c = b.get('request_counts') or {}
        ended = next((b.get(k) for k in ('completed_at', 'cancelled_at', 'failed_at', 'expired_at') if b.get(k)), None)
        history.append('<p><b>' + escape(receipt.parent.name) + '</b> · ' + escape(names.get(b.get('status'), b.get('status'))) +
                       '<br>成功 ' + str(c.get('completed', 0)) + '，失败 ' + str(c.get('failed', 0)) + '，总数 ' + str(c.get('total', 0)) +
                       '<br>提交时间：' + local(b.get('created_at')) + ('；结束：' + local(ended) if ended else '') +
                       '<br><code>' + escape(b.get('id', '')) + '</code></p>')
    downloads = '<p>最终配对成绩与交付链接将在流程结束后显示。</p>'
    if delivery.get('state') == 'complete':
        summary = read('delivery/combined_summary.json')
        downloads = '<p>均值档 <b>' + str(summary.get('mean_pairs', 0)) + '</b> 对；加权档 <b>' + str(summary.get('weighted_pairs', 0)) + '</b> 对。</p>'
        manifest = read('delivery_manifest.json')
        downloads += '<p><a href="'+escape(Path(manifest['archive']).name)+'">下载交付包</a>　<a href="'+escape(manifest.get('report_relative','delivery/10篇真实Batch彩排报告.md'))+'">查看报告</a>　<a href="delivery/review/index.html">打开 5 篇原图表复核页</a></p>'
    progress = min(100, (complete + failed) / total * 100) if total else 0
    content = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>10篇彩排实时进度</title>
<style>body{{font:16px/1.7 system-ui,"Microsoft YaHei",sans-serif;color:#173148;background:#f3f6f9;margin:0}}main{{max-width:960px;margin:32px auto;padding:0 22px}}h1{{font-size:28px;margin-bottom:6px}}h2{{font-size:19px;margin:0 0 12px}}.muted{{color:#566b7d;font-size:14px}}.card{{background:white;border:1px solid #d9e2e9;border-radius:12px;padding:22px;margin:18px 0}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(235px,1fr));gap:16px}}.grid .card{{margin:0}}.number{{font-size:32px;font-weight:650}}.badge{{display:inline-block;background:#e7f2ee;color:#205c47;padding:4px 12px;border-radius:20px}}.track{{height:14px;border-radius:10px;background:#e8eef3;margin:16px 0;overflow:hidden}}.fill{{height:100%;background:#3974a7}}code{{overflow-wrap:anywhere;font-size:13px}}a{{color:#175ea4}}details p{{border-bottom:1px solid #e4eaf0;padding:10px 0}}.notice{{border-left:4px solid #c38934;padding-left:14px}}</style></head><body><main>
<h1>10 篇 Terra 彩排</h1><p class="muted">本页每 5 秒刷新。只读取本机状态文件，不产生 API 费用。时间：America/Chicago。</p>
<span class="badge">1,874 篇全量保持冻结</span>
<section class="card"><h2>{escape(stage)} · {escape(state)}</h2><div class="number">{complete} / {total if total else '待确认'}</div>
<div class="track"><div class="fill" style="width:{progress:.1f}%"></div></div><p>成功 {complete} 个，失败 {failed} 个。</p>
<p>{description}</p><p class="muted">{escape(freshness)}</p><p class="muted">Batch：<code>{escape(batch.get('batch_id', '尚未提交'))}</code></p></section>
<div class="grid"><section class="card"><h2>文本提取</h2><div class="number">{len(papers)} / 10 篇</div><p>{text_complete} 篇完整结束，{text_partial} 篇部分完成。</p><p class="muted">本轮固定样本，不因失败换样。</p></section>
<section class="card"><h2>DeepSeek 费用</h2><div class="number">¥{ds:.4f}</div><p>本轮上限 ¥8.00</p></section>
<section class="card"><h2>OpenAI 费用</h2><div class="number">${oa:.4f}</div><p>含未结清预占的上界：${oa_max:.4f}<br>本轮上限 $0.80</p></section></div>
<section class="card"><h2>结果与交付</h2>{downloads}<p class="muted">费用按 API 用量回执折算；预占金额不代表已经扣费。自动门禁通过不等于已人工核对原文。</p></section>
<section class="card"><details><summary>查看批次历史</summary>{''.join(history)}</details></section>
<p class="notice muted">页面生成时间：{local(now.isoformat())}。若此时间长时间不变，进度页更新器可能已停止；请以平台状态查询时间判断数据新旧。电脑需保持开机，现有安全输入窗口请保留。</p>
</main></body></html>'''
    tmp = PAGE.with_name(PAGE.name + '.' + uuid.uuid4().hex + '.tmp')
    tmp.write_text(content, encoding='utf8')
    os.replace(tmp, PAGE)
    return terminal


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    deadline = time.monotonic() + 72 * 3600
    while time.monotonic() < deadline:
        try:
            terminal = render()
        except PermissionError:
            terminal = False
        if args.once or terminal:
            return
        time.sleep(5)


if __name__ == '__main__':
    main()
