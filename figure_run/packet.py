"""PDF-native hints and fresh, local-only PyMuPDF renders."""
import math
import re
import threading
import time
from pathlib import Path
import fitz
from .common import FLAGS, allowed, sha256, textfile, write

PDF_LOCK = threading.RLock()

CAPTION = re.compile(r'^\s*(?:(?:Fig\.?|Figure|FIGURE|FIG\.?|Supplementary\s+Fig\w*\.?|Plate)\s*S?\s*\d+|\u56fe\s*\d+)', re.I)
METHODS = re.compile(r'^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:materials?\s+(?:and|&)\s+methods?|methods?|experimental(?:\s+(?:design|procedures?|methods?))?)\s*$', re.I)

def usable_native_text(text):
    return sum(c.isalnum() for c in text) >= 20 and text.count('\ufffd') <= max(1, len(text) * .05)

def image_record(path, **metadata):
    path = Path(path)
    return {'path': str(path), 'sha256': sha256(path), 'bytes': path.stat().st_size, **metadata}

def methods_excerpt(texts, limit):
    lines = [(i, line) for i, text in enumerate(texts, 1) for line in text.splitlines()]
    start = next((n for n, (_, line) in enumerate(lines) if METHODS.match(line)), None)
    mode = 'methods_heading'
    if start is None:
        mode = 'after_abstract_fallback'
        abstract = next((n for n, (_, line) in enumerate(lines) if re.match(r'^\s*abstract\b', line, re.I)), None)
        if abstract is not None:
            start = next((n for n in range(abstract + 1, len(lines)) if re.match(r'^\s*(?:key\s*words?\b|(?:1[.)]?\s*)?introduction\b)', lines[n][1], re.I)), abstract + 1)
        else:
            start = 0
            mode = 'start_of_native_text_fallback_no_abstract'
    chunks, pages, used = [], [], 0
    for page, line in lines[start:]:
        prefix = f'[PHYSICAL PAGE {page}]\n' if page not in pages else ''
        piece = (prefix + line + '\n')[:max(0, limit - used)]
        if not piece:
            break
        chunks.append(piece)
        if page not in pages:
            pages.append(page)
        used += len(piece)
    return {'text': ''.join(chunks), 'source_pages': pages, 'mode': mode}

def build_packet(paper, folder, policy, checkpoint=lambda: None):
    start = time.monotonic()
    folder = allowed(folder)
    pages, texts, captions = [], [], []
    # Acquire before open; close the document before releasing the process-wide lock.
    with PDF_LOCK, fitz.open(paper['pdf_path']) as doc:
        if len(doc) != paper['input_pages'] or len(doc) > policy['max_pdf_pages']:
            raise ValueError('Actual page count disagrees with registry')
        for num, page in enumerate(doc, 1):
            checkpoint()
            native = page.get_text('text')
            texts.append(native)
            lines = [s.strip() for s in native.splitlines() if CAPTION.match(s)]
            captions.extend({'page': num, 'line': line} for line in lines)
            images, drawings = page.get_images(full=True), page.get_drawings()
            area = max(1, page.rect.get_area())
            image_rects = []
            for img in images:
                image_rects.extend(page.get_image_rects(img[0]))
            large_images = sum(r.get_area() / area >= policy['large_visual_area_fraction'] for r in image_rects)
            # Conservative offline evidence: large individual drawings or their combined occupied area.
            drawing_rects = [fitz.Rect(d['rect']) for d in drawings if d.get('rect')]
            union = fitz.Rect()
            for rect in drawing_rects:
                union |= rect
            large_drawings = any(r.get_area() / area >= policy['large_visual_area_fraction'] for r in drawing_rects)
            large_drawings = large_drawings or (len(drawings) >= 8 and union.get_area() / area >= policy['large_visual_area_fraction'])
            text_path = folder / 'pages' / f'page_{num:03}_native.txt'
            textfile(text_path, native)
            pages.append({'page': num, 'native_text_path': str(text_path), 'native_text_sha256': sha256(text_path),
                          'image_only': not usable_native_text(native), 'embedded_image_count': len(images),
                          'vector_drawing_count': len(drawings), 'large_image_count': large_images,
                          'large_drawing_evidence': bool(large_drawings), 'width_pt': page.rect.width,
                          'height_pt': page.rect.height})
        dpi = policy['image_only_inventory_dpi'] if sum(p['image_only'] for p in pages) > len(pages) / 2 else policy['inventory_dpi']
        for num, page in enumerate(doc, 1):
            checkpoint()
            target = allowed(folder / 'pages' / f'page_{num:03}_inventory.jpg')
            target.parent.mkdir(parents=True, exist_ok=True)
            page.get_pixmap(dpi=dpi, alpha=False, colorspace=fitz.csRGB).save(str(target), jpg_quality=policy['inventory_jpeg_quality'])
            pages[num - 1]['inventory_image'] = image_record(target, page=num, dpi=dpi, kind='inventory_full_page')
    packet = {'paper_id': paper['paper_id'], 'pdf_path': paper['pdf_path'], 'pdf_sha256': paper['pdf_sha256'],
              'pages': pages, 'caption_candidates': captions,
              'methods': methods_excerpt(texts, policy['inventory_methods_chars']),
              'offline_figure_evidence': bool(captions or any(p['large_image_count'] or p['large_drawing_evidence'] for p in pages)),
              'render_seconds': time.monotonic() - start, 'inventory_dpi': dpi,
              'inventory_image_bytes': sum(p['inventory_image']['bytes'] for p in pages), **FLAGS}
    write(folder / 'packet.json', packet)
    return packet

def figure_images(packet, figure, folder, policy, checkpoint=lambda: None):
    images, flags = [], []
    with PDF_LOCK, fitz.open(packet['pdf_path']) as doc:
        regions = {r['page']: r['bbox_normalized'] for r in figure['page_regions']}
        for num in figure['pages']:
            checkpoint()
            page = doc[num - 1]
            full = allowed(Path(folder) / f'page_{num:03}_full.png')
            full.parent.mkdir(parents=True, exist_ok=True)
            page.get_pixmap(dpi=policy['extract_page_dpi'], alpha=False, colorspace=fitz.csRGB).save(full)
            images.append(image_record(full, page=num, dpi=policy['extract_page_dpi'], kind='extraction_full_page'))
            box = regions.get(num)
            valid = isinstance(box, list) and len(box) == 4 and all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in box)
            valid = valid and box[0] < box[2] and box[1] < box[3]
            if not valid:
                flags.append({'page': num, 'flag': 'crop_fallback_full_page'})
                continue
            rect = page.rect
            px, py = max(36, .06 * rect.width), max(36, .06 * rect.height)
            crop_rect = fitz.Rect(rect.x0 + box[0] * rect.width - px, rect.y0 + box[1] * rect.height - py,
                                  rect.x0 + box[2] * rect.width + px, rect.y0 + box[3] * rect.height + py) & rect
            crop = allowed(Path(folder) / f'page_{num:03}_crop.png')
            page.get_pixmap(dpi=policy['extract_crop_dpi'], clip=crop_rect, alpha=False, colorspace=fitz.csRGB).save(crop)
            images.append(image_record(crop, page=num, dpi=policy['extract_crop_dpi'], kind='extraction_crop', bbox_points=list(crop_rect)))
    return images, flags
