"""Recover a truncated df/p-value footer using visible, independently bound glyphs.

Only a complete single-column suffix may be supplied. Every existing footer
value and at least three complete upper rows must match the source. The two
panels retain independent widths; repeated lower headers are documented as
layout reconstruction, never new source observations.
"""
import copy,re
from statistics import median
from bs4 import BeautifulSoup
from audit import canonical
from geometry import collect_glyphs,make_rows,is_value

def _cells(tr):return tr.find_all(['td','th'],recursive=False)
def _txt(cells):return [canonical(c.decode_contents()) for c in cells]
def _unit_cells(cs):return all(int(c.get('rowspan',1))==int(c.get('colspan',1))==1 for c in cs)
def _prob(s):
 m=re.fullmatch(r'[<≤]?((?:0?\.\d+)|[01])',s)
 return bool(m) and 0<=float(m[1])<=1

def repair_panel_tail(raw,page,bbox,rotation=0):
 e={'method':'source_bound_df_footer_suffix','applied':False,'source_accuracy_verified':False,'analysis_ready':False}
 soup=BeautifulSoup(raw,'html.parser');tables=soup.find_all('table')
 if len(tables)!=1:return raw,[],e
 table=tables[0];trs=table.find_all('tr')
 if len(trs)<8:return raw,[],e
 parent=_cells(trs[0]);children=_cells(trs[1])
 if len(parent)<3 or int(parent[0].get('rowspan',1)) not in (1,2):return raw,[],e
 if any(int(c.get('colspan',1))<2 for c in parent[1:]):return raw,[],e
 spans=[int(c['colspan']) for c in parent[1:]];n=sum(spans)
 if len(children)==n+1 and not canonical(children[0].decode_contents()):children=children[1:]
 if not 4<=n<=24 or len(children)!=n or not _unit_cells(children):return raw,[],e
 names=_txt(children)
 if not all(names):return raw,[],e
 starts=[i for i,tr in enumerate(trs) if i>2 and len(_cells(tr))>2 and _txt(_cells(tr))[1]=='df']
 if len(starts)!=1:return raw,[],e
 start=starts[0];foothead=_cells(trs[start]);foottexts=_txt(foothead)
 if foottexts[0]!='Sourceofvariation' or any(x not in ('','P-value') for x in foottexts[2:]):return raw,[],e
 lower=[_cells(tr) for tr in trs[start+1:]]
 if len(lower)<3 or any(len(cs)!=n+1 or not _unit_cells(cs) for cs in lower):return raw,[],e
 expected=[_txt(cs) for cs in lower]
 if any(not a[0] or not re.fullmatch(r'\d+',a[1]) or not all(_prob(x) for x in a[2:]) for a in expected):return raw,[],e
 chars,_,_,_=collect_glyphs(page,bbox,rotation)
 if not chars or any(c['c']=='\ufffd' or ord(c['c'])<32 for c in chars):return raw,[],e
 rows,unbound=make_rows(chars)
 if unbound:return raw,[],e
 font=median(c['size'] for c in chars)
 def texts(row):return [canonical(t['html']) for t in row['tokens']]
 def matches(want,tail=0):
  return [(si,r['tokens']) for si,r in enumerate(rows) if len(r['tokens'])==len(want)+tail and texts(r)[:len(want)]==want]
 sh=matches([foottexts[0],'df']+['P-value']*len(spans))
 if len(sh)!=1:return raw,[],e
 hi,ht=sh[0]
 bound=[]
 for want in expected:
  found=[(si,ts) for si,ts in matches(want,1) if si>hi and _prob(canonical(ts[-1]['html']))]
  if len(found)!=1:return raw,[],e
  bound.append(found[0])
 if [x[0] for x in bound]!=list(range(hi+1,hi+1+len(bound))):return raw,[],e
 upper=[]
 for tr in trs[2:start]:
  cs=_cells(tr);ts=_txt(cs)
  if len(cs)!=n+1 or not _unit_cells(cs) or not all(is_value(x) for x in ts[1:]):continue
  found=[x for x in matches(ts) if x[0]<hi]
  if len(found)!=1:return raw,[],e
  upper.append(found[0])
 if len(upper)<3:return raw,[],e
 anchors=[median(t[j+1]['x0'] for _,t in upper) for j in range(n)]
 if any(abs(t[j+1]['x0']-anchors[j])>font*.8 for _,t in upper for j in range(n)):return raw,[],e
 if any(abs(t[j+2]['x0']-anchors[j])>font*.8 for _,t in bound for j in range(n)):return raw,[],e
 if any(abs(t[1]['x0']-ht[1]['x0'])>font*.8 or t[1]['x1']>=anchors[0]-font for _,t in bound):return raw,[],e
 child_source=matches(names)
 if len(child_source)!=1:return raw,[],e
 ci,cts=child_source[0]
 if ci>=upper[0][0] or any(abs(t['x0']-anchors[j])>font*.8 for j,t in enumerate(cts)):return raw,[],e
 group_names=_txt(parent[1:]);group_source=[]
 for si,row in enumerate(rows[:ci]):
  ts=row['tokens']
  if len(ts)==len(group_names)+1 and texts(row)[1:]==group_names:group_source.append((si,ts[1:]))
 if len(group_source)!=1:return raw,[],e
 offset=0
 for gi,(t,span) in enumerate(zip(group_source[0][1],spans)):
  if abs(t['x0']-anchors[offset])>font*.8:return raw,[],e
  # P-value is a shared statistic label inside the corresponding outcome group.
  if not anchors[offset]-font<=ht[gi+2]['x0']<=anchors[offset+span-1]+font:return raw,[],e
  offset+=span
 prefix=soup.new_tag('table',attrs=dict(table.attrs));footer=soup.new_tag('table',attrs=dict(table.attrs))
 for tr in trs[:start]:prefix.append(copy.deepcopy(tr))
 def cell(html,**attrs):
  c=soup.new_tag('td',attrs={k:str(v) for k,v in attrs.items()})
  for x in list(BeautifulSoup(html,'html.parser').contents):c.append(x)
  return c
 first=soup.new_tag('tr');first.append(cell(foothead[0].decode_contents(),rowspan=3));first.append(cell(foothead[1].decode_contents(),rowspan=3))
 for c in parent[1:]:first.append(copy.deepcopy(c))
 footer.append(first);second=soup.new_tag('tr')
 for c in children:second.append(copy.deepcopy(c))
 footer.append(second);third=soup.new_tag('tr')
 for span in spans:third.append(cell('P-value',colspan=span))
 footer.append(third);added=[]
 for ordinal,(cs,(si,ts)) in enumerate(zip(lower,bound)):
  new=soup.new_tag('tr')
  for c in cs:new.append(copy.deepcopy(c))
  new.append(cell(ts[-1]['html']));footer.append(new)
  added.append({'original_ocr_row':start+1+ordinal,'source_row':si,'row_label':cs[0].get_text(' ',strip=True),
                'old_value':None,'source_literal':ts[-1]['text'],'source_html':ts[-1]['html'],
                'glyph_bboxes':[c['pdf_bbox'] for c in ts[-1]['chars']]})
 table.replace_with(prefix);prefix.insert_after(footer)
 e.update(applied=True,recovered_cells=added,source_header_row=hi,source_upper_header_row=group_source[0][0],
          upper_rows_matched=len(upper),existing_footer_values_matched=len(lower)*n,
          derived_layout_only=True,body_values_overwritten=False,group_labels=group_names,child_labels=names)
 changes=[{'change_kind':'source_bound_df_footer_tail_recovery','recovered_cells':added,'existing_values_overwritten':False,
           'split_panel_to_preserve_independent_width':True,'copied_context_headers_are_layout_reconstruction':True}]
 return str(soup),changes,e
