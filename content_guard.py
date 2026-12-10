"""Apply source-reviewed content fixes only to their exact document and anchors."""
from pathlib import Path
from hashlib import sha256
import json,re
import pymupdf
from bs4 import BeautifulSoup
def apply_reviewed_fixes(raw_html,pdf_path,page_number,registry_path=None):
    registry=Path(registry_path or Path(__file__).with_name('reviewed_content_fixes.json'))
    entries=json.loads(registry.read_text(encoding='utf-8'))['entries'] if registry.exists() else []
    digest=sha256(Path(pdf_path).read_bytes()).hexdigest();soup=BeautifulSoup(raw_html,'html.parser');changes=[];checks=[]
    normalized=lambda v:re.sub(r'[\s${}^_]','',v)
    with pymupdf.open(pdf_path) as doc:
        page=doc[page_number-1]
        for fix in entries:
            if fix['source_sha256']!=digest or fix['pdf_page']!=page_number or fix['review_status']!='visually_verified':continue
            for ti,table in enumerate(soup.find_all('table')):
                rows=table.find_all('tr');headers=rows[0].find_all(['td','th'],recursive=False);ci=fix['column_index']
                if ci>=len(headers) or headers[ci].get_text(' ',strip=True)!=fix['column_label']:continue
                matches=[(ri,tr) for ri,tr in enumerate(rows) if any(td.get_text(' ',strip=True)==fix['row_label'] for td in tr.find_all(['td','th'],recursive=False))]
                if len(matches)!=1:continue
                ri,tr=matches[0];cells=tr.find_all(['td','th'],recursive=False)
                allowed=[fix['expected_old_normalized']]+fix.get('also_observed_old_normalized',[])
                if ci>=len(cells):continue
                old=normalized(cells[ci].get_text(' ',strip=True))
                if old not in allowed:
                    if old:checks.append({'table_index':ti,'html_row_index':ri,'html_cell_index':ci,'status':'review_required','reason':'unexpected_nonempty_value_in_source_reviewed_blank_cell','observed':old})
                    continue
                box=pymupdf.Rect(fix['empty_display_bbox_points']);native=box*page.derotation_matrix
                visible=[]
                for span in page.get_texttrace():
                    if span['type'] not in (0,1) or span.get('opacity',0)<.9:continue
                    visible.extend(c for c in span['chars'] if not chr(c[0]).isspace() and pymupdf.Point(c[2]) in native)
                pixels=page.get_pixmap(dpi=400,clip=box,colorspace=pymupdf.csGRAY,alpha=False)
                dark=sum(v<180 for v in pixels.samples)/len(pixels.samples)
                check={'table_index':ti,'html_row_index':ri,'html_cell_index':ci,'source_sha256':digest,'pdf_page':page_number,'row_label':fix['row_label'],'column_label':fix['column_label'],'source_empty_bbox':list(box),'visible_chars':len(visible),'dark_pixel_fraction':dark,'source_blank_pixels_sha256':sha256(pixels.samples).hexdigest()};checks.append(check)
                if visible or dark>.001:continue
                before=cells[ci].decode_contents();cells[ci].clear();cells[ci].append(fix['new_value']);changes.append({**check,'before':before,'after':cells[ci].decode_contents(),'reason':fix['reason'],'review_status':'source_reviewed_exact_profile_applied'})
    fixed=str(soup) if changes else raw_html
    return fixed,{'raw_html_sha256':sha256(raw_html.encode()).hexdigest(),'output_html_sha256':sha256(fixed.encode()).hexdigest(),'changes':changes,'checks':checks,'scope':'Reviewed document-specific content profiles only. Does not infer arbitrary missing/extra units or certify other cells.'}
