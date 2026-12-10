import pymupdf as fitz
from bs4 import BeautifulSoup
from panel_tail_recovery import repair_panel_tail

def fixture(tail='0.4',shift=0):
 doc=fitz.open();p=doc.new_page(width=440,height=330);xs=[120,200,280,360]
 def put(x,y,t):p.insert_text((x,y),t,fontsize=10)
 put(10,30,'Treatment');put(120,30,'Alpha');put(280,30,'Beta')
 for x,t in zip(xs,['X','Y','X','Y']):put(x,50,t)
 raw='<table><tr><td rowspan="2">Treatment</td><td colspan="2">Alpha</td><td colspan="2">Beta</td></tr><tr>'+''.join('<td>'+x+'</td>' for x in ['X','Y','X','Y'])+'</tr>'
 for i,label in enumerate(['RowA','RowB','RowC']):
  vals=[str(10+i*4+j) for j in range(4)];put(10,80+i*20,label)
  for x,t in zip(xs,vals):put(x,80+i*20,t)
  raw+='<tr>'+''.join('<td>'+t+'</td>' for t in [label]+vals)+'</tr>'
 p.insert_text((10,170),'Source of variation',fontsize=8);put(100,170,'df')
 put(180,170,'P-value');put(340,170,'P-value')
 raw+='<tr><td>Source of variation</td><td>df</td><td>P-value</td><td></td><td>P-value</td></tr>'
 for i,label in enumerate(['FactorA','FactorB','Interaction']):
  vals=[str(i+1),'0.1','0.2','0.3',tail];put(10,200+i*20,label);put(100,200+i*20,vals[0])
  for x,t in zip(xs,vals[1:]):put(x+shift,200+i*20,t)
  raw+='<tr>'+''.join('<td>'+t+'</td>' for t in [label]+vals[:-1])+'</tr>'
 raw+='</table>';return doc,p,raw

def test_recovers_only_missing_suffix_and_separates_widths():
 doc,p,raw=fixture();out,changes,e=repair_panel_tail(raw,p,p.rect)
 assert e['applied'] and [x['source_literal'] for x in e['recovered_cells']]==['0.4']*3
 tables=BeautifulSoup(out,'html.parser').find_all('table');assert len(tables)==2
 original=BeautifulSoup(raw,'html.parser').find_all('tr')
 assert str(tables[0])=='<table>'+''.join(str(x) for x in original[:5])+'</table>'
 for old,new in zip(original[-3:],tables[1].find_all('tr')[-3:]):
  a=[x.get_text() for x in old.find_all('td')];b=[x.get_text() for x in new.find_all('td')]
  assert b==a+['0.4']
 assert not changes[0]['existing_values_overwritten'];doc.close()

def test_existing_value_conflict_does_not_repair():
 doc,p,raw=fixture();raw=raw.replace('<td>0.2</td>','<td>0.9</td>',1)
 out,c,e=repair_panel_tail(raw,p,p.rect);assert out==raw and not c;doc.close()

def test_source_column_shift_does_not_authorize_binding():
 doc,p,raw=fixture(shift=16);out,c,e=repair_panel_tail(raw,p,p.rect)
 assert out==raw and not c;doc.close()

def test_probability_outside_range_is_not_recovered():
 doc,p,raw=fixture(tail='4.0');out,c,e=repair_panel_tail(raw,p,p.rect)
 assert out==raw and not c;doc.close()

def test_child_header_conflict_abstains():
 doc,p,raw=fixture();raw=raw.replace('<td>X</td>','<td>Z</td>',1)
 out,c,e=repair_panel_tail(raw,p,p.rect);assert out==raw and not c;doc.close()

def test_upper_body_conflict_abstains():
 doc,p,raw=fixture();raw=raw.replace('<td>11</td>','<td>110</td>')
 out,c,e=repair_panel_tail(raw,p,p.rect);assert out==raw and not c;doc.close()

def test_source_repeated_footer_abstains():
 doc,p,raw=fixture()
 for x,t in zip([10,100,120,200,280,360],['FactorA','1','0.1','0.2','0.3','0.4']):p.insert_text((x,280),t,fontsize=10)
 out,c,e=repair_panel_tail(raw,p,p.rect);assert out==raw and not c;doc.close()
