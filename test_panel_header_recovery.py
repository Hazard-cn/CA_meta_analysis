import pymupdf as fitz
from bs4 import BeautifulSoup
from panel_header_recovery import repair_panel_headers

def fixture():
 doc=fitz.open();p=doc.new_page(width=620,height=300)
 xs=[120,200,280,360,440,520]
 p.insert_text((20,40),'Treatment',fontsize=10)
 for x,t in zip(xs[::2],['Alpha','Beta','Gamma']):p.insert_text((x,40),t,fontsize=10)
 for x,t in zip(xs,['X','Y']*3):p.insert_text((x,60),t,fontsize=10)
 values=[]
 for i,label in enumerate(['RowA','RowB','RowC']):
  row=[str(i*10+j+1) for j in range(6)];values.append(row);p.insert_text((20,90+i*20),label,fontsize=10)
  for x,t in zip(xs,row):p.insert_text((x,90+i*20),t,fontsize=10)
 p.insert_text((20,160),'Summary',fontsize=10)
 for x,t in zip(xs[::2],['7','8','9']):p.insert_text((x,160),t,fontsize=10)
 raw='<table><tr><td>Previous panel</td></tr><tr><td rowspan="2">Treatment</td><td colspan="3">Alpha</td><td colspan="2">Beta</td><td colspan="2">Gamma</td></tr><tr>'+''.join('<td>'+t+'</td>' for t in ['X','Y']*3+[''])+'</tr>'
 for label,row in zip(['RowA','RowB','RowC'],values):raw+='<tr>'+''.join('<td>'+t+'</td>' for t in [label]+row+[''])+'</tr>'
 raw+='<tr><td>Summary</td><td colspan="3">7</td><td colspan="2">8</td><td colspan="2">9</td></tr></table>'
 return doc,p,raw

def test_independent_source_bound_panel_width_and_no_value_changes():
 doc,p,raw=fixture();out,changes,e=repair_panel_headers(raw,p,p.rect)
 assert e['applied'] and e['group_spans']==[2,2,2] and e['body_cells_source_matched']==18
 assert not changes[0]['body_values_changed']
 tables=BeautifulSoup(out,'html.parser').find_all('table');assert len(tables)==2
 assert [c.get('colspan') for c in tables[1].find('tr').find_all('td')[1:]]==['2','2','2']
 assert [c.get_text() for c in tables[1].find_all('tr')[2].find_all('td')]==['RowA','1','2','3','4','5','6']
 doc.close()

def test_body_disagreement_abstains():
 doc,p,raw=fixture();raw=raw.replace('<td>13</td>','<td>130</td>');out,changes,e=repair_panel_headers(raw,p,p.rect)
 assert out==raw and not changes and not e['applied'];doc.close()

def test_child_header_disagreement_abstains():
 doc,p,raw=fixture();raw=raw.replace('<td>X</td>','<td>Z</td>',1);out,changes,e=repair_panel_headers(raw,p,p.rect)
 assert out==raw and not changes;doc.close()

def test_parent_literal_conflict_abstains():
 doc,p,raw=fixture();raw=raw.replace('Beta','Other');out,changes,e=repair_panel_headers(raw,p,p.rect)
 assert out==raw and not changes;doc.close()

def test_nonempty_padding_cannot_be_removed():
 doc,p,raw=fixture();raw=raw.replace('<td></td>','<td>0</td>');out,changes,e=repair_panel_headers(raw,p,p.rect)
 assert out==raw and not changes;doc.close()

def test_footer_value_disagreement_abstains():
 doc,p,raw=fixture();raw=raw.replace('colspan="3">7','colspan="3">70');out,changes,e=repair_panel_headers(raw,p,p.rect)
 assert out==raw and not changes;doc.close()
