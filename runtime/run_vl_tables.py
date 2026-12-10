from pathlib import Path
from collections import Counter
import hashlib,html,csv,json,math,time,tarfile,urllib.request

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
            from l4_support import native_text_quality
            try:
                quality = native_text_quality(page.get_text())
            except Exception as exc:
                quality = {'external_ocr_pending': True, 'external_ocr_reasons': ['native_text_read_error'], 'error': type(exc).__name__ + ': ' + str(exc)}
            manifest.setdefault('native_text_quality', []).append({'pdf_page': page_num, **quality})
            start = time.perf_counter(); png = pd/'page.png'
            page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False).save(png)
            result = list(model.predict(str(png), layout_shape_mode='rect'))[0]
            result.save_to_json(str(pd/'layout.json'))
            targets = [b for b in result['boxes'] if b['label'] == 'table']
            targets.sort(key=lambda b:(round(float(b['coordinate'][1])/60), float(b['coordinate'][0])))
            page_targets=[];page_figures=[]
            for i, target in enumerate(targets, 1):
                identifier = f'p{page_num:02d}_table_{i:02d}'
                coordinate = [float(v) for v in target['coordinate']]
                item = {'id': identifier, 'pdf_page': page_num, 'kind': 'table', 'detection_score': float(target['score']), 'detected_bbox_px': coordinate}
                item.update(crop_table(page, coordinate, dpi, pd, identifier))
                manifest['targets'].append(item)
                page_targets.append(item)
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
                page_figures.append(figure)
            from layout_coverage import supplement_page
            extra,coverage_events=supplement_page(page,model,page_figures,page_targets,dpi,pd,crop_table)
            manifest['targets'].extend(extra)
            manifest.setdefault('localization_coverage',[]).append({'pdf_page':page_num,'events':coverage_events,
                'supplement_count':len(extra),'source_accuracy_verified':False})
            manifest['pages'].append({'pdf_page': page_num, 'targets': len(targets)+len(extra),
                'primary_targets':len(targets),'supplement_targets':len(extra),
                'figure_regions':len(figures), 'seconds': time.perf_counter()-start})
            dump(pdir/'targets.json', manifest)
            print(source['code'], '第', page_num, '页，表格区域:', len(targets)+len(extra), flush=True)
        doc.close()
        status['papers'].append({'paper': source['code'], 'targets': len(manifest['targets'])})
        paddle.device.cuda.empty_cache()
    dump(run/'scan_summary.json', status)
