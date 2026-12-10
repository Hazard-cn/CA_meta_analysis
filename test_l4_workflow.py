"""Offline checks only. Synthetic predictions never enter the real output directories."""
import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import threading
import types
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / 'reports/ocr20_L4_20261111'
sys.path.insert(0, str(OUT / 'runner_v140'))
sys.path.insert(0, str(OUT / 'test_dependencies'))
import archive_io as aio
import l4_support as support
import run_vl_tables as engine
import staged_runner as staged


@pytest.fixture
def synthetic(tmp_path):
    root = tmp_path / 'drive'
    source = root / 'input_pdfs'
    source.mkdir(parents=True)
    rows = []
    for i in range(20):
        code = f'A{5000+i}'
        data = ('synthetic input ' + code).encode()
        (source / (code + '.pdf')).write_bytes(data)
        rows.append({'extraction_id': code, 'paper_id': 'synthetic_' + code,
                     'sha256': hashlib.sha256(data).hexdigest(), 'pages': 1, 'table_caption_count': 1})
    return root, {'records': rows, 'population_count': 2789}


def test_input_staging_cache_and_corruption(tmp_path, synthetic, monkeypatch):
    root, sample = synthetic
    original = aio.copy_source
    calls = []
    def counted(src, dst):
        calls.append(str(src))
        return original(src, dst)
    monkeypatch.setattr(aio, 'copy_source', counted)
    cache = tmp_path / 'local'
    support.stage_inputs(root, cache, sample)
    assert len(calls) == 20
    result = support.stage_inputs(root, cache, sample)
    assert len(calls) == 20 and all(r['source'] == 'verified_local_cache' for r in result['papers'])
    (cache / 'input_pdfs/A5000.pdf').write_bytes(b'corrupted')
    support.stage_inputs(root, cache, sample)
    assert len(calls) == 21
    assert aio.digest(cache / 'input_pdfs/A5000.pdf') == sample['records'][0]['sha256']


def test_reject_changed_source_and_bad_sample(tmp_path, synthetic):
    root, sample = synthetic
    (root / 'input_pdfs/A5000.pdf').write_bytes(b'changed source')
    with pytest.raises(ValueError, match='不一致'):
        support.stage_inputs(root, tmp_path / 'local', sample)
    with pytest.raises(ValueError, match='本地磁盘'):
        support.stage_inputs(root, root / 'cache', sample)
    sample['records'][-1] = sample['records'][0]
    with pytest.raises(ValueError, match='重复'):
        support.validate_sample(sample)


def test_publisher_bounded_overlap_and_wait():
    started, release = threading.Event(), threading.Event()
    calls = []
    def publish(value):
        calls.append(value)
        if value == 1:
            started.set()
            assert release.wait(3)
    with support.PaperPublisher(publish) as publisher:
        publisher.submit(1)
        assert started.wait(3)
        with ThreadPoolExecutor(max_workers=1) as pool:
            second = pool.submit(publisher.submit, 2)
            assert not second.done()  # Cannot queue a second upload until first completes.
            release.set()
            second.result(timeout=3)
    assert calls == [1, 2]


def test_publisher_error_is_not_suppressed():
    calls = []
    def failed(value):
        calls.append(value)
        raise OSError('simulated upload failure')
    with pytest.raises(OSError, match='upload failure'):
        with support.PaperPublisher(failed) as publisher:
            publisher.submit(1)
            publisher.submit(2)
    assert calls == [1]


@pytest.mark.parametrize('rate,before,after,other,adjusted,estimate,actual', [
    (2, 100, 98, '否', False, 2, 2),
    (-1, -1, -1, '不确定', False, None, None),
    (2, 100, 98, '是', False, 2, None),
    (2, 100, 98, '不确定', False, 2, None),
    (2, 100, 98, '否', True, 2, None),
    (2, 100, 198, '否', False, 2, None),
    (float('nan'), None, None, '否', False, None, None),
])
def test_cu_accounting(rate, before, after, other, adjusted, estimate, actual):
    report = support.measure_cost(3600, rate, before, after, other, adjusted)
    assert report['estimated_compute_units_at_entered_rate'] == estimate
    assert report['approximate_task_compute_units_from_balance'] == actual


def test_text_issue_classification():
    assert support.native_text_quality('a' * 300)['external_ocr_pending'] is False
    assert support.native_text_quality('x')['external_ocr_reasons'] == ['sparse_native_text']
    assert 'invalid_text_encoding' in support.native_text_quality('abc' * 30 + '\ufffd' * 30)['external_ocr_reasons']


def test_cell_order_guards():
    notebook = json.loads((OUT / 'PaddleOCR_VL16_L4_Representative20_v140.ipynb').read_text(encoding='utf-8'))
    assert notebook['metadata']['colab']['gpuType'] == 'L4'
    for i in [4, 6, 8, 10, 12]:
        with pytest.raises(AssertionError):
            exec(compile(''.join(notebook['cells'][i]['source']), f'cell_{i}', 'exec'), {})
    for c in notebook['cells']:
        if c['cell_type'] == 'code':
            ast.parse(''.join(c['source']))
            assert c['outputs'] == [] and c['execution_count'] is None
            assert not any(ord(char) < 32 and char not in '\n\r\t' for char in ''.join(c['source']))
    gpu_guard = next(line for line in notebook['cells'][2]['source'] if line.startswith('assert re.search'))
    import re
    exec(gpu_guard, {'re': re, 'GPU': {'name': 'NVIDIA L4'}})


def test_gpu_guard_before_mount(monkeypatch):
    import subprocess
    fake_colab = types.ModuleType('google.colab')
    fake_colab.drive = types.SimpleNamespace(mount=lambda p: pytest.fail('wrong GPU should not mount Drive'))
    monkeypatch.setitem(sys.modules, 'google.colab', fake_colab)
    monkeypatch.setattr(subprocess, 'check_output', lambda cmd, **kw: 'Tesla T4, 15360, 550.0, 7.5' if '--query-gpu=name,memory.total,driver_version,compute_cap' in cmd else 'CUDA Version: 12.6')
    notebook = json.loads((OUT / 'PaddleOCR_VL16_L4_Representative20_v140.ipynb').read_text(encoding='utf-8'))
    with pytest.raises(AssertionError, match='不是L4'):
        exec(''.join(notebook['cells'][2]['source']), {})


def test_simulated_recognition_archive_resume(tmp_path, synthetic, monkeypatch):
    """Exercise real HTML/Excel export, asynchronous archive, receipt, cleanup and resume."""
    import pymupdf
    root, sample = synthetic
    local = tmp_path / 'session'
    aio.initialize_session(local)
    (local / 'requirements-freeze.txt').write_text('synthetic test only', encoding='utf-8')
    (local / 'inputs').mkdir()
    run = local / 'batch'
    run.mkdir()
    config = {'local_session_dir': str(local), 'run_dir': str(run), 'output_root': str(tmp_path / 'outputs'),
              'run_id': 'synthetic', 'batch_number': 1, 'papers_done_before_batch': 0, 'total_selected': 2,
              'processing_fingerprint': 'synthetic-fingerprint', 'processing_spec': {'synthetic': True},
              'superscript_guard': False, 'cleanup_local': True, 'minimum_free_bytes': 0,
              'max_pixels': 1284505, 'max_new_tokens': 4096, 'sample_records': sample['records'], 'papers': []}
    for row in sample['records'][:2]:
        code = row['extraction_id']
        pdf = local / 'inputs' / (code + '.pdf')
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((40, 50), 'synthetic evidence test')
            doc.save(pdf)
        sha = aio.digest(pdf)
        row['sha256'] = sha
        pdir = run / code
        page_dir = pdir / 'page_01'
        page_dir.mkdir(parents=True)
        for name in ['page.png', 'table.png', 'table_raw.png']:
            (page_dir / name).write_bytes(b'synthetic crop')
        (page_dir / 'layout.json').write_text('{}')
        target = {'id': 'p01_table_01', 'pdf_page': 1, 'kind': 'table',
                  'crop_file': str(page_dir / 'table.png'), 'raw_crop_file': str(page_dir / 'table_raw.png'),
                  'source_bbox_points': [0, 0, 200, 200]}
        manifest = {'targets': [target], 'source_sha256': sha, 'pages': [{'pdf_page': 1}], 'figures': [],
                    'native_text_quality': [{'pdf_page': 1, 'external_ocr_pending': False}]}
        aio.atomic_json(pdir / 'targets.json', manifest)
        config['papers'].append({'code': code, 'pdf': str(pdf), 'original_pdf': str(pdf), 'pages': 1,
                                 'sha256': sha, 'copy_and_verify_seconds': .001,
                                 'result_key': aio.result_key(code, sha, config['processing_fingerprint'])})
    raw_html = '<table><tr><td>0.01</td><td>8.6</td></tr></table>'
    class Prediction:
        def save_to_json(self, path):
            aio.atomic_json(path, {'parsing_res_list': [{'block_content': raw_html}]})
        def save_to_markdown(self, path):
            Path(path).write_text(raw_html)
    model = types.SimpleNamespace(predict=lambda *a, **kw: iter([Prediction()]))
    fake_paddle = types.SimpleNamespace(device=types.SimpleNamespace(cuda=types.SimpleNamespace(
        synchronize=lambda: None, empty_cache=lambda: pytest.fail('per-table empty_cache should be disabled'))))
    monkeypatch.setitem(sys.modules, 'paddle', fake_paddle)
    status = {'tables': [], 'model_load_seconds': 0.01}
    with support.PaperPublisher(staged.paper_callback(config)) as publisher:
        engine._recognize_papers(config, run, model, status, publisher)
    records = [json.loads(line) for line in (run / 'paper_receipts.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(records) == 2 and all(r['status'] == 'complete' for r in records)
    for record in records:
        assert aio.verified_completion(config['output_root'], record['key'], record['source_sha256'], config['processing_fingerprint'])
        archive = Path(config['output_root']) / record['archive']
        with zipfile.ZipFile(archive) as z:
            assert z.read(record['paper'] + '/p01_table_01/raw_table.html').decode() == raw_html
            assert record['paper'] + '/provenance/sample_identity.json' in z.namelist()
        assert not (run / record['paper']).exists()  # Cleaned only after receipt verification.
    summary = {'status': 'complete', 'papers': records}
    assert support.verify_summary(summary, config['output_root'], sample, require_all=False)
    with pytest.raises(ValueError, match='缺篇'):
        support.verify_summary(summary, config['output_root'], sample)
    archive.write_bytes(b'corrupted after publication')
    assert aio.verified_completion(config['output_root'], record['key'], record['source_sha256'], config['processing_fingerprint']) is None
    with pytest.raises(ValueError, match='回读失败'):
        support.verify_summary(summary, config['output_root'], sample, require_all=False)


def test_performance_resumed_work_not_counted_twice(tmp_path, synthetic):
    root, sample = synthetic
    rows = [{'paper': r['extraction_id'], 'source_sha256': r['sha256'], 'status': 'complete',
             'pages': 1, 'table_count': 1, 'successful_tables': 1, 'sum_predict_seconds': 1,
             'archive': 'archives/synthetic.zip'} for r in sample['records']]
    pilot = {'status': 'complete', 'counts': {'verified_complete': 1}, 'papers': rows[:1], 'benchmark': {'phase_seconds': {'scan': 1, 'recognize': 2}}}
    final = {'status': 'complete', 'counts': {'verified_complete': 20}, 'papers': [{**rows[0], 'reused': True}, *rows[1:]], 'benchmark': {'phase_seconds': {'scan': 19, 'recognize': 38}}}
    aio.atomic_json(root / 'runs/pilot/summary.json', pilot)
    aio.atomic_json(root / 'runs/final/summary.json', final)
    session = {'runs': [{'run_id': 'pilot', 'seconds': 3}, {'run_id': 'final', 'seconds': 57}]}
    report = support.performance_report(root, session, sample)
    assert report['unique_fresh_complete_papers'] == 20 and report['fresh_attempt_papers'] == 20
    assert report['predict_seconds'] == 20 and report['phase_wall_seconds']['recognize'] == 40
    assert report['planning_extrapolation']['observed_runner_seconds_per_paper'] == 3
    support.write_readable_report(root, report, sample)
    assert (root / '逐篇运行记录.csv').is_file()
    session['runs'] = [{'run_id': 'final', 'seconds': 57}]
    assert support.performance_report(root, session, sample)['planning_extrapolation']['population_runner_hours_linear'] is None


def test_interrupted_publication_keeps_local_evidence(tmp_path):
    evidence = tmp_path / 'original.txt'
    evidence.write_text('original evidence')
    archive = tmp_path / 'local.zip'
    aio.create_bundle([(evidence, 'original.txt')], archive, {'key': 'k', 'paper': 'A5000'}, reserve=0)
    def bad_copy(source, destination):
        Path(destination).write_bytes(b'partial upload')
    with pytest.raises(RuntimeError, match='回读校验失败'):
        aio.publish_bundle(archive, tmp_path / 'drive', {'key': 'k', 'paper': 'A5000'}, complete=True, copy_function=bad_copy)
    assert evidence.is_file() and archive.is_file()
    assert not (tmp_path / 'drive/completed/k.json').exists()
