"""Rebind an interior panel only after independent source-glyph agreement.

No body values are supplied or changed. A trailing empty padding column may
be removed only when every dense row has it and all nonempty cells match the
visible source. Ambiguous panels remain unchanged.
"""
import copy,re
from statistics import median
from bs4 import BeautifulSoup
from audit import canonical
from geometry import collect_glyphs,make_rows,is_value


def _cells(row):return row.find_all(['td','th'],recursive=False)
def _texts(cells):return [canonical(c.decode_contents()) for c in cells]


def repair_panel_headers(raw,page,bbox,rotation=0):
 evidence={'method':'independent_interior_panel_source_anchors','applied':False,
           'source_accuracy_verified':False,'analysis_ready':False,'abstentions':[]}
 soup=BeautifulSoup(raw,'html.parser');tables=soup.find_all('table')
 if len(tables)!=1:return raw,[],evidence
 table=tables[0];trs=table.find_all('tr');possible=[]
 for i,tr in enumerate(trs):
  cs=_cells(tr)
  if i and len(cs)>=3 and int(cs[0].get('rowspan',1))==2 and all(int(c.get('colspan',1))>=2 for c in cs[1:]):
   possible.append(i)
 if len(possible)!=1:return raw,[],evidence
 start=possible[0]
 if start+5>=len(trs):return raw,[],evidence
 parent=_cells(trs[start]);old_spans=[int(c['colspan']) for c in parent[1:]]
 child=_cells(trs[start+1]);names=_texts(child);n=len(names)
 while n and not names[n-1]:n-=1
 pad=len(names)-n
 if not 1<=pad<=2 or n<4 or sum(old_spans)!=len(names):return raw,[],evidence
 if any(int(c.get('colspan',1))!=1 or int(c.get('rowspan',1))!=1 for c in child):return raw,[],evidence
 dense=[];grouped=[]
 for ri in range(start+2,len(trs)):
  cells=_cells(trs[ri]);text=_texts(cells)
  if len(cells)==1+n+pad and all(int(c.get('colspan',1))==int(c.get('rowspan',1))==1 for c in cells):
   if any(text[-pad:]) or not text[0] or not all(is_value(x) for x in text[1:1+n]):
    evidence['abstentions'].append('interior_body_not_dense_or_padding_nonempty');return raw,[],evidence
   dense.append((ri,cells,text[:1+n]))
  elif len(cells)==len(parent) and int(cells[0].get('colspan',1))==1 and [int(c.get('colspan',1)) for c in cells[1:]]==old_spans and all(int(c.get('rowspan',1))==1 for c in cells):
   grouped.append((ri,cells,text))
  else:
   evidence['abstentions'].append('unsupported_interior_panel_row');return raw,[],evidence
 if len(dense)<3:return raw,[],evidence
 chars,width,height,hidden=collect_glyphs(page,bbox,rotation)
 if not chars or any(c['c']=='\ufffd' or ord(c['c'])<32 for c in chars):return raw,[],evidence
 rows,unbound=make_rows(chars)
 if unbound:return raw,[],evidence
 font=median(c['size'] for c in chars);group_names=_texts(parent[1:]);source_parent=[]
 for si,row in enumerate(rows):
  tokens=row['tokens'];found=[]
  for name in group_names:
   options=[t for t in tokens if canonical(t['html'])==name]
   if len(options)!=1:break
   found.append(options[0])
  if len(found)==len(group_names) and [t['x0'] for t in found]==sorted(t['x0'] for t in found):source_parent.append((si,found))
 if len(source_parent)!=1:
  evidence['abstentions'].append('parent_header_source_not_unique');return raw,[],evidence
 pi,parent_tokens=source_parent[0];bindings=[]
 def find_source(expected):
  matches=[]
  for si,row in enumerate(rows[pi+1:],pi+1):
   ts=row['tokens'];texts=[canonical(t['html']) for t in ts]
   if texts[:len(expected)]!=expected:continue
   # A rotated running header at the right margin may accompany the row.
   # It cannot become a table cell or authorize a correction.
   if len(ts)>len(expected) and ts[len(expected)]['x0']-ts[len(expected)-1]['x1']<font:continue
   matches.append((si,ts[:len(expected)]))
  return matches
 for ri,cells,expected in dense:
  matches=find_source(expected)
  if len(matches)!=1:
   evidence['abstentions'].append('body_row_source_identity_not_unique');return raw,[],evidence
  bindings.append((ri,*matches[0]))
 if [b[1] for b in bindings]!=sorted(set(b[1] for b in bindings)):
  evidence['abstentions'].append('body_order_conflict');return raw,[],evidence
 # Treatment rows, preceding CV/LSD rows, determine the column anchors.
 anchors=[median(b[2][j+1]['x0'] for b in bindings[:3]) for j in range(n)]
 if any(max(b[2][j+1]['x0'] for b in bindings[:3])-min(b[2][j+1]['x0'] for b in bindings[:3])>font for j in range(n)):
  return raw,[],evidence
 starts=[]
 for token in parent_tokens:
  choices=[j for j,x in enumerate(anchors) if abs(x-token['x0'])<=font*.8]
  if len(choices)!=1:return raw,[],evidence
  starts.append(choices[0])
 if starts!=sorted(set(starts)) or starts[0]!=0:return raw,[],evidence
 spans=[b-a for a,b in zip(starts,starts[1:]+[n])]
 if min(spans)<2 or spans==old_spans:return raw,[],evidence
 edges=[x-font*.8 for x in anchors]+[max(b[2][-1]['x1'] for b in bindings[:3])+font]
 native_child=[]
 for ci in range(n):
  text=''
  for row in rows[pi+1:bindings[0][1]]:
   cs=[c for c in row['chars'] if edges[ci]<=c['x0'] and c['x1']<=edges[ci+1]]
   text+=''.join(c['c'] for c in sorted(cs,key=lambda c:c['x0']))
  native_child.append(canonical(text))
 if native_child!=names[:n]:
  evidence['abstentions'].append('child_header_literal_or_column_binding_conflict');return raw,[],evidence
 footer_bindings=[]
 for ri,cells,expected in grouped:
  nonempty=[x for x in expected if x];matches=find_source(nonempty)
  if len(matches)!=1:return raw,[],evidence
  si,ts=matches[0];source_index=1
  for gi,value in enumerate(expected[1:]):
   if not value:continue
   if abs(ts[source_index]['x0']-parent_tokens[gi]['x0'])>font:return raw,[],evidence
   source_index+=1
  footer_bindings.append({'ocr_row':ri,'source_row':si})
 # Rebuild only this panel; keep its original text and separate its width
 # from the previous panel instead of carrying a spurious padding column.
 prefix=soup.new_tag('table',attrs=dict(table.attrs));lower=soup.new_tag('table',attrs=dict(table.attrs))
 for tr in trs[:start]:prefix.append(copy.deepcopy(tr))
 for ri,tr in enumerate(trs[start:],start):
  new=copy.deepcopy(tr);cs=_cells(new)
  if ri==start or any(g[0]==ri for g in grouped):
   for c,span in zip(cs[1:],spans):c['colspan']=str(span)
  elif ri==start+1 or any(d[0]==ri for d in dense):
   for c in cs[-pad:]:c.decompose()
  lower.append(new)
 table.replace_with(prefix);prefix.insert_after(lower)
 changes=[{'change_kind':'source_bound_interior_panel_header_rebinding','panel_start_row':start,
           'old_group_spans':old_spans,'new_group_spans':spans,'removed_trailing_empty_columns':pad,
           'body_values_changed':False,'split_panel_to_preserve_independent_width':True}]
 evidence.update(applied=True,parent_labels=group_names,child_labels=names[:n],group_spans=spans,
      source_parent_row=pi,parent_glyph_bboxes=[[c['pdf_bbox'] for c in t['chars']] for t in parent_tokens],
      body_bindings=[{'ocr_row':b[0],'source_row':b[1]} for b in bindings],footer_bindings=footer_bindings,
      body_cells_source_matched=len(dense)*n)
 return str(soup),changes,evidence
