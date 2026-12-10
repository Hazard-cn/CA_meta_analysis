PILOT_PASSED = False
assert globals().get('CONFIGURATION_READY', False) and globals().get('ENVIRONMENT_READY', False) and globals().get('BUNDLE_READY', False), '请先依次完成配置、程序准备、环境自检。'
assert gpu_identity() == GPU, 'GPU发生变化，请重新从第1步开始。'

def run_ocr(selected_codes):
    global RUN_DIR
    assert gpu_identity() == GPU, 'GPU配置发生变化，请重新运行全部单元格。'
    run_id = 'run_' + datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:8]
    local_session = LOCAL_BASE / run_id
    RUN_DIR = OUTPUT_ROOT / 'runs' / run_id
    config = {
        'benchmark_hardware': GPU, 'benchmark_name': BENCHMARK_NAME,
        'environment_report': ENVIRONMENT_REPORT, 'installation_and_checks_seconds': INSTALL_SECONDS,
        'root': str(INPUT_ROOT), 'output_root': str(OUTPUT_ROOT),
        'local_session_dir': str(local_session), 'run_id': run_id,
        'model_root': str(MODEL_ROOT), 'paper_codes': selected_codes, 'sample_records': SAMPLE['records'],
        'dpi': DPI, 'max_pixels': MAX_PIXELS, 'max_new_tokens': MAX_NEW_TOKENS,
        'superscript_guard': SUPERSCRIPT_GUARD,
        'reviewed_content_fixes': REVIEWED_CONTENT_FIXES, 'reviewed_structure_fixes': REVIEWED_STRUCTURE_FIXES,
        'batch_papers': BATCH_PAPERS, 'batch_max_pages': BATCH_MAX_PAGES,
        'batch_max_input_bytes': BATCH_MAX_INPUT_MB * 1024**2, 'minimum_free_bytes': MIN_FREE_GB * 1024**3,
        'resume': RESUME_COMPLETED, 'cleanup_local': CLEANUP_LOCAL_AFTER_UPLOAD,
        'async_archive': ASYNC_ARCHIVE, 'empty_cache_each_table': EMPTY_CACHE_EACH_TABLE,
    }
    config_file = WORK / (run_id + '_config.json')
    aio.atomic_json(config_file, config)
    env = os.environ.copy()
    env.update(PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK='True', PADDLE_PDX_MODEL_SOURCE='BOS', PYTHONIOENCODING='utf-8')
    print('本次运行：', run_id, '；选定', len(selected_codes), '篇；结果：', RUN_DIR)
    started, status = time.perf_counter(), 'failed'
    record = {'run_id': run_id, 'selected_codes': selected_codes, 'status': 'running', 'seconds': 0.0}
    SESSION['runs'].append(record)
    save_session()
    try:
        subprocess.run([str(PYTHON), '-u', str(WORK / 'staged_runner.py'), '--config', str(config_file)], env=env, check=True)
        state = json.loads((RUN_DIR / 'summary.json').read_text(encoding='utf-8'))
        if state['status'] != 'complete':
            raise RuntimeError('仍有识别失败或未完成项；已保存的成功归档保留，可修复后续跑。')
        status = 'complete'
    finally:
        record.update(status=status, seconds=time.perf_counter() - started)
        save_session()
        if RUN_DIR.is_dir():
            aio.atomic_json(RUN_DIR / 'notebook_timing.json', record)
        report = support.performance_report(OUTPUT_ROOT, SESSION, SAMPLE)
        aio.atomic_json(OUTPUT_ROOT / 'performance_report.json', report)
        support.write_readable_report(OUTPUT_ROOT, report, SAMPLE)
        print('本次处理总耗时：', round(record['seconds'], 2), '秒；状态：', status)
    return RUN_DIR

PILOT_CODE = 'A6411'
assert PILOT_CODE in PAPER_CODES
RUN_DIR = run_ocr([PILOT_CODE])
PILOT_SUMMARY = json.loads((RUN_DIR / 'summary.json').read_text(encoding='utf-8'))
assert len(PILOT_SUMMARY['papers']) == 1 and PILOT_SUMMARY['papers'][0]['paper'] == PILOT_CODE
assert PILOT_SUMMARY['papers'][0].get('table_count', 0) > 0, '首篇未检出表格，请检查。'
support.verify_summary(PILOT_SUMMARY, OUTPUT_ROOT, SAMPLE, require_all=False)
PILOT_PASSED = True
print('首篇技术检查通过。可继续第5步处理剩余19篇。')
