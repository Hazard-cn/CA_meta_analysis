"""Local staging, bounded publication, and honest timing/CU accounting. No model imports."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import csv
import json
import math
import re
import time

import archive_io as aio


class PaperPublisher:
    """At most one upload outstanding; propagate errors before queuing another."""
    def __init__(self, callback, asynchronous=True):
        self.callback = callback
        self.pool = ThreadPoolExecutor(max_workers=1) if callback and asynchronous else None
        self.pending = None

    def __enter__(self):
        return self

    def submit(self, *args):
        self.check(wait=True)
        if self.pool:
            self.pending = self.pool.submit(self.callback, *args)
        elif self.callback:
            self.callback(*args)

    def check(self, wait=False):
        if self.pending and (wait or self.pending.done()):
            self.pending.result()
            self.pending = None

    def __exit__(self, kind, value, trace):
        try:
            self.check(wait=True)
        finally:
            if self.pool:
                self.pool.shutdown(wait=True)


def validate_sample(sample):
    rows = sample['records']
    codes = [r['extraction_id'] for r in rows]
    if len(rows) != 20 or len(set(codes)) != 20:
        raise ValueError('本笔记本要求固定的20篇样本，不能静默替换或重复编号。')
    for row in rows:
        if not re.fullmatch(r'A\d{4}', row['extraction_id']):
            raise ValueError('Invalid paper code')
        if not re.fullmatch(r'[a-f0-9]{64}', row['sha256']):
            raise ValueError('Invalid source SHA256')
    return rows


def stage_inputs(project, cache, sample, workers=2):
    """Read each remote PDF once; all subsequent OCR reads are from local disk."""
    started = time.perf_counter()
    rows = validate_sample(sample)
    project, cache = Path(project), Path(cache)
    if cache.resolve().is_relative_to(project.resolve()):
        raise ValueError('输入缓存必须位于Colab本地磁盘，不能在Drive目录内。')
    target = cache / 'input_pdfs'
    target.mkdir(parents=True, exist_ok=True)

    def copy_one(row):
        code, expected = row['extraction_id'], row['sha256']
        dest = target / (code + '.pdf')
        if dest.is_file() and aio.digest(dest) == expected:
            return {'paper': code, 'source': 'verified_local_cache', 'bytes': dest.stat().st_size}
        source = project / 'input_pdfs' / (code + '.pdf')
        aio.require_space(target, source.stat().st_size * 2, 2 * 1024**3)
        record = aio.copy_source(source, dest)
        if record['sha256'] != expected:
            raise ValueError('样本PDF与固定清单不一致，停止：' + code)
        return {'paper': code, 'source': 'drive_copy_verified', 'bytes': record['bytes']}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        copied = list(pool.map(copy_one, rows))
    aio.atomic_json(cache / 'sample_manifest.json', sample)
    return {'seconds': time.perf_counter() - started, 'papers': copied,
            'local_input_root': str(cache), 'copy_workers': workers}


def native_text_quality(text):
    invalid = sum((ord(c) < 32 and c not in '\n\r\t') or c == '\ufffd' for c in text)
    count = len(re.sub(r'\s', '', text))
    reasons = []
    if invalid > 10 and invalid / max(len(text), 1) > .03:
        reasons.append('invalid_text_encoding')
    if count < 80:
        reasons.append('sparse_native_text')
    return {'nonspace_characters': count, 'invalid_characters': invalid,
            'external_ocr_reasons': reasons, 'external_ocr_pending': bool(reasons)}


def measure_cost(seconds, rate=None, before=None, after=None,
                 other_sessions='不确定', balance_adjusted=False):
    def valid(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
    estimated = seconds / 3600 * rate if valid(rate) else None
    delta = before - after if valid(before) and valid(after) else None
    attributable = delta is not None and delta >= 0 and other_sessions == '否' and not balance_adjusted
    return {'estimated_compute_units_at_entered_rate': estimated,
            'entered_rate_cu_per_hour': rate if valid(rate) else None,
            'account_balance_before': before if valid(before) else None,
            'account_balance_after': after if valid(after) else None,
            'observed_account_balance_change': delta,
            'approximate_task_compute_units_from_balance': delta if attributable else None,
            'other_active_sessions_user_reported': other_sessions,
            'balance_adjusted_user_reported': bool(balance_adjusted),
            'note': '余额由用户抄录；有显示舍入和刷新延迟。差额包含测量区间内安装、等待和空转。费率乘耗时仅为估算；不读取账号隐私接口。'}


def verify_summary(summary, output_root, sample, require_all=True):
    expected = {r['extraction_id']: r['sha256'] for r in validate_sample(sample)}
    records = summary.get('papers', [])
    codes = [r['paper'] for r in records]
    if len(codes) != len(set(codes)) or (require_all and set(codes) != set(expected)):
        raise ValueError('最终汇总缺篇、多篇或重复。')
    if summary.get('status') != 'complete':
        raise ValueError('仍有失败或未完成项，不释放运行环境。')
    for row in records:
        if row['paper'] not in expected or row['source_sha256'] != expected[row['paper']]:
            raise ValueError('汇总与固定PDF清单不一致。')
        verified = aio.verified_completion(output_root, row['key'], row['source_sha256'], row['processing_fingerprint'])
        if not verified or verified['archive_sha256'] != row['archive_sha256']:
            raise ValueError('已完成归档回读失败：' + row['paper'])
    return True


def performance_report(output_root, session, sample):
    """Current session timing plus final coverage; never count reused work as new work."""
    root = Path(output_root)
    summaries, fresh, phases = [], [], {'scan': 0.0, 'recognize': 0.0}
    for record in session.get('runs', []):
        path = root / 'runs' / record['run_id'] / 'summary.json'
        if not path.exists():
            continue
        summary = json.loads(path.read_text(encoding='utf-8'))
        summaries.append(summary)
        fresh.extend(r for r in summary['papers'] if not r.get('reused'))
        for name, seconds in summary.get('benchmark', {}).get('phase_seconds', {}).items():
            phases[name] = phases.get(name, 0) + seconds
    final = summaries[-1] if summaries else {}
    completed = final.get('papers', [])
    unique = {r['paper']: r for r in fresh if r['status'] == 'complete'}
    tables = sum(r['table_count'] for r in fresh)
    successful_tables = sum(r.get('successful_tables', 0) for r in fresh)
    predict_seconds = sum(r.get('sum_predict_seconds', 0) for r in fresh)
    runner_seconds = sum(r['seconds'] for r in session.get('runs', []))
    stage_seconds = sum(r['seconds'] for r in session.get('stages', []))
    elapsed = session.get('elapsed_seconds', runner_seconds + stage_seconds)
    all_fresh = (len(unique) == 20 and len(fresh) == 20 and final.get('status') == 'complete')
    per_paper = runner_seconds / 20 if all_fresh else None
    return {'schema': 'ocr20_l4_performance_v140', 'session': session,
            'final_status': final.get('status', 'not_started'),
            'final_coverage': final.get('counts', {}),
            'fresh_attempt_papers': len(fresh), 'unique_fresh_complete_papers': len(unique),
            'fresh_attempt_table_regions': tables, 'successful_table_regions': successful_tables,
            'phase_wall_seconds': phases, 'predict_seconds': predict_seconds,
            'predict_seconds_per_detected_region': predict_seconds / tables if tables else None,
            'runner_wall_seconds': runner_seconds, 'setup_recorded_seconds': stage_seconds,
            'measured_session_wall_seconds': elapsed,
            'archive_build_seconds': sum(r.get('archive_build_verify_seconds', 0) for r in fresh),
            'publication_seconds': sum(r.get('publication_seconds', 0) for r in fresh),
            'input_copy_seconds': sum(r.get('copy_and_verify_seconds', 0) for r in fresh),
            'cost': measure_cost(elapsed, session.get('rate'), session.get('balance_before'),
                                 session.get('balance_after'), session.get('other_sessions', '不确定'),
                                 session.get('balance_adjusted', False)),
            'planning_extrapolation': {
                'eligible_complete20_all_new_in_current_session': all_fresh,
                'observed_runner_seconds_per_paper': per_paper,
                'population_papers': sample.get('population_count'),
                'population_runner_hours_linear': per_paper * sample['population_count'] / 3600 if all_fresh else None,
                'note': '仅20篇全部在当前会话新处理成功时给出线性规划参考。首篇和批次加载已包含；安装、未来会话次数及未知文字异常文献另计，不是全库时长或费用保证。'},
            'papers': completed,
            'note': '归档与下一篇识别可重叠，阶段及分项耗时不能相加当总耗时。已复用归档不计入当前识别速度。',
            'source_accuracy_verified': False, 'analysis_ready': False}


def write_readable_report(output_root, report, sample):
    root = Path(output_root)
    by_code = {r['extraction_id']: r for r in sample['records']}
    with (root / '逐篇运行记录.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['编号', '原始文献ID', '页数', '技术状态', '复用', '表格标题数量代理',
                         '实际表格区域', '成功识别区域', '图形区域', '识别秒数', '归档秒数',
                         '上传与校验秒数', '需全文OCR页', 'PDF_SHA256', '归档路径'])
        for r in report['papers']:
            sample_row = by_code[r['paper']]
            writer.writerow([r['paper'], sample_row['paper_id'], r['pages'], r['status'], r.get('reused', False),
                             sample_row['table_caption_count'], r['table_count'], r.get('successful_tables'),
                             r.get('figure_regions'), r.get('sum_predict_seconds'), r.get('archive_build_verify_seconds'),
                             r.get('publication_seconds'), ','.join(map(str, r.get('native_text_issue_pages', []))),
                             r['source_sha256'], r['archive']])
    cost = report['cost']
    def show(value):
        return '未测得' if value is None else str(round(value, 4))
    text = f"""# L4 20篇测试运行记录

技术状态：{report['final_status']}。本会话新处理成功 {report['unique_fresh_complete_papers']} 篇。

本会话安装与输入准备：{show(report['setup_recorded_seconds'])} 秒；处理总耗时（含模型准备、识别与归档）：{show(report['runner_wall_seconds'])} 秒。资源峰值、实际模型精度和每秒采样详见各 runs 目录中的 benchmark_summary.json 与批次诊断ZIP。

检测阶段：{show(report['phase_wall_seconds'].get('scan'))} 秒；识别阶段：{show(report['phase_wall_seconds'].get('recognize'))} 秒。归档与识别可重叠，分项不能再相加为总耗时。逐篇CSV中的复用结果保留历史识别耗时，不代表本会话重复执行。

用户填报费率：{show(cost['entered_rate_cu_per_hour'])} 单元/小时。按本次测量区间估算：{show(cost['estimated_compute_units_at_entered_rate'])} 单元。

账号余额变化：{show(cost['observed_account_balance_change'])} 单元。满足无其他会话且无充值条件时归因本任务的近似值：{show(cost['approximate_task_compute_units_from_balance'])} 单元。余额存在显示舍入和刷新延迟，差额包含安装与人工等待。

PDF中的图表标题数量为抽样代理，实际检测区域并不必然相等。原始表格输出、独立校正副本和审计记录保留；这些技术检查不能代替原文准确性复核。source_accuracy_verified=false；analysis_ready=false。
"""
    (root / '运行统计.md').write_text(text, encoding='utf-8')
