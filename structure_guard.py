"""Reviewed document-specific panel repair. No numeric text is filled or changed."""
from pathlib import Path
from hashlib import sha256
import json, re
from bs4 import BeautifulSoup

def norm(v):return re.sub(r'[\s${}^_]','',v).lower()

def apply_reviewed_structure(raw_html,pdf_path,page_number,registry_path=None):
    registry=Path(registry_path or Path(__file__).with_name('reviewed_structure_fixes.json'))
    entries=json.loads(registry.read_text(encoding='utf-8'))['entries'] if registry.exists() else []
    digest=sha256(Path(pdf_path).read_bytes()).hexdigest();soup=BeautifulSoup(raw_html,'html.parser');changes=[];checks=[]
    for fix in entries:
        if fix['source_sha256']!=digest or fix['pdf_page']!=page_number or fix['review_status']!='visually_verified':continue
        for table in list(soup.find_all('table')):
            rows=table.find_all('tr');header_indices=[]
            for i,row in enumerate(rows):
                cells=row.find_all(['td','th'],recursive=False)
                if len(cells)==4 and norm(cells[0].get_text())==norm(fix['header_label']):header_indices.append(i)
            if header_indices!=[0,10] or len(rows)!=20:continue
            upper_header=rows[0].find_all(['td','th'],recursive=False)
            if [norm(c.get_text()) for c in upper_header[1:]]!=[norm(x) for x in fix['upper_year_labels']]:continue
            if [int(c.get('colspan',1)) for c in upper_header[1:]]!=[4,4,4]:continue
            lower=rows[10:];cells_by_row=[r.find_all(['td','th'],recursive=False) for r in lower]
            labels=[norm(c[0].get_text()) for c in cells_by_row[2:]]
            if labels!=[norm(x) for x in fix['lower_row_labels']]:
                checks.append({'status':'review_required','reason':'row_labels_do_not_match_reviewed_panel'});continue
            if any(norm(cells_by_row[0][i+1].get_text())!=norm(x) for i,x in enumerate(fix['lower_year_labels'])):continue
            # Only the known extra trailing EMPTY cell may be removed. The
            # eleven real column contents are neither shifted nor replaced.
            valid=True
            for ri in range(1,8):
                target=11 if ri==1 else 12
                cells=cells_by_row[ri]
                if len(cells) not in (target,target+1):valid=False;break
                if len(cells)==target+1 and cells[-1].get_text(strip=True):valid=False;break
                if any(int(c.get('colspan',1))!=1 or int(c.get('rowspan',1))!=1 for c in cells):valid=False;break
            for ri in (0,8,9):
                if len(cells_by_row[ri])!=4:valid=False;break
                if [int(c.get('colspan',1)) for c in cells_by_row[ri][1:]] not in ([4,4,4],[3,4,4]):valid=False;break
            if not valid:
                checks.append({'status':'review_required','reason':'unexpected_nonempty_cell_or_merge_structure'});continue
            texts_before=[norm(c.get_text()) for c in table.find_all(['td','th']) if c.get_text(strip=True)]
            removed=0;span_changes=[]
            for ri in range(1,8):
                target=11 if ri==1 else 12
                if len(cells_by_row[ri])==target+1:cells_by_row[ri][-1].decompose();removed+=1
            for ri in (0,8,9):
                c=cells_by_row[ri][1];old=int(c.get('colspan',1));c['colspan']='3'
                if old!=3:span_changes.append({'lower_panel_row_index':ri,'html_cell_index':1,'before_colspan':old,'after_colspan':3})
            first=soup.new_tag('table');second=soup.new_tag('table')
            for r in rows[:10]:first.append(r.extract())
            for r in lower:second.append(r.extract())
            texts_after=[norm(c.get_text()) for t in (first,second) for c in t.find_all(['td','th']) if c.get_text(strip=True)]
            assert texts_before==texts_after,'Nonempty cell text must remain exactly unchanged'
            table.insert_before(first);table.insert_before(second);table.decompose()
            changes.append({'source_sha256':digest,'pdf_page':page_number,'action':'split_independent_panels_and_restore_reviewed_year_spans','panels':2,'lower_year_colspans':[3,4,4],'empty_trailing_cells_removed':removed,'span_changes':span_changes,'nonempty_cell_text_unchanged':True,'review_status':'source_reviewed_exact_profile_applied','reason':fix['reason']})
    fixed=str(soup) if changes else raw_html
    return fixed,{'raw_html_sha256':sha256(raw_html.encode()).hexdigest(),'output_html_sha256':sha256(fixed.encode()).hexdigest(),'changes':changes,'checks':checks,'scope':'A0333 reviewed two-panel structure only; never repairs shifted labels or supplies missing numbers; other table content remains unverified.'}
