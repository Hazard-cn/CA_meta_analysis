"""Build a separate, unexecuted L4 notebook from the verified v130 evidence pipeline."""
import ast
import hashlib
import json
from pathlib import Path
import shutil
import textwrap
import zipfile

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / 'reports/ocr20_colab_20261112'
OUT = ROOT / 'reports/ocr20_L4_20261111'
RUNNER = OUT / 'runner_v140'
HERE = Path(__file__).parent
NAME = 'PaddleOCR_VL16_L4_Representative20_v140.ipynb'


def replace_once(text, old, new):
    assert text.count(old) == 1, old[:100]
    return text.replace(old, new, 1)


def prepare_runner():
    RUNNER.mkdir(parents=True, exist_ok=True)
    for source in (SOURCE / 'runner_v130').iterdir():
        if source.is_file():
            shutil.copyfile(source, RUNNER / source.name)
    shutil.copyfile(HERE / 'l4_support.py', RUNNER / 'l4_support.py')
    path = RUNNER / 'run_vl_tables.py'
    code = path.read_text(encoding='utf-8').replace('colab-vl-tables-1.3.0-pilot20', 'colab-vl-tables-1.4.0-l4')
    code = replace_once(code, "    for source in config['papers']:\n        pdir = run/source['code']; manifest =", "    from l4_support import PaperPublisher\n    with PaperPublisher(on_paper_complete, config.get('async_archive', True)) as publisher:\n        _recognize_papers(config, run, model, status, publisher)\n\n\ndef _recognize_papers(config, run, model, status, publisher):\n    import paddle\n    from table_superscript_guard import SourceTypography, guard_table_html, preview_html\n    from content_guard import apply_reviewed_fixes\n    from structure_guard import apply_reviewed_structure\n    for source in config['papers']:\n        publisher.check()\n        pdir = run/source['code']; manifest =")
    code = replace_once(code, "                    paddle.device.cuda.empty_cache()\n                    prediction_start", "                    publisher.check()\n                    if config.get('empty_cache_each_table', False):\n                        paddle.device.cuda.empty_cache()\n                    prediction_start")
    code = replace_once(code, "                    entry['predict_seconds'] =", "                    paddle.device.cuda.synchronize()\n                    entry['predict_seconds'] =")
    code = replace_once(code, "        if on_paper_complete is not None:\n            on_paper_complete(source, manifest, paper_entries, status['model_load_seconds'])", "        publisher.submit(source, manifest, paper_entries, status['model_load_seconds'])")
    # A publication error is fatal, not a recoverable table OCR failure.
    code = replace_once(code, "                start = time.perf_counter(); destination", "                publisher.check()\n                start = time.perf_counter(); destination")
    code = code.replace("                    publisher.check()\n                    if config.get('empty_cache_each_table'", "                    if config.get('empty_cache_each_table'")
    # Native text diagnosis is independent of table eligibility, and preserves extraction errors.
    code = replace_once(code, "            start = time.perf_counter(); png = pd/'page.png'", "            from l4_support import native_text_quality\n            try:\n                quality = native_text_quality(page.get_text())\n            except Exception as exc:\n                quality = {'external_ocr_pending': True, 'external_ocr_reasons': ['native_text_read_error'], 'error': type(exc).__name__ + ': ' + str(exc)}\n            manifest.setdefault('native_text_quality', []).append({'pdf_page': page_num, **quality})\n            start = time.perf_counter(); png = pd/'page.png'")
    path.write_text(code, encoding='utf-8')
    path = RUNNER / 'staged_runner.py'
    code = path.read_text(encoding='utf-8').replace('local-archive-1.3.0-pilot20', 'local-archive-1.4.0-l4')
    code = replace_once(code, "'benchmark_support.py', 't4_reference.json']", "'benchmark_support.py', 't4_reference.json', 'l4_support.py']")
    code = replace_once(code, "'page_filter']}", "'page_filter','empty_cache_each_table','async_archive']}")
    code = replace_once(code, "        provenance=pdir/'provenance';provenance.mkdir(exist_ok=True)", "        metadata.update(figure_regions=len(manifest.get('figures', [])), native_text_issue_pages=[r['pdf_page'] for r in manifest.get('native_text_quality', []) if r.get('external_ocr_pending')])\n        provenance=pdir/'provenance';provenance.mkdir(exist_ok=True)")
    code = replace_once(code, "        aio.atomic_json(provenance/'model_runtime.json',", "        aio.atomic_json(provenance/'native_text_quality.json', {'pages': manifest.get('native_text_quality', []), 'fulltext_ocr_executed': False})\n        aio.atomic_json(provenance/'sample_identity.json', next((r for r in config.get('sample_records', []) if r['extraction_id'] == code), {}))\n        aio.atomic_json(provenance/'model_runtime.json',")
    path.write_text(code, encoding='utf-8')


def build():
    prepare_runner()
    original = json.loads((SOURCE / 'PaddleOCR_VL16_A100_Representative20_v130.ipynb').read_text(encoding='utf-8'))
    sample = json.loads((SOURCE / 'publish_final/sample_manifest.json').read_text(encoding='utf-8'))
    bundle = {p.name: p.read_text(encoding='utf-8') for p in sorted(RUNNER.iterdir()) if p.is_file()}
    bundle_hashes = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in bundle.items()}
    cells = []

    def add(kind, source):
        source = textwrap.dedent(source).strip() + '\n'
        cell = {'cell_type': kind, 'id': hashlib.sha256(source.encode()).hexdigest()[:12],
                'metadata': {}, 'source': source.splitlines(keepends=True)}
        if kind == 'code':
            ast.parse(source)
            cell.update(execution_count=None, outputs=[])
        cells.append(cell)

    add('markdown', '''
    # 代表性20篇文献：PaddleOCR-VL 1.6 / L4 / v1.4.0

    **由你在 Colab 运行，本文件未执行 OCR。** 选择 L4 后从上到下运行。第一格填写资源面板的当前计算单元余额和消耗速率；最后一格补填结束余额。留空（-1）时记录缺失，不编造实际用量。

    软件保持 PaddleOCR 3.7.0、PaddleX 3.7.2、PaddlePaddle GPU 3.3.0/cu126、Python 3.12，完整 VL 1.6 权重、未量化。保留200 dpi、单表推理批量1、原有像素和输出长度上限，记录实际模型 dtype。没有强制改成 FP16，也不使用传统 PP-OCR 的 rec_batch_num。

    先试跑 A6411，技术检查通过后继续其余19篇。PDF先复制到本地；每批最多20篇/300页/512 MiB，批内复用模型；上一篇归档可与下一篇识别重叠，最多一个待上传任务；每篇回读校验后才登记完成。断线后同一轮次可续跑。默认不自动释放，最后一格可由你开启。

    本轮做**表格OCR与图形区域清点/裁图**，不自动从图中生成数值观测。样本按全库图表标题数量代理分布选择，含20篇205页；56篇主体文字异常、图表数量未知的文献未被本样本覆盖。正文异常另标记，留待外部全文OCR。结果仍需原文复核。
    ''')
    add('markdown', '## 1. 填写本次运行信息并确认实际 L4\n把资源面板当前显示的余额与每小时消耗填在下面，不使用旧截图。其他会话同时运行或期间充值时，余额差不能直接归因本次测试。')
    gpu_functions = ''.join(original['cells'][2]['source']).split('USER_CONFIRMED_CONFIGURATION')[0]
    add('code', '''
CONFIGURATION_READY = ENVIRONMENT_READY = BUNDLE_READY = PILOT_PASSED = False
GPU_READY = False
CU_BEFORE = -1.0  # @param {type:"number"}
CU_PER_HOUR = -1.0  # @param {type:"number"}
OTHER_SESSIONS_ACTIVE = "不确定"  # @param ["否", "是", "不确定"]
BENCHMARK_NAME = "round_01"  # @param {type:"string"}
''' + gpu_functions + '''
assert re.fullmatch(r'[A-Za-z0-9_-]+', BENCHMARK_NAME), '轮次名称只能使用英文字母、数字、下划线或短横线。'
GPU = gpu_identity()
assert re.search(r'\\bL4\\b', GPU['name']), '实际GPU不是L4。请在Colab运行时设置选择L4并重新连接；本格没有安装或启动OCR。'
assert GPU['paddle_cuda_profile'] == 'cu126'
SESSION_STARTED_MONOTONIC = time.perf_counter()
SESSION_ID = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S') + '_' + uuid4().hex[:8]
SESSION_STARTED_AT = datetime.now(timezone.utc).isoformat()
ROOT = Path('/content/drive/MyDrive/Meta/OCR_Representative20_20261112_final')
WORK = Path('/content/paddleocr_vl16_l4_v140')
WORK.mkdir(parents=True, exist_ok=True)
OUTPUT_ROOT = ROOT / 'output_tables_vl16_l4_v140' / GPU['output_key'] / BENCHMARK_NAME
LOCAL_BASE = Path('/content/paddleocr_vl16_local_runs')
MODEL_ROOT = Path('/content/paddleocr_vl16_tables/models')
DPI, MAX_PIXELS, MAX_NEW_TOKENS = 200, 1284505, 4096
BATCH_PAPERS, BATCH_MAX_PAGES, BATCH_MAX_INPUT_MB, MIN_FREE_GB = 20, 300, 512, 2
SUPERSCRIPT_GUARD = True
REVIEWED_CONTENT_FIXES = REVIEWED_STRUCTURE_FIXES = False
RESUME_COMPLETED = CLEANUP_LOCAL_AFTER_UPLOAD = True
ASYNC_ARCHIVE = True
EMPTY_CACHE_EACH_TABLE = False
INSTALL_SECONDS = ENVIRONMENT_REPORT = None
GPU_READY = True
print('已确认实际GPU：', GPU)
print('本次余额：', CU_BEFORE if CU_BEFORE >= 0 else '未填写', '；费率：', CU_PER_HOUR if CU_PER_HOUR >= 0 else '未填写')
''')
    add('markdown', '## 2. 准备程序、挂载 Drive、复制固定20篇到本地\n程序和样本清单已嵌入，通常只需上传这一个笔记本。首次挂载请完成 Google 授权。当前Drive里的原PDF不作修改。每份本地副本必须通过清单中的 SHA256 校验。')
    bootstrap = "BUNDLED_FILES = " + repr(bundle) + "\nBUNDLED_SHA256 = " + repr(bundle_hashes) + "\nSAMPLE = " + repr(sample) + '\n'
    add('code', '''
assert globals().get('GPU_READY', False), '请先完成第1步的L4与运行信息设置。'
CONFIGURATION_READY = BUNDLE_READY = False
import hashlib, shutil, importlib
''' + bootstrap + '''
for name, value in BUNDLED_FILES.items():
    assert hashlib.sha256(value.encode()).hexdigest() == BUNDLED_SHA256[name]
    (WORK / name).write_text(value, encoding='utf-8')
if str(WORK) not in sys.path:
    sys.path.insert(0, str(WORK))
import archive_io as aio
import l4_support as support
importlib.reload(aio)
importlib.reload(support)
from contextlib import contextmanager
drive.mount('/content/drive')
assert (ROOT / 'input_pdfs').is_dir(), '未找到样本目录，请核对挂载账号或修改第1格ROOT。'
OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
MEASUREMENT_FILE = OUTPUT_ROOT / 'measurements' / (SESSION_ID + '.json')
SESSION = {'session_id': SESSION_ID, 'started_at': SESSION_STARTED_AT, 'gpu': GPU,
           'balance_before': CU_BEFORE, 'rate': CU_PER_HOUR,
           'other_sessions': OTHER_SESSIONS_ACTIVE, 'balance_after': None,
           'stages': [], 'runs': [], 'source_accuracy_verified': False, 'analysis_ready': False}
def save_session():
    SESSION['elapsed_seconds'] = time.perf_counter() - SESSION_STARTED_MONOTONIC
    SESSION['updated_at'] = datetime.now(timezone.utc).isoformat()
    aio.atomic_json(MEASUREMENT_FILE, SESSION)
@contextmanager
def timed_stage(name):
    started = time.perf_counter()
    status = 'failed'
    try:
        yield
        status = 'complete'
    finally:
        SESSION['stages'].append({'name': name, 'seconds': time.perf_counter() - started, 'status': status})
        save_session()
        print(name, status, round(SESSION['stages'][-1]['seconds'], 2), '秒')
manifest_sha = hashlib.sha256(json.dumps(SAMPLE, sort_keys=True).encode()).hexdigest()
INPUT_ROOT = Path('/content/ocr20_input_cache') / manifest_sha[:16]
PAPER_CODES = [r['extraction_id'] for r in support.validate_sample(SAMPLE)]
with timed_stage('input_staging'):
    STAGING = support.stage_inputs(ROOT, INPUT_ROOT, SAMPLE, workers=2)
    aio.atomic_json(OUTPUT_ROOT / 'measurements' / (SESSION_ID + '_input_staging.json'), STAGING)
CONFIGURATION_READY = BUNDLE_READY = True
print('本地输入就绪：20篇；本轮输出：', OUTPUT_ROOT)
''')
    add('markdown', '## 3. 安装固定版本并自检\n首次运行需联网下载环境和模型。同一虚拟机再次运行会复用通过版本检查的安装。每30秒显示安装仍在进行，完整日志保存到Drive；失败后不会继续首篇。')
    old_install = ''.join(original['cells'][4]['source'])
    preflight = next(node.value.value for node in ast.parse(old_install).body if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'GPU_PREFLIGHT' for t in node.targets))
    install_template = (HERE / 'install_cell.py').read_text(encoding='utf-8')
    add('code', install_template.replace('__GPU_PREFLIGHT__', repr(preflight)))
    add('markdown', '## 4. 首篇试跑\n完成首篇后检查识别状态与云盘归档。检查通过只说明技术流程可用，不说明表格数字已审核。首篇失败时后续19篇停止。')
    run_cell = (HERE / 'run_cell.py').read_text(encoding='utf-8')
    add('code', run_cell)
    add('markdown', '## 5. 首篇通过后继续其余19篇\n保持同一轮次与参数，首篇会直接复用。每篇的HTML、CSV、Excel、PDF页码、原图、原始结果及修正审计都进入独立ZIP。只有归档回读校验通过才清理该篇临时文件。')
    add('code', '''
assert globals().get('PILOT_PASSED', False), '请先完成首篇试跑。'
assert gpu_identity() == GPU, '运行环境已变化，请重新从第1步开始。'
RUN_DIR = run_ocr(PAPER_CODES)
FINAL_SUMMARY = json.loads((RUN_DIR / 'summary.json').read_text(encoding='utf-8'))
assert FINAL_SUMMARY['status'] == 'complete', '仍有未完成项；修复后重新运行，已校验归档自动跳过。'
assert FINAL_SUMMARY['counts']['verified_complete'] == 20
save_session()
REPORT = support.performance_report(OUTPUT_ROOT, SESSION, SAMPLE)
aio.atomic_json(OUTPUT_ROOT / 'performance_report.json', REPORT)
print('20篇技术处理完成。速度与资源日志已保存；请补填下一格的结束余额。')
print('报告：', OUTPUT_ROOT / 'performance_report.json')
''')
    add('markdown', '''
    ## 6. 补填结束余额、保存汇总，可选释放运行环境

    从资源面板抄录最新余额，再运行本格。-1表示未填写，仍保存速度与按费率估算的用量。若有其他会话或期间充值，勾选/填写相应项，报告不会把余额差归为本任务用量。记录的测量区间含安装和两格之间等待。

    `AUTO_RELEASE_AFTER_SUCCESS=True` 只在20篇全部完成、所有归档再次回读通过、Drive刷新并卸载成功后释放当前虚拟机。会清空当前虚拟机的变量、环境和临时文件，Drive归档保留。若要查看或调试现场，保持False。单纯运行全部时还未抄录结束余额，通常应保持False，随后补填本格并手动选择释放。
    ''')
    add('code', (HERE / 'report_cell.py').read_text(encoding='utf-8'))
    notebook = {**original, 'cells': cells}
    notebook['metadata'] = {'colab': {'name': NAME, 'provenance': [], 'gpuType': 'L4'},
                            'accelerator': 'GPU', 'kernelspec': {'name': 'python3', 'display_name': 'Python 3'}}
    (OUT / NAME).write_text(json.dumps(notebook, ensure_ascii=False, indent=1), encoding='utf-8')
    for source in RUNNER.glob('*.py'):
        ast.parse(source.read_text(encoding='utf-8'))
    shutil.copyfile(SOURCE / 'publish_final/sample_manifest.json', OUT / 'sample_manifest.json')
    shutil.copyfile(SOURCE / 'publish_final/20篇样本清单.csv', OUT / '20篇样本清单.csv')
    shutil.copyfile(SOURCE / 'publish_final/sampling_summary.json', OUT / 'sampling_summary.json')
    changes = {'version': '1.4.0', 'notebook': NAME, 'gpu': 'L4', 'ocr_executed': False,
               'parent_sha256': hashlib.sha256((SOURCE / 'PaddleOCR_VL16_A100_Representative20_v130.ipynb').read_bytes()).hexdigest(),
               'parent_run_code_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (SOURCE / 'runner_v130').glob('*') if p.is_file()},
               'bundled_sha256': bundle_hashes, 'sample_papers': 20, 'sample_pages': sum(r['pages'] for r in sample['records']),
               'unchanged': ['full unquantized weights', 'VL batch 1', '200 dpi', 'max_pixels=1284505', 'max_new_tokens=4096', 'model-default dtype, observed at runtime', 'raw output and correction audit'],
               'optimizations': ['copy PDFs once to local verified cache, 2 I/O workers', 'batch bound 20 papers / 300 pages / 512 MiB', 'no empty_cache for each table', 'one bounded asynchronous archive publisher', 'version-checked environment reuse'],
               'timing_note': 'No GPU inference performed. Structural validation does not establish runtime compatibility or recognition accuracy.'}
    (OUT / 'build_manifest.json').write_text(json.dumps(changes, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'notebook': str(OUT / NAME), 'cells': len(cells), 'executed': False}, ensure_ascii=False))


if __name__ == '__main__':
    build()
