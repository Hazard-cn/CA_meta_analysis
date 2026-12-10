"""Read-only adapter over the existing native/body/VL/figure archive. Never OCRs tables."""
from pathlib import Path
from collections import Counter
import re,time
import fitz
from bs4 import BeautifulSoup
from common import *
from region_text import repair_table_regions

def resolve_asset(base,path):
    name=str(path).replace('\\','/').split('/')[-1]
    matches=sorted(base.rglob(name),key=lambda p:(len(p.parts),str(p))) if name else []
    return matches[0] if matches else None
def table_file(base,tid):
    candidates=[base/'regions'/tid/'v190/candidate.html',base/tid/'candidate_table.html',base/'original_output'/tid/'candidate_table.html',base/'original_output/tables'/tid/'candidate_table.html']
    return next((p for p in candidates if p.exists()),None)
def table_guard(html,native,folder):
    soup=BeautifulSoup(html,'html.parser');widths=[];years=[]
    for row in soup.find_all('tr'):
        widths.append(sum(int(c.get('colspan',1)) for c in row.find_all(['td','th'],recursive=False)))
        years.append(len(re.findall(r'\b(?:19|20)\d{2}\b',row.get_text(' '))))
    flags=[]
    if len(set(widths))>2:flags.append('variable_row_width_check_rowspan_and_missing_cells')
    if years and max(years)>0 and len(set(widths[:min(3,len(widths))]))>1:flags.append('year_header_expansion_requires_alignment_check')
    numbers=lambda x:set(re.findall(r'(?<!\w)[+-]?\d+(?:\.\d+)?',x))
    nums=numbers(soup.get_text(' '));nnums=numbers(native)
    if len(nums)>8 and len(nnums)>8 and len(nums-nnums)/len(nums)>.35:flags.append('ocr_native_numeric_disagreement_check_original_table')
    for p in [folder/'table_shape_guard.json',folder/'diagnostics.json']:
        if p.exists():
            data=read(p);text=packed(data).lower()
            if any(x in text for x in ['left_shift','header_expansion','missing_cell','review_required":true']):flags.append('archived_vl_boundary_warning')
    return sorted(set(flags))

def prepare_one(r):
    start=time.monotonic();pid=r['paper_id'];out=OUT/'papers'/pid;out.mkdir(parents=True,exist_ok=True)
    if (out/'source_bundle.json').exists():
        bundle = read(out/'source_bundle.json')
        repair_table_regions(bundle)
        return bundle
    assert sha256(r['pdf_path'])==r['pdf_sha256']
    folder=ARCHIVE/'papers'/pid
    if not folder.exists():raise RuntimeError('Missing archive: use bounded v1.9.0-dev supplement, never a replacement OCR engine')
    archive_pdf=folder/'source.pdf';assert sha256(archive_pdf)==r['pdf_sha256']
    native_packet=folder/'native_text/source_packet.json'
    native=read(native_packet);base=folder/'figures_tables'
    target_paths=sorted(base.rglob('targets.json'),key=lambda p:(len(p.parts),str(p)));assert target_paths
    targets=read(target_paths[0]);equivalence=None
    if targets['source_sha256']!=r['pdf_sha256']:
        original=next((p for p in base.rglob('*.pdf') if sha256(p)==targets['source_sha256']),None)
        if original is None:raise ValueError('Archive source hash mismatch with no verifiable original PDF')
        with fitz.open(r['pdf_path']) as current,fitz.open(original) as old:
            if len(current)!=len(old):raise ValueError('Archive/current PDF page count differs')
            checks=[]
            for a,b in zip(current,old):
                same=a.rect==b.rect and a.get_text()==b.get_text() and hashlib.sha256(a.get_pixmap().samples).digest()==hashlib.sha256(b.get_pixmap().samples).digest()
                checks.append(same)
            if not all(checks):raise ValueError('Archive/current PDF content differs; no automatic binding')
        equivalence={'original_pdf':str(original),'original_sha256':targets['source_sha256'],'current_sha256':r['pdf_sha256'],'all_pages_exact_text_and_72dpi_raster_equal':True,'pages_checked':len(checks)}
    sources=[];assets=[];hashes={str(archive_pdf):r['pdf_sha256'],str(native_packet):sha256(native_packet),str(target_paths[0]):sha256(target_paths[0])}
    for src in native['sources']:
        sources.append({'source_id':src['source_id'],'physical_page':src['physical_page'],'kind':src.get('kind','native_pdf_text'),'text':src['text'],'artifact_path':str(folder/'native_text/source_packet.json'),'text_quality':src.get('text_quality'),'text_usable':src.get('text_usable',True)})
    fallback_archived_body(sources,folder,r['pdf_sha256'],hashes)
    with fitz.open(r['pdf_path']) as doc:
        for t in targets.get('targets',[])+targets.get('figures',[]):
            kind=t.get('kind','table');tid=t['id'];page=t['pdf_page'];box=t.get('source_bbox_points');crop=resolve_asset(base,t.get('crop_file',''))
            if not crop:crop=resolve_asset(base,t.get('raw_crop_file',''))
            if not crop and (base/'regions'/tid/'source.png').exists():crop=base/'regions'/tid/'source.png'
            page_text=next((x['text'] for x in sources if x['physical_page']==page),'')
            near=t.get('native_region_text') or (doc[page-1].get_textbox(fitz.Rect(box)) if box else '')
            asset={'region_id':tid,'kind':kind,'physical_page':page,'source_bbox_points':box,'context_bbox_points':t.get('context_bbox_points'),'crop_path':str(crop) if crop else None,'native_region_text':near,'orientation':t.get('orientation',{}),'archive_flags':t.get('localization_flags',[])}
            if crop:hashes[str(crop)]=sha256(crop);asset['crop_sha256']=hashes[str(crop)]
            if kind=='table':
                htmlfile=table_file(base,tid)
                if htmlfile:
                    html=htmlfile.read_text(encoding='utf8');asset['html_path']=str(htmlfile);asset['source_id']='table_'+tid
                    asset['validation_warnings']=table_guard(html,near,htmlfile.parent)
                    hashes[str(htmlfile)]=sha256(htmlfile)
                    sources.append({'source_id':asset['source_id'],'physical_page':page,'kind':'archived_v190_table','text':html,'artifact_path':str(htmlfile),'native_region_text':near,'warnings':asset['validation_warnings']})
                    for row_number,tr in enumerate(BeautifulSoup(html,'html.parser').find_all('tr'),1):
                        text=' | '.join(cell.get_text(' ',strip=True) for cell in tr.find_all(['td','th'],recursive=False))
                        sources.append({'source_id':asset['source_id']+f'_r{row_number:03d}','parent_source_id':asset['source_id'],'physical_page':page,'kind':'archived_v190_table_row','text':text,'artifact_path':str(htmlfile),'row_number':row_number})
                else:asset['validation_warnings']=['archived_structured_table_missing']
            assets.append(asset)
    bundle={'paper_id':pid,'pdf_path':r['pdf_path'],'pdf_sha256':r['pdf_sha256'],'sources':sources,'assets':assets,'source_gaps':native['limitations'],'artifact_hashes':hashes,'stage1_read_only_hints':{k:r['decision'].get(k) for k in ['study_design_class','study_crops','tillage_definitions','target_outcomes','rationale','evidence']},'stage2_ingress':r['stage2_ingress'],'preparation_seconds':time.monotonic()-start,'ocr_rerun':False,'source_accuracy_verified':False}
    bundle['archive_pdf_equivalence']=equivalence
    repair_table_regions(bundle)
    save(out/'source_bundle.json',bundle);return bundle

def fallback_archived_body(sources,folder,pdf_sha,hashes):
    for src in sources:
        if src.get('kind')!='native_pdf_text':continue
        text=src['text'];bad=sum(ord(c)<32 and not c.isspace() for c in text)/max(1,len(text))
        if not ((src.get('text_quality') or {}).get('document_suspect') or bad>.08):continue
        page=src['physical_page'];candidates=sorted((folder/'body_ocr').glob(f'*/page_{page:04d}/page.json'))
        if len(candidates)!=1:raise ValueError('Corrupt native page without unique archived body OCR')
        metadata=read(candidates[0]);txt=candidates[0].with_name('text.txt')
        if metadata['source_sha256']!=pdf_sha or metadata['pdf_page']!=page:raise ValueError('Archived body OCR source identity mismatch')
        if not txt.exists() or not txt.read_text(encoding='utf8').strip():raise ValueError('Empty archived body OCR')
        hashes[str(candidates[0])]=sha256(candidates[0]);hashes[str(txt)]=sha256(txt)
        src.update(kind='archived_body_ocr',text=txt.read_text(encoding='utf8'),artifact_path=str(txt),text_usable=True,source_replacement='existing_archived_body_ocr_for_corrupt_native_encoding',ocr_rerun=False)
def figure_image(bundle,asset,dpi=240):
    """Reuse crop; recrop only when source resolution/axes context require it."""
    from PIL import Image
    crop=Path(asset['crop_path']) if asset.get('crop_path') else None
    if crop and crop.exists():
        with Image.open(crop) as im:w,h=im.size
        if min(w,h)>=500 and not asset.get('archive_flags'):return crop,'archived_crop'
    box=asset.get('context_bbox_points') or asset.get('source_bbox_points')
    if not box:raise ValueError('No bound region; do not send full PDF/page speculatively')
    dest=OUT/'papers'/bundle['paper_id']/'figure_crops'/f"{asset['region_id']}_{dpi}.png";dest.parent.mkdir(exist_ok=True)
    if not dest.exists():
        with fitz.open(bundle['pdf_path']) as doc:doc[asset['physical_page']-1].get_pixmap(matrix=fitz.Matrix(dpi/72,dpi/72),clip=fitz.Rect(box),alpha=False).save(dest)
    return dest,'bounded_high_resolution_recrop'
