"""Context and localization alarms. Never silently removes or joins regions."""
from pathlib import Path
import json, hashlib


def localization_flags(item, page_rect, all_items):
    x0, y0, x1, y1 = item['source_bbox_points']
    area = max(0, x1-x0)*max(0, y1-y0)
    page_area = page_rect.width*page_rect.height
    flags = []
    if item.get('kind') == 'figure':
        flags.append('figure_semantics_and_axis_completeness_unverified')
        if sum(x.get('kind')=='figure' and x['pdf_page']==item['pdf_page'] for x in all_items)>1:
            flags.append('multiple_panels_on_page_shared_axes_or_legend_require_page_binding')
        if area/page_area < .012 and item['pdf_page'] == 1:
            flags.append('small_first_page_image_possible_publisher_decoration')
    if item.get('crop_evidence', {}).get('remaining_clipped_native_glyphs'):
        flags.append('native_glyphs_touch_crop_limit')
    for other in all_items:
        if other['id'] == item['id'] or other['pdf_page'] != item['pdf_page']:
            continue
        a, b, c, d = other['source_bbox_points']
        overlap = max(0, min(x1,c)-max(x0,a))*max(0, min(y1,d)-max(y0,b))
        denominator = min(area, max(0,c-a)*max(0,d-b))
        if denominator and overlap/denominator > .15:
            flags.append('overlap_with_'+other['id'])
    return flags


def enrich_manifest(target_path, pdf):
    import pymupdf as fitz
    p = Path(target_path); data = json.loads(p.read_text(encoding='utf-8'))
    items = data['targets']+data.get('figures', [])
    with fitz.open(pdf) as doc:
        for item in items:
            page = doc[item['pdf_page']-1]
            rect = fitz.Rect(item['source_bbox_points'])
            pad = 48 if item.get('kind') == 'figure' else 24
            context = (rect+(-pad,-pad,pad,pad)) & page.rect
            output = p.parent/('page_%02d'%item['pdf_page'])/(item['id']+'_context.png')
            page.get_pixmap(dpi=150, clip=context, colorspace=fitz.csRGB, alpha=False).save(output)
            item.update(context_file=str(output), context_bbox_points=list(context),
                        context_image_sha256=hashlib.sha256(output.read_bytes()).hexdigest(),
                        localization_flags=localization_flags(item,page.rect,items),
                        full_page_file=str(output.parent/'page.png'),
                        page_binding_key=data['source_sha256']+':'+str(item['pdf_page']),
                        context_role='separate_review_evidence_original_crop_unchanged',
                        source_accuracy_verified=False)
    tmp = p.with_suffix('.tmp'); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8'); tmp.replace(p)
