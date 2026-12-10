"""Bounded crop padding and explicit context evidence; no inferred cell values."""
import math
import pymupdf as fitz
from PIL import Image

def bounded_crop_box(page,coordinate,dpi=200,max_expand_points=8):
    detected=fitz.Rect(*(float(v)*72/dpi for v in coordinate)) & page.rect
    box=fitz.Rect(detected);box+=(-2,-2,2,2);box &= page.rect
    limit=fitz.Rect(detected);limit+=(-max_expand_points,)*2+(max_expand_points,)*2;limit &= page.rect
    touched=[]
    for span in page.get_texttrace():
        if span['type'] not in (0,1) or span.get('opacity',0)<.9:continue
        for c in span['chars']:
            if chr(c[0]).isspace():continue
            r=fitz.Rect(c[3])*page.rotation_matrix
            if r.intersects(detected) and not box.contains(r):
                touched.append(r);box|=r
    box &= limit
    clipped=sum(not box.contains(r) for r in touched)
    return box,{'method':'bounded_visible_glyph_padding','detected_bbox_points':list(detected),
                'max_expand_points':max_expand_points,'touched_glyphs':len(touched),
                'remaining_clipped_native_glyphs':clipped,'crop_accuracy_verified':False}

def crop_table(page,coordinate,dpi,destination,identifier):
    from run_vl_tables import orientation
    rect,evidence=bounded_crop_box(page,coordinate,dpi)
    raw=destination/(identifier+'_crop_raw.png')
    page.get_pixmap(dpi=dpi,colorspace=fitz.csRGB,clip=rect,alpha=False).save(raw)
    orient=orientation(page,rect);final=destination/(identifier+'_crop.png')
    with Image.open(raw) as im:im.rotate(-orient['rotation_clockwise'],expand=True).save(final)
    context=fitz.Rect(rect);context+=(-24,-24,24,24);context &= page.rect
    return {'crop_bbox_px':[round(v*dpi/72,3) for v in rect],'source_bbox_points':list(rect),
            'raw_crop_file':str(raw),'crop_file':str(final),'orientation':orient,
            'context_bbox_points':list(context),'crop_evidence':evidence}
