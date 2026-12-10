"""Bind an archived numeric table region to its printed caption on the current PDF."""
import re
from pathlib import Path

import fitz
from field_extract.digitize import pixels
from field_extract.library import OCR, atomic, digest, read_json
from field_extract_visual.originals import image_item, text_item


def table_number(label):
    match=re.match(r"^\s*(?:table|tab\.)\s*([sA-Za-z]?\d+[A-Za-z]?|[IVXLCDM]+)\b",label or "",re.I)
    return match[1].casefold() if match else None


def caption_for(box, blocks):
    candidates=[]
    for b in blocks:
        heading=b[4].strip().split("\n")[0]
        if not table_number(heading) or len(heading)>80:continue
        caption=fitz.Rect(b[:4])
        width=min(box.x1,caption.x1)-max(box.x0,caption.x0)
        gap=box.y0-caption.y1
        if width>0.65*min(box.width,caption.width) and -10<=gap<=38:
            candidates.append((abs(gap),table_number(heading),caption))
    candidates.sort(key=lambda row:row[0])
    if not candidates or (len(candidates)>1 and candidates[1][0]-candidates[0][0]<8):
        return None
    return candidates[0][1:]


def table_region(p,source,page,folder):
    number=table_number(source.get("label"))
    if not number or page["doc"]!="main" or not p["ocr"] or source.get("continuation_keys"):
        return None
    index=OCR/"papers"/p["ocr"]/"figures_tables"/"targets.json"
    if not index.is_file():return None
    archive=read_json(index)
    if archive.get("source_sha256")!=p["sha"]:return None
    with fitz.open(p["pdf"]) as pdf:
        pg=pdf[page["page"]-1]
        if pg.rotation:return None
        blocks=pg.get_text("blocks")
        choices=[]
        for obj in archive.get("targets",[]):
            bounds=obj.get("source_bbox_points")
            if obj.get("kind")!="table" or str(obj.get("pdf_page"))!=str(page["page"]) or not bounds:continue
            box=fitz.Rect(bounds)
            if box.is_empty or box.is_infinite:continue
            found=caption_for(box,blocks)
            if found and found[0]==number:
                # The numeric detector usually omits the caption and part of the footnote.
                region=(found[1]|box)+(-3,-3,3,12)
                choices.append((region & pg.rect,obj["id"]))
        if len(choices)!=1:return None
        region,region_id=choices[0]
        raw=pixels(pdf,page["page"],region)
        out=folder/"original_crops"/(digest(raw)+".jpg")
        if not out.is_file():atomic(out,raw)
        txt=pg.get_text(clip=region,sort=True)
        info=dict(source_sha=p["sha"],physical_page=page["page"],region=region_id,box=list(region),image=str(out))
        return [text_item("Primary measurement source: this caption-bound original table crop and its native text. "
                          "Other tables on the same page do not belong to this source.\n"+txt),image_item(out)],info
