"""Recover unreadable native table text within the original PDF coordinates."""
import hashlib
from pathlib import Path

import fitz


def original_region(region, assets):
    """Resolve recursively split table IDs, preferring an exact archived ID."""
    while region and region not in assets and region.endswith(('_a', '_b')):
        region = region[:-2]
    return region if region in assets else None


def garbled(text):
    visible = ''.join((text or '').split())
    return bool(visible) and visible.count('\ufffd') * 2 > len(visible)


def repair_table_regions(bundle):
    pending = [a for a in bundle.get('assets', [])
               if a.get('kind', 'table') == 'table' and a.get('source_bbox_points')
               and garbled(a.get('native_region_text')) and not a.get('region_text_check')]
    if not pending or not bundle.get('pdf_path') or not bundle.get('pdf_sha256'):
        return
    pdf = Path(bundle['pdf_path'])
    if not pdf.is_file():
        return
    with pdf.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != bundle['pdf_sha256']:
            raise ValueError('Table region PDF identity mismatch')  # raise-class: input_integrity
    with fitz.open(pdf) as doc:
        for asset in pending:
            page = asset.get('physical_page')
            asset['region_text_check'] = 'unreadable'
            if not isinstance(page, int) or not 1 <= page <= len(doc):
                continue
            bounds = asset['source_bbox_points']
            if not isinstance(bounds, (tuple, list)) or len(bounds) != 4 or not all(
                    isinstance(v, (float, int)) for v in bounds):
                continue
            box = fitz.Rect(bounds)
            if box.is_empty or box.is_infinite:
                continue
            # get_textbox and clipped get_text use different glyph decoding flags.
            text = doc[page - 1].get_text('text', clip=box)
            # Design and treatment-definition tables may contain only words.
            # The caller still checks each requested numeric token separately.
            if garbled(text) or not any(c.isalnum() for c in text):
                continue
            asset['original_native_region_text'] = asset['native_region_text']
            asset['native_region_text'] = text
            asset['region_text_check'] = 'pdf_clip'
            for source in bundle.get('sources', []):
                if (source.get('kind') == 'archived_v190_table'
                        and source.get('source_id') == asset.get('source_id')
                        and asset.get('source_id')):
                    source['native_region_text'] = text
