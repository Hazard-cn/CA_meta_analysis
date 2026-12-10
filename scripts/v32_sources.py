"""Freeze exactly ten completed v1.9 OCR papers; no OCR/model calls."""
from __future__ import annotations
import argparse
import json
import shutil
from pathlib import Path
import fitz
from v32_common import VERSION, load, save, digest, utc
from v3_paddle_tables import parse_tables
from external_table_sources import export_package, read_package
from v3_pipeline import prepare

# Deliberate engineering sample, not a random prevalence/accuracy sample.
PILOT_CODES = [
    'S24da4880a2dc0f35', # wheat/maize, long-term SOC, marginal means
    'S18353ef176229c54', # maize and soil properties
    'S1de1d3a94349ecc2', # rice, long-term N treatments
    'S7cfb9bb053fc4daa', # water/N, wheat rotation
    'S3b982e92d267eaf9', # economics, wheat-maize
    'Sd71318ce7476038d', # MBC, sorghum
    'S920761ee9d0a226f', # runoff/erosion
    'S05e5bc0a0f75fb72', # carbon emissions and water
    'Sdfaeb8015f7a1006', # SOC fractions and aggregation
    'Sab255a728689f08a', # rice-wheat, water/N efficiency
]

def freeze_one(record, alias, root):
    source = Path(record['local_results'])
    targets = load(source / 'targets.json')
    pdf = Path(targets['source_pdf'])
    if record.get('status') != 'complete' or digest(pdf) != record['sha256'] or targets['source_sha256'] != record['sha256']:
        raise ValueError('Incomplete paper or PDF identity mismatch: ' + record['code'])
    dest = root / 'frozen_ocr' / alias
    dest.mkdir(parents=True)
    regions, hashes = [], {}
    for target in targets['targets']:
        if target['kind'] != 'table':
            continue
        rid = target['id']
        if Path(rid).name != rid or '..' in rid:
            raise ValueError('Unsafe region ID')
        recpath = source / rid / 'record.json'
        htmlpath = source / rid / 'candidate_table.html'
        rec = load(recpath)
        if rec.get('source_sha256') != record['sha256'] or rec.get('pdf_page') != target['pdf_page']:
            raise ValueError('OCR source/page mismatch')
        if rec.get('parse_error') or rec.get('status') != 'processed':
            raise ValueError('OCR region not successfully processed')
        htmlsha = digest(htmlpath)
        if htmlsha != rec.get('candidate_sha256'):
            raise ValueError('OCR candidate hash mismatch')
        tables = parse_tables(htmlpath.read_text(encoding='utf-8-sig'))
        if not tables:
            raise ValueError('Empty accepted OCR region')
        shutil.copy2(htmlpath, dest / (rid + '.selected.html'))
        shutil.copy2(recpath, dest / (rid + '.upstream_record.json'))
        hashes[str(htmlpath)], hashes[str(recpath)] = htmlsha, digest(recpath)
        regions.append({'region_id': rid, 'page': target['pdf_page'], 'status': 'candidate',
                        'source_bbox_points': target['source_bbox_points'], 'tables': tables,
                        'reviewed_provenance': {'corrected_sha256': htmlsha},
                        'upstream_record_sha256': digest(recpath),
                        'upstream_review_required': rec.get('review_required'),
                        'upstream_capability_limits': rec.get('capability_limits', [])})
    hashes[str(source / 'targets.json')] = digest(source / 'targets.json')
    hashes[str(pdf)] = digest(pdf)
    manifest = {'format': 'ca_paddle_table_input_1', 'paper_id': alias,
                'pdf_sha256': record['sha256'], 'pdf_pages': record['pages'],
                'regions': regions, 'input_hashes': hashes,
                'reuse_basis': 'user_instruction_2026-11-14_existing_OCR',
                'transcription_rechecked': False, 'ocr_calls': 0}
    save(dest / 'manifest.json', manifest)
    package = export_package(dest, root / 'external_packages' / alias, True)
    checked = read_package(root / 'external_packages' / alias / 'external_tables.json', alias, record['sha256'], record['pages'])
    if checked['fallback']:
        raise ValueError('Frozen OCR packaging failed: ' + json.dumps(checked['fallback']))
    pdfdir = root / 'pdfs'
    pdfdir.mkdir(exist_ok=True)
    shutil.copy2(pdf, pdfdir / (alias + '.pdf'))
    save(dest / 'upstream_targets.json', targets)
    return {'paper_id': alias, 'alias_scope': 'V3.2 pilot only; never join to historic A IDs',
            'original_paper_id': record['paper_id'], 'ocr_code': record['code'],
            'title': record['name'], 'pdf_sha256': record['sha256'],
            'original_pdf': str(pdf), 'ocr_directory': str(source),
            'pages': record['pages'], 'accepted_tables': len(package['regions']),
            'input_hashes': hashes}

def body_without_accepted_tables(pdf, regions):
    """Keep original reading order; omit only glyph centers inside accepted boxes."""
    pages = []
    with fitz.open(pdf) as doc:
        for number, page in enumerate(doc, 1):
            boxes = [fitz.Rect(r['source_bbox_points']) for r in regions if r['page'] == number]
            lines = []
            for block in page.get_text('rawdict')['blocks']:
                for line in block.get('lines', []):
                    chars = []
                    for span in line.get('spans', []):
                        for char in span.get('chars', []):
                            x0, y0, x1, y1 = char['bbox']
                            point = fitz.Point((x0+x1)/2, (y0+y1)/2)
                            if not any(point in box for box in boxes):
                                chars.append(char['c'])
                    text = ''.join(chars).strip()
                    if text:
                        lines.append(text)
            pages.append('=== PDF PAGE %d ===\n%s' % (number, '\n'.join(lines)))
    return '\n\n'.join(pages)

def freeze(root, completed_index):
    root = Path(root).resolve()
    if (root / 'pilot_manifest.json').exists():
        raise FileExistsError('Pilot inputs already frozen; use existing manifest')
    records = {r['code']: r for r in load(completed_index)['papers']}
    if len(PILOT_CODES) != 10 or len(set(PILOT_CODES)) != 10:
        raise ValueError('This entry point permits exactly 10 papers')
    entries = [freeze_one(records[code], f'A{9001+i:04d}', root) for i, code in enumerate(PILOT_CODES)]
    batch = prepare(root / 'pdfs', root / 'prepared', [e['paper_id'] for e in entries], external_tables=root / 'external_packages')
    record = load(batch / 'batch_preparation.json')
    for entry in record['papers']:
        folder = batch / entry['folder']
        package = load(folder / 'semantic_input/external_tables/external_tables.json')
        text = body_without_accepted_tables(entry['pdf'], package['regions'])
        (folder / 'semantic_input/body_without_accepted_tables.txt').write_text(text, encoding='utf-8')
    save(root / 'pilot_manifest.json', {'version': VERSION, 'created_at': utc(), 'papers': entries,
         'prepared_batch': str(batch), 'sample_design': 'purposive engineering stress sample; not prevalence estimation',
         'source_index': str(completed_index), 'source_index_sha256': digest(completed_index),
         'ocr_inference_calls': 0, 'new_table_transcription_calls': 0,
         'source_accuracy_verified': False, 'analysis_ready': False})
    return batch

if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--completed-index', type=Path, required=True)
    a = p.parse_args()
    print(freeze(a.output, a.completed_index))
