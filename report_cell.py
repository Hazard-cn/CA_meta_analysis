CU_AFTER = -1.0  # @param {type:"number"}
BALANCE_ADJUSTED_DURING_TEST = False  # @param {type:"boolean"}
AUTO_RELEASE_AFTER_SUCCESS = False  # @param {type:"boolean"}
assert globals().get('CONFIGURATION_READY', False), '请先完成配置和程序准备。'
SESSION.update(balance_after=CU_AFTER, balance_adjusted=BALANCE_ADJUSTED_DURING_TEST,
               balance_after_recorded_at=datetime.now(timezone.utc).isoformat())
save_session()
REPORT = support.performance_report(OUTPUT_ROOT, SESSION, SAMPLE)
aio.atomic_json(OUTPUT_ROOT / 'performance_report.json', REPORT)
support.write_readable_report(OUTPUT_ROOT, REPORT, SAMPLE)
pending = [{'paper': r['paper'], 'pages': r.get('native_text_issue_pages', []), 'status': 'pending_external_fulltext_ocr'}
           for r in REPORT['papers'] if r.get('native_text_issue_pages')]
aio.atomic_json(OUTPUT_ROOT / 'external_ocr_pending_sample20.json', {'papers': pending, 'note': '仅本轮已完成检测的样本；低文字量也可能是图形页，不自动排除。全库异常清单位于项目text_quality目录。'})
print('最终覆盖情况：', REPORT['final_status'], REPORT['final_coverage'])
print('本会话新处理成功篇数：', REPORT['unique_fresh_complete_papers'])
print('本会话安装/准备秒数：', round(REPORT['setup_recorded_seconds'], 2))
print('本会话检测/识别阶段秒数：', REPORT['phase_wall_seconds'])
print('本会话处理总秒数（含模型准备和归档）：', round(REPORT['runner_wall_seconds'], 2))
print('本会话归档构建/上传校验秒数（可与识别重叠）：', round(REPORT['archive_build_seconds'], 2), round(REPORT['publication_seconds'], 2))
print('计算单元记录：', json.dumps(REPORT['cost'], ensure_ascii=False, indent=2))
print('全库线性规划参考：', json.dumps(REPORT['planning_extrapolation'], ensure_ascii=False, indent=2))
print('Drive报告：', OUTPUT_ROOT / 'performance_report.json')
print('逐篇结果：', OUTPUT_ROOT / 'archives')
print('状态通过不表示原文数值已核验。')
if AUTO_RELEASE_AFTER_SUCCESS:
    assert 'RUN_DIR' in globals(), '尚无完成的运行汇总。'
    final = json.loads((RUN_DIR / 'summary.json').read_text(encoding='utf-8'))
    support.verify_summary(final, OUTPUT_ROOT, SAMPLE, require_all=True)
    SESSION['release_requested_after_verified20'] = True
    save_session()
    # Flush must succeed before destroying this VM; failure keeps the runtime for recovery.
    drive.flush_and_unmount()
    from google.colab import runtime
    runtime.unassign()
