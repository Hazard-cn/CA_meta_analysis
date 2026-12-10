"""Original PDF, freshly rendered pages and its own native text layer only."""
import math
from pathlib import Path
import fitz
from .util import PROVISIONAL, sha256, write, allowed, digest, textfile

PAGE_DPI = 240
INPUT_MODE = 'original_pdf_native_and_rendered_pages_only'

def usable_native_text(text):
    meaningful=sum(c.isalnum() for c in text)
    return meaningful>=20 and sum(c=='\ufffd' or (not c.isprintable() and not c.isspace()) for c in text)<=max(1,len(text)*.05)

def build_packet(paper,out):
    out=allowed(out);out.mkdir(parents=True,exist_ok=True)
    pdf=Path(paper['pdf_path']);actual=sha256(pdf)
    if actual!=paper['pdf_sha256']:raise ValueError('Original PDF identity mismatch')
    pages=[];inputs=[pdf]
    with fitz.open(pdf) as doc:
        for number,page in enumerate(doc,1):
            native=page.get_text('text')
            text=out/'pages'/f'page_{number:03}_native.txt'
            image=out/'pages'/f'page_{number:03}.png'
            textfile(text,native)
            page.get_pixmap(dpi=PAGE_DPI,alpha=False).save(image)
            pages.append({'physical_page':number,'native_text_path':str(text),'image_path':str(image),
                'native_text_present':usable_native_text(native),'native_text_sha256':sha256(text),
                'image_sha256':sha256(image),'width':page.rect.width,'height':page.rect.height,'dpi':PAGE_DPI,
                'image_only_evidence':not usable_native_text(native)})
            inputs.extend([text,image])
    packet={'paper_id':paper['paper_id'],'pdf_path':str(pdf),'pdf_sha256':actual,'pages':pages,
            'input_mode':INPUT_MODE,'source_registry_origin':'P1_model_answer_only',**PROVISIONAL}
    write(out/'packet.json',packet);inputs.append(out/'packet.json')
    return packet,inputs

def page_text(packet,page):
    return Path(packet['pages'][page-1]['native_text_path']).read_text('utf-8-sig')

def full_text(packet):
    return '\n'.join(f"[PHYSICAL PAGE {p['physical_page']}]\n{page_text(packet,p['physical_page'])}" for p in packet['pages'])

def source_pages(source):
    return [r['physical_page'] for r in source['page_regions']]

def validate_packet_input(packet):
    if packet.get('input_mode')!=INPUT_MODE or packet.get('source_registry_origin')!='P1_model_answer_only' or 'regions' in packet:
        raise ValueError('Old or non-PDF-only packet forbidden')
    if not packet.get('pages') or any(p.get('dpi')!=PAGE_DPI or 'body_ocr_path' in p for p in packet['pages']):
        raise ValueError('Invalid original-PDF page contract')

def validate_source_pages(packet,source):
    pages=source_pages(source)
    if not pages or pages!=sorted(set(pages)) or pages[0]!=source['physical_page']:
        raise ValueError('Source page span must be sorted, unique and start at physical_page')
    if any(not 1<=p<=len(packet['pages']) for p in pages):raise ValueError('Source page outside original PDF')

def prepare_source_views(packet,source,folder):
    """Only P1-returned boxes can make crops; every crop retains full-page context.

    Padding is at least 36 PDF points and 8% of the page dimension. Invalid,
    edge-touching, incomplete or text-clipping boxes fall back to full page.
    Keeping the original full page alongside a safe crop also covers a model
    that omitted an entire caption/footnote outside its proposed box.
    """
    validate_source_pages(packet,source);views=[]
    with fitz.open(packet['pdf_path']) as doc:
        for region in source['page_regions']:
            number=region['physical_page'];p=packet['pages'][number-1];page=doc[number-1]
            view={'physical_page':number,'image_path':p['image_path'],'image_sha256':p.get('image_sha256') or sha256(p['image_path']),
                'full_page_path':p['image_path'],'full_page_fallback':True,'fallback_reason':'no_model_box',
                'dpi':PAGE_DPI,'image_only_evidence':not p['native_text_present'],'bbox_points':None}
            box=region['bbox_normalized']
            view.update(source_scope_checked=False,native_text_scope='page_fallback',
                        native_scope_reason='no_model_box',native_text=page_text(packet,number) if p['native_text_present'] else '')
            if box is not None:
                valid=len(box)==4 and all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) and 0<=v<=1 for v in box)
                valid=valid and box[0]<box[2] and box[1]<box[3]
                if valid:
                    rect=page.rect
                    raw=fitz.Rect(box[0]*rect.width,box[1]*rect.height,box[2]*rect.width,box[3]*rect.height)
                    # Availability is evaluated in the unpadded model region,
                    # even when rendering falls back to full-page context.
                    # Native word geometry is unrotated; the model box is in
                    # displayed-page coordinates. Never infer mode from quotes.
                    words=[w for w in page.get_text('words') if raw.intersects(fitz.Rect(w[:4])*page.rotation_matrix)]
                    native='\n'.join(' '.join(w[4] for w in words if (w[5],w[6])==line)
                                     for line in dict.fromkeys((w[5],w[6]) for w in words))
                    present=usable_native_text(native)
                    view.update(source_scope_checked=True,native_text_scope='source_region',native_scope_reason='',
                                native_text=native if present else '',image_only_evidence=not present,
                                native_region_bbox_points=list(raw),native_word_count=len(words))
                else:view['native_scope_reason']='invalid_model_box'
                reason='invalid_model_box' if not valid else 'model_box_incomplete' if not region['source_complete'] else ''
                if not reason and not p['native_text_present']:reason='image_only_box_completeness_unverified'
                if not reason:
                    rect=page.rect
                    pad_x=max(36,rect.width*.08);pad_y=max(36,rect.height*.08)
                    raw=fitz.Rect(box[0]*rect.width,box[1]*rect.height,box[2]*rect.width,box[3]*rect.height)
                    padded=fitz.Rect(raw.x0-pad_x,raw.y0-pad_y,raw.x1+pad_x,raw.y1+pad_y)
                    if not rect.contains(padded):reason='padded_box_reaches_page_edge'
                    else:
                        # Native geometry rejects a cut; it never identifies
                        # sources or creates the target registry.
                        for block in page.get_text('blocks'):
                            native_box=fitz.Rect(block[:4])*page.rotation_matrix
                            if padded.intersects(native_box) and not padded.contains(native_box):
                                reason='padded_box_cuts_native_block';break
                    if not reason:
                        path=allowed(Path(folder)/'source_views'/(digest(source['source_id'])[:16]+f'_p{number:03}.png'))
                        path.parent.mkdir(parents=True,exist_ok=True)
                        page.get_pixmap(dpi=PAGE_DPI,clip=padded,alpha=False).save(path)
                        view.update(image_path=str(path),image_sha256=sha256(path),bbox_points=list(padded),
                                    full_page_fallback=False,fallback_reason='')
                if reason:view['fallback_reason']=reason
            views.append(view)
    return views

def view_images(views):
    # Full-page context is the authoritative fallback if a model box misses a
    # complete source component with no intersecting native text block.
    return list(dict.fromkeys(path for v in views for path in (v['image_path'],v['full_page_path'])))
