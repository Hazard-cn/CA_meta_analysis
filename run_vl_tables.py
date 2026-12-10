"""PaddleOCR-VL 1.6 tables-only runner. Raw predictions are immutable outputs."""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import html
import importlib.metadata
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import threading
import time
import traceback
import urllib.request

VERSION = 'colab-vl-tables-1.3.0-pilot20'
MODEL_ASSETS = [
    ('PP-DocLayoutV3_infer', '98b9bac88c80f6bc0fda7e0bfc2cae180020371c0b2edbb1eb498a70ace751b1'),
    ('PaddleOCR-VL-1.6_infer', 'be3fdf23eb9c6e3e31f467b6405f8c686c21f997f27c25d242ff833eb8124f38'),
]
MODEL_BASE = 'https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0/'


def dump(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b''): h.update(block)
    return h.hexdigest()


def orientation(page, rect):
    """Use visible native glyph direction only to rotate a crop, never to fill cells."""
    import pymupdf
    votes = Counter()
    for span in page.get_texttrace():
        if span['type'] not in (0, 1) or span.get('opacity', 0) < .9: continue
        # texttrace coordinates are unrotated; rendered images include Page.rotation.
        angle = (math.degrees(math.atan2(span['dir'][1], span['dir'][0])) + page.rotation) % 360
        nearest = (round(angle / 90) * 90) % 360
        if abs((angle - nearest + 180) % 360 - 180) > 8: continue
        for char in span['chars']:
            if chr(char[0]).isspace(): continue
            if pymupdf.Point(char[2]) * page.rotation_matrix in rect: votes[nearest] += 1
    total = sum(votes.values())
    if total >= 8:
        direction, weight = votes.most_common(1)[0]
        if weight / total >= .8:
            return {'rotation_clockwise': (-direction) % 360, 'pdf_page_rotation': page.rotation, 'method': 'visible_pdf_glyph_direction_in_rendered_coordinates', 'vote_fraction': weight / total, 'visible_char_count': total, 'review_required': False}
    return {'rotation_clockwise': 0, 'method': 'unresolved_native_orientation', 'visible_char_count': total, 'review_required': True}


def prepare_models(model_root):
    model_root.mkdir(parents=True, exist_ok=True)
    record = []
    for name, expected in MODEL_ASSETS:
        folder = model_root / name
        marker = folder / '_verified_archive_sha256.txt'
        if marker.exists() and marker.read_text().strip() == expected and (folder / 'inference.yml').exists():
            record.append({'name': name, 'archive_sha256': expected, 'source': MODEL_BASE + name + '.tar', 'cache': 'verified_archive_cache'})
            continue
        archive = model_root / (name + '.tar')
        if not archive.exists() or digest(archive) != expected:
            print('下载模型:', name, flush=True)
            temporary = model_root / (name + '.tar.part')
            urllib.request.urlretrieve(MODEL_BASE + name + '.tar', temporary)
            if digest(temporary) != expected: raise RuntimeError('模型归档校验失败: ' + name)
            temporary.replace(archive)
        # Extract only under the intended model directory using Python's safe data filter.
        with tarfile.open(archive) as tf:
            for member in tf.getmembers():
                target = (model_root / member.name).resolve()
                if not target.is_relative_to(model_root.resolve()): raise ValueError('Unsafe model archive path')
            tf.extractall(model_root, filter='data')
        if not (folder / 'inference.yml').exists(): raise RuntimeError('模型缺少inference.yml: ' + name)
        marker.write_text(expected, encoding='utf-8')
        record.append({'name': name, 'archive_sha256': expected, 'source': MODEL_BASE + name + '.tar', 'cache': 'download_or_checked_archive'})
    return record


def cell_map(table_html):
    """Keep merged cells as anchors + spans, do not duplicate their values."""
    from bs4 import BeautifulSoup
    tables = BeautifulSoup(table_html, 'html.parser').find_all('table')
    result = []
    for ti, table in enumerate(tables):
        occupied = set(); cells = []; maxrow = maxcol = 0
        for ri, tr in enumerate(table.find_all('tr')):
            ci = 0
            for td in tr.find_all(['th', 'td'], recursive=False):
                while (ri, ci) in occupied: ci += 1
                rs, cs = int(td.get('rowspan', 1)), int(td.get('colspan', 1))
                if rs < 1 or cs < 1 or rs > 1000 or cs > 1000: raise ValueError('Invalid table span')
                for dr in range(rs):
                    for dc in range(cs):
                        position = (ri + dr, ci + dc)
                        if position in occupied: raise ValueError('Overlapping table spans')
                        occupied.add(position)
                cells.append({'row': ri, 'column': ci, 'rowspan': rs, 'colspan': cs, 'text': td.get_text(' ', strip=True), 'inner_html': td.decode_contents()})
                maxrow, maxcol = max(maxrow, ri + rs), max(maxcol, ci + cs)
                ci += cs
        result.append({'table_index': ti, 'rows': maxrow, 'columns': maxcol, 'cells': cells})
    return result


def export_cells(table_html, destination, stem):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    mapped = cell_map(table_html)
    dump(destination / (stem + '_cells.json'), mapped)
    book = Workbook(); book.remove(book.active)
    for item in mapped:
        sheet = book.create_sheet('table_' + str(item['table_index'] + 1))
        matrix = [[''] * item['columns'] for _ in range(item['rows'])]
        for cell in item['cells']:
            r, c = cell['row'], cell['column']
            matrix[r][c] = cell['text']
            x = sheet.cell(r + 1, c + 1, cell['text'])
            x.data_type = 's'  # preserve original literal strings, including leading '='.
            x.alignment = Alignment(wrap_text=True, vertical='top')
            if cell['rowspan'] > 1 or cell['colspan'] > 1:
                sheet.merge_cells(start_row=r+1, start_column=c+1, end_row=r+cell['rowspan'], end_column=c+cell['colspan'])
        sheet.freeze_panes = 'A2'
        for ci in range(1, item['columns']+1): sheet.column_dimensions[get_column_letter(ci)].width = 21
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill('solid', fgColor='E8F0F6')
        name = stem + ('' if len(mapped) == 1 else '_' + str(item['table_index'] + 1))
        with (destination / (name + '.csv')).open('w', newline='', encoding='utf-8-sig') as f: csv.writer(f).writerows(matrix)
    if mapped: book.save(destination / (stem + '.xlsx'))
    return mapped


def crop_table(page, coordinate, dpi, destination, identifier):
    import pymupdf
    from PIL import Image
    width = math.ceil(page.rect.width * dpi / 72); height = math.ceil(page.rect.height * dpi / 72)
    x0, y0, x1, y1 = coordinate
    bbox = [max(0, int(x0)-4), max(0, int(y0)-4), min(width, int(x1)+5), min(height, int(y1)+5)]
    rect = pymupdf.Rect(*(v * 72 / dpi for v in bbox))
    raw = destination / (identifier + '_crop_raw.png')
    page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, clip=rect, alpha=False).save(raw)
    orient = orientation(page, rect)
    final = destination / (identifier + '_crop.png')
    with Image.open(raw) as im: im.rotate(-orient['rotation_clockwise'], expand=True).save(final)
    return {'crop_bbox_px': bbox, 'source_bbox_points': list(rect), 'raw_crop_file': str(raw), 'crop_file': str(final), 'orientation': orient}


def scan(config):
    import pymupdf
    from paddlex import create_model
    import paddle
    t = time.perf_counter()
    model = create_model(model_name='PP-DocLayoutV3', model_dir=str(Path(config['model_root'])/'PP-DocLayoutV3_infer'), device='gpu:0', batch_size=1, threshold=.3, layout_nms=True)
    status = {'phase': 'scan', 'model_load_seconds': time.perf_counter()-t, 'papers': []}
    run = Path(config['run_dir']); dpi = config['dpi']
    for source in config['papers']:
        pdir = run/source['code']; pdir.mkdir(exist_ok=True)
        doc = pymupdf.open(source['pdf'])
        manifest = {'source_pdf': source['pdf'], 'source_sha256': source['sha256'], 'paper': source['code'], 'dpi': dpi, 'requested_kind': 'table', 'targets': [], 'pages': []}
        for page_num, page in enumerate(doc, 1):
            if config.get('page_filter') and page_num not in config['page_filter']: continue
            if config.get('minimum_free_bytes') is not None:
                from archive_io import require_space
                require_space(run, reserve=config['minimum_free_bytes'])
            pd = pdir/f'page_{page_num:02d}'; pd.mkdir(exist_ok=True)
            start = time.perf_counter(); png = pd/'page.png'
            page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False).save(png)
            result = list(model.predict(str(png), layout_shape_mode='rect'))[0]
            result.save_to_json(str(pd/'layout.json'))
            targets = [b for b in result['boxes'] if b['label'] == 'table']
            targets.sort(key=lambda b:(round(float(b['coordinate'][1])/60), float(b['coordinate'][0])))
            for i, target in enumerate(targets, 1):
                identifier = f'p{page_num:02d}_table_{i:02d}'
                coordinate = [float(v) for v in target['coordinate']]
                item = {'id': identifier, 'pdf_page': page_num, 'kind': 'table', 'detection_score': float(target['score']), 'detected_bbox_px': coordinate}
                item.update(crop_table(page, coordinate, dpi, pd, identifier))
                manifest['targets'].append(item)
            figures = [b for b in result['boxes'] if b['label'] in {'image', 'chart', 'figure'}]
            figures.sort(key=lambda b: (float(b['coordinate'][1]), float(b['coordinate'][0])))
            for fi, box in enumerate(figures, 1):
                fid = f'p{page_num:02d}_figure_{fi:02d}'
                figure = {'id':fid, 'kind':'figure', 'layout_label':box['label'], 'pdf_page':page_num,
                          'detection_score':float(box['score']), 'source_accuracy_verified':False,
                          'compiler_eligible':False}
                figure.update(crop_table(page, list(map(float,box['coordinate'])), dpi, pd, fid))
                figure['native_region_text'] = page.get_textbox(pymupdf.Rect(figure['source_bbox_points']))
                manifest.setdefault('figures', []).append(figure)
            manifest['pages'].append({'pdf_page': page_num, 'targets': len(targets), 'figure_regions':len(figures), 'seconds': time.perf_counter()-start})
            dump(pdir/'targets.json', manifest)
            print(source['code'], '第', page_num, '页，表格区域:', len(targets), flush=True)
        doc.close()
        status['papers'].append({'paper': source['code'], 'targets': len(manifest['targets'])})
        paddle.device.cuda.empty_cache()
    dump(run/'scan_summary.json', status)


def recognize(config, on_paper_complete=None):
    import paddle, paddlex, yaml
    from paddleocr import PaddleOCRVL
    from table_superscript_guard import SourceTypography, guard_table_html, preview_html
    from content_guard import apply_reviewed_fixes
    from structure_guard import apply_reviewed_structure
    run = Path(config['run_dir'])
    settings = yaml.safe_load((Path(paddlex.__file__).parent/'configs/pipelines/PaddleOCR-VL-1.6.yaml').read_text(encoding='utf-8'))
    settings.update(batch_size=1, use_queues=False, use_layout_detection=False, use_chart_recognition=False, use_seal_recognition=False, use_ocr_for_image_block=False, markdown_ignore_labels=[])
    settings['SubModules']['VLRecognition'].update(batch_size=1, model_dir=str(Path(config['model_root'])/'PaddleOCR-VL-1.6_infer'))
    (run/'effective_pipeline.yaml').write_text(yaml.safe_dump(settings, sort_keys=False), encoding='utf-8')
    t = time.perf_counter()
    model = PaddleOCRVL(pipeline_version='v1.6', device='gpu:0', use_doc_orientation_classify=False, use_doc_unwarping=False, use_layout_detection=False, use_chart_recognition=False, use_queues=False, paddlex_config=settings)
    status = {'phase': 'recognize', 'model_load_seconds': time.perf_counter()-t, 'tables': []}
    from benchmark_support import model_precision
    config['model_runtime'] = model_precision(model)
    status['model_runtime'] = config['model_runtime']
    dump(run/'model_runtime.json', config['model_runtime'])
    print('MODEL_PRECISION', json.dumps(config['model_runtime'], ensure_ascii=False), flush=True)
    for source in config['papers']:
        pdir = run/source['code']; manifest = json.loads((pdir/'targets.json').read_text(encoding='utf-8'))
        paper_entries = []
        with SourceTypography(source['pdf'], source['sha256']) as typography:
            for item in manifest['targets']:
                if config.get('minimum_free_bytes') is not None:
                    from archive_io import require_space
                    require_space(run, reserve=config['minimum_free_bytes'])
                start = time.perf_counter(); destination = pdir/item['id']; destination.mkdir(exist_ok=False)
                entry = {'paper': source['code'], **item, 'status': 'started', 'source_accuracy_verified': False, 'analysis_ready': False}
                try:
                    paddle.device.cuda.empty_cache()
                    prediction_start = time.perf_counter()
                    result = list(model.predict(item['crop_file'], use_layout_detection=False, prompt_label='table', use_chart_recognition=False, max_pixels=config['max_pixels'], max_new_tokens=config['max_new_tokens']))[0]
                    entry['predict_seconds'] = time.perf_counter()-prediction_start
                    result.save_to_json(str(destination/'raw_result.json'))
                    result.save_to_markdown(str(destination/'raw_result.md'))
                    result_json = json.loads((destination/'raw_result.json').read_text(encoding='utf-8'))
                    raw = '\n'.join(b['block_content'] for b in result_json['parsing_res_list'])
                    raw_file = destination/'raw_table.html'; raw_file.write_text(raw, encoding='utf-8')
                    raw_hash = digest(raw_file)
                    maps = export_cells(raw, destination, 'raw_table')
                    if not maps: raise ValueError('模型输出不含HTML表格，保留原始结果供复核')
                    (destination/'raw_preview.html').write_text(preview_html(raw, item['id']+' 模型原始结果'), encoding='utf-8')
                    corrected = raw
                    if config['superscript_guard']:
                        corrected, audit = guard_table_html(raw, typography, item['pdf_page'], item['source_bbox_points'])
                        dump(destination/'superscript_audit.json', audit)
                        entry['superscript_corrected_cells'] = audit['corrected_cells']
                        entry['marker_symbol_corrected_cells'] = audit['marker_symbol_corrected_cells']
                        entry['superscript_review_required_cells'] = audit['review_required_cells']
                    if config.get('reviewed_content_fixes', False):
                        corrected, content_audit = apply_reviewed_fixes(corrected, source['pdf'], item['pdf_page'])
                        dump(destination/'reviewed_content_audit.json', content_audit)
                        entry['reviewed_content_corrected_cells'] = len(content_audit['changes'])
                    if config.get('reviewed_structure_fixes', False):
                        corrected, structure_audit = apply_reviewed_structure(corrected, source['pdf'], item['pdf_page'])
                        dump(destination/'reviewed_structure_audit.json', structure_audit)
                        entry['reviewed_structure_corrected_tables'] = len(structure_audit['changes'])
                    if config['superscript_guard'] or config.get('reviewed_content_fixes', False) or config.get('reviewed_structure_fixes', False):
                        (destination/'corrected_table.html').write_text(corrected, encoding='utf-8')
                        (destination/'corrected_preview.html').write_text(preview_html(corrected, item['id']+' 来源核对后的独立副本'), encoding='utf-8')
                        export_cells(corrected, destination, 'corrected_table')
                        entry['corrected_preview'] = str((destination/'corrected_preview.html').relative_to(run)).replace('\\','/')
                    assert digest(raw_file) == raw_hash, '原始输出被意外修改'
                    entry.update(status='success', raw_html_sha256=raw_hash, table_count_in_crop=len(maps), preview=str((destination/'raw_preview.html').relative_to(run)).replace('\\','/'))
                except Exception:
                    entry.update(status='failed', error=traceback.format_exc())
                    dump(destination/'error.json', entry)
                    print(entry['error'], flush=True)
                entry['total_seconds'] = time.perf_counter()-start
                status['tables'].append(entry)
                paper_entries.append(entry)
                dump(run/'recognition_summary.json', status)
                print('TABLE_DONE', source['code'], item['id'], entry['status'], round(entry.get('predict_seconds',0),2), '秒', flush=True)
        # Publish only after the whole paper is finished and the source PDF is closed.
        if on_paper_complete is not None:
            on_paper_complete(source, manifest, paper_entries, status['model_load_seconds'])
    if not status['tables']: dump(run/'recognition_summary.json', status)


def monitor_worker(command, destination):
    """Sample worker RSS and device/worker GPU memory separately; null stays missing."""
    import psutil
    handle = None; nvml = None
    try:
        import pynvml as nvml
        nvml.nvmlInit(); handle = nvml.nvmlDeviceGetHandleByIndex(0)
    except Exception: pass
    samples = []; start = time.perf_counter()
    with (destination/'run.log').open('w', encoding='utf-8') as log, (destination/'resources.jsonl').open('w', encoding='utf-8') as trace:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8', errors='replace', bufsize=1)
        def read_output():
            for line in proc.stdout:
                log.write(line); log.flush(); print(line, end='', flush=True)
        thread = threading.Thread(target=read_output, daemon=True); thread.start()
        while proc.poll() is None:
            row = {'elapsed_seconds': time.perf_counter()-start, 'worker_rss_bytes': None, 'device_used_bytes': None, 'worker_gpu_bytes': None, 'gpu_utilization_percent': None}
            try:
                ps = psutil.Process(proc.pid); family = [ps]+ps.children(recursive=True)
                row['worker_rss_bytes'] = sum(p.memory_info().rss for p in family)
                if handle is not None:
                    row['device_used_bytes'] = nvml.nvmlDeviceGetMemoryInfo(handle).used
                    row['gpu_utilization_percent'] = nvml.nvmlDeviceGetUtilizationRates(handle).gpu
                    pids = {p.pid for p in family}
                    values = [p.usedGpuMemory for p in nvml.nvmlDeviceGetComputeRunningProcesses(handle) if p.pid in pids]
                    if values and all(isinstance(v,int) and 0<=v<2**60 for v in values): row['worker_gpu_bytes'] = sum(values)
            except Exception as e: row['sample_error'] = type(e).__name__
            samples.append(row); trace.write(json.dumps(row)+'\n'); trace.flush()
            time.sleep(1)
        thread.join(timeout=5)
    if handle is not None:
        try: nvml.nvmlShutdown()
        except Exception: pass
    summary = {'exit_code': proc.returncode, 'wall_seconds': time.perf_counter()-start, 'sample_interval_seconds': 1, 'samples': len(samples)}
    for key in ['worker_rss_bytes','device_used_bytes','worker_gpu_bytes']:
        values = [r[key] for r in samples if r[key] is not None]
        summary['peak_'+key] = max(values) if values else None
    values = [r['gpu_utilization_percent'] for r in samples if r['gpu_utilization_percent'] is not None]
    summary['gpu_utilization_mean_percent'] = sum(values)/len(values) if values else None
    summary['gpu_utilization_peak_percent'] = max(values) if values else None
    dump(destination/'resource_summary.json', summary)
    return summary


def execute(config):
    import pymupdf
    import paddle
    if not paddle.is_compiled_with_cuda() or paddle.device.cuda.device_count() < 1:
        raise RuntimeError('未检测到可用Paddle GPU，请在Colab选择GPU运行时后重试。')
    root = Path(config['root']); run = Path(config['run_dir']); run.mkdir(parents=True, exist_ok=False)
    source_dir = root/'input_pdfs'
    selected = []
    for path in sorted(source_dir.glob('*.pdf')):
        import re
        match = re.search(r'A\d{4}',path.name)
        if match and (not config['paper_codes'] or match[0] in config['paper_codes']):
            with pymupdf.open(path) as d: pages = len(d)
            selected.append({'code': match[0], 'pdf': str(path), 'sha256': digest(path), 'pages': pages})
    if not selected: raise ValueError('没有找到所选PDF，请核对input_pdfs目录。')
    if len({p['code'] for p in selected}) != len(selected): raise ValueError('同一文章编号对应多个PDF，需要先人工选择，不能覆盖。')
    if config['paper_codes'] and set(config['paper_codes']) != {p['code'] for p in selected}: raise ValueError('部分指定论文未找到。')
    config['papers'] = selected; config['runner_version'] = VERSION
    config['models'] = prepare_models(Path(config['model_root']))
    config['versions'] = {p:importlib.metadata.version(p) for p in ['paddleocr','paddlex','paddlepaddle-gpu','sentencepiece','protobuf','pymupdf']}
    config['python'] = sys.version
    config['gpu_inventory'] = subprocess.check_output(['nvidia-smi','--query-gpu=name,memory.total,driver_version','--format=csv,noheader'],text=True).strip()
    config['script_sha256'] = digest(__file__)
    config['supporting_file_sha256'] = {name: digest(Path(__file__).with_name(name)) for name in ['table_superscript_guard.py','typography_v1.py','verified_glyphs.json','content_guard.py','reviewed_content_fixes.json','structure_guard.py','reviewed_structure_fixes.json']}
    cfg_path = run/'run_config.json'; dump(cfg_path, config)
    (run/'requirements-freeze.txt').write_text(subprocess.check_output([sys.executable,'-m','pip','freeze'],text=True),encoding='utf-8')
    phases = {}
    for phase in ['scan','recognize']:
        pd = run/('phase_'+phase); pd.mkdir()
        phases[phase] = monitor_worker([sys.executable, '-u', __file__, '--config', str(cfg_path), '--phase', phase], pd)
        if phases[phase]['exit_code'] != 0: raise RuntimeError(phase+'阶段失败，请查看'+str(pd/'run.log'))
    rec = json.loads((run/'recognition_summary.json').read_text(encoding='utf-8'))
    count = Counter(x['paper'] for x in rec['tables'])
    summary = {'runner_version': VERSION, 'run_dir': str(run), 'status': 'complete' if all(x['status']=='success' for x in rec['tables']) else 'partial_failure', 'papers': [{'paper':p['code'],'pages':p['pages'],'detected_tables':count[p['code']]} for p in selected], 'table_count': len(rec['tables']), 'successes': sum(x['status']=='success' for x in rec['tables']), 'sum_table_predict_seconds':sum(x.get('predict_seconds',0) for x in rec['tables']), 'phases': phases, 'source_accuracy_verified': False, 'analysis_ready': False}
    summary['coverage_notes'] = [f'{p["code"]}: 未检测到表格，请人工核查' for p in selected if count[p['code']]==0]
    dump(run/'summary.json', summary)
    rows=[]
    for entry in rec['tables']:
        rows.append({'paper':entry['paper'],'id':entry['id'],'pdf_page':entry['pdf_page'],'status':entry['status'],'predict_seconds':entry.get('predict_seconds'),'rotation_clockwise':entry['orientation']['rotation_clockwise'],'orientation_review_required':entry['orientation']['review_required'],'superscript_corrected_cells':entry.get('superscript_corrected_cells',0),'marker_symbol_corrected_cells':entry.get('marker_symbol_corrected_cells',0),'reviewed_content_corrected_cells':entry.get('reviewed_content_corrected_cells',0),'reviewed_structure_corrected_tables':entry.get('reviewed_structure_corrected_tables',0),'superscript_review_required_cells':entry.get('superscript_review_required_cells',0),'preview':entry.get('preview',''),'corrected_preview':entry.get('corrected_preview','')})
    if rows:
        with (run/'tables_index.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
    cards=''.join('<tr><td>'+html.escape(r['paper'])+'</td><td>'+str(r['pdf_page'])+'</td><td><a href="'+html.escape(r['preview'],quote=True)+'">'+html.escape(r['id'])+' 原始</a>'+(' · <a href="'+html.escape(r['corrected_preview'],quote=True)+'">修正副本</a>' if r['corrected_preview'] else '')+'</td><td>'+html.escape(r['status'])+'</td><td>'+str(round(r['predict_seconds'] or 0,2))+'</td><td>'+str(r['superscript_corrected_cells']+r['marker_symbol_corrected_cells'])+'</td></tr>' for r in rows)
    (run/'打开查看_表格结果.html').write_text('<!doctype html><meta charset="utf-8"><title>VL表格结果</title><style>body{font:16px/1.7 sans-serif;padding:30px}table{border-collapse:collapse}td,th{padding:10px;border:1px solid #ccc}</style><h1>PaddleOCR-VL 1.6 表格结果</h1><p>仅识别检测到的表格区域。检测区域编号不是论文原表号。数值、处理归属、单位和标记仍须原文复核。原始结果与校正副本分别保存。</p><p>CSV保留单元格锚点，合并范围见_cells.json；Excel保留合并单元格，不自动填补处理标签。</p><table><tr><th>论文</th><th>PDF页</th><th>区域</th><th>状态</th><th>识别秒数</th><th>上标校正格数</th></tr>'+cards+'</table>',encoding='utf-8')
    print('完成。输出目录:',run,flush=True)
    print(json.dumps(summary,ensure_ascii=False,indent=2),flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True);parser.add_argument('--phase',choices=['scan','recognize'])
    args=parser.parse_args();config=json.loads(Path(args.config).read_text(encoding='utf-8'))
    os.environ.setdefault('PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK','True')
    os.environ.setdefault('PADDLE_PDX_MODEL_SOURCE','BOS')
    if args.phase: {'scan':scan,'recognize':recognize}[args.phase](config)
    else: execute(config)
