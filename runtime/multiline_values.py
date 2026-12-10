"""Evidence-only reconstruction of vertically wrapped mean/plus-minus cells.

Uses visible PDF glyphs and repeated child-column headings. No model result,
paper identity, reference answers, arithmetic or statistical interpretation is
used to create the source candidate. Ambiguous columns cause abstention.
"""
import re,html
from collections import Counter
from statistics import median
from geometry import collect_glyphs,make_rows

NUMBER=r'[+-]?(?:\d+(?:\.\d+)?|\.\d+)'
COMPLETE=re.compile(r'^'+NUMBER+r'±'+NUMBER+r'[a-z*†‡]{0,3}$')
MEAN=re.compile(r'^'+NUMBER+r'±?$')

def reconstruct(page,bbox,rotation=0):
 chars,width,height,hidden=collect_glyphs(page,bbox,rotation)
 out={'method':'visible_glyph_multiline_numeric_cells','candidate':None,'blocks':[],
      'source_accuracy_verified':False,'analysis_ready':False,'automatic_replacement':False,'abstentions':[]}
 if sum(c['c']=='±' for c in chars)<12:return out
 rows,unbound=make_rows(chars)
 if unbound or any(c['c']=='\ufffd' or ord(c['c'])<32 for c in chars):
  out['abstentions'].append('unbound_or_invalid_source_glyphs');return out
 headers=[]
 for ri,row in enumerate(rows):
  t=row['tokens'];names=[x['text'] for x in t]
  # Repeated lowest-level labels identify physical columns; a caption or
  # paragraph cannot supply these anchors.
  if len(t)>=4 and all(re.fullmatch(r'[A-Za-z][A-Za-z ._-]{0,25}',x) for x in names) and 1<len(set(names))<=len(names)/2:
   headers.append((ri,row))
 if len(headers)!=1:
  out['abstentions'].append('non_unique_repeated_child_header');return out
 hi,head=headers[0];centres=[(t['x0']+t['x1'])/2 for t in head['tokens']];n=len(centres)
 gaps=[b-a for a,b in zip(centres,centres[1:])];font=median(c['size'] for c in head['chars'])
 if min(gaps)<font*2 or max(gaps)>min(gaps)*2:
  out['abstentions'].append('irregular_child_header_spacing');return out
 edges=[centres[0]-gaps[0]/2]+[(a+b)/2 for a,b in zip(centres,centres[1:])]+[min(width,centres[-1]+gaps[-1]/2)]
 prior=rows[hi-1] if hi else None
 left_headers=[t for t in prior['tokens'] if t['x1']<edges[0]] if prior else []
 if not 1<=len(left_headers)<=3:
  out['abstentions'].append('left_label_columns_unresolved');return out
 left_centres=[(t['x0']+t['x1'])/2 for t in left_headers]
 left_edges=[0]+[(a+b)/2 for a,b in zip(left_centres,left_centres[1:])]+[edges[0]]
 def partition(row, bounds):
  groups=[[] for _ in range(len(bounds)-1)]
  for c in row['chars']:
   x=(c['x0']+c['x1'])/2
   for j in range(len(groups)):
    if bounds[j]<=x<bounds[j+1]:groups[j].append(c);break
  return groups
 def textline(cs):return ''.join(c['c'] for c in sorted(cs,key=lambda c:c['x0'])).replace('−','-')
 starts=[]
 for ri in range(hi+1,len(rows)):
  groups=partition(rows[ri],edges);v=[textline(cs) for cs in groups]
  if all(MEAN.fullmatch(x or '?') for x in v):starts.append(ri)
 if len(starts)<3:
  out['abstentions'].append('fewer_than_three_dense_mean_rows');return out
 for bi,start in enumerate(starts):
  stop=starts[bi+1] if bi+1<len(starts) else min(len(rows),start+5)
  # Trailing prose/ANOVA cannot be appended to the last numeric block.
  used=[]
  for ri in range(start,stop):
   data=[textline(cs) for cs in partition(rows[ri],edges)]
   if ri>start and any(re.search(r'[A-Za-z]',x) for x in data):break
   if ri>start and not any(data):break
   used.append(ri)
  if not 2<=len(used)<=4:
   out['abstentions'].append('unsupported_number_of_physical_lines');return out
  glyphs=[[] for _ in range(n)];labels=[[] for _ in left_headers]
  for ri in used:
   for j,cs in enumerate(partition(rows[ri],edges)):glyphs[j].extend(cs)
   for j,cs in enumerate(partition(rows[ri],left_edges)):labels[j].extend(cs)
  def ordered_text(cs):
   byline={}
   for c in cs:byline.setdefault(round(c['origin'][1],1),[]).append(c)
   return ''.join(textline(line) for _,line in sorted(byline.items()))
  values=[ordered_text(cs) for cs in glyphs];left=[ordered_text(cs) for cs in labels]
  if not all(COMPLETE.fullmatch(v) for v in values) or not any(left):
   out['abstentions'].append({'reason':'incomplete_or_ambiguous_compound_cell','physical_rows':used,'values':values});return out
  # Each glyph must lie inside its column, not merely have its centre there.
  if any(c['x0']<edges[j]-font*.15 or c['x1']>edges[j+1]+font*.15 for j,cs in enumerate(glyphs) for c in cs):
   out['abstentions'].append('glyph_crosses_numeric_column_boundary');return out
  out['blocks'].append({'source_physical_rows':used,'labels':left,'values':values,
     'source_cells':[{'column':j,'literal':v,'pdf_glyph_bboxes':[c['pdf_bbox'] for c in glyphs[j]]} for j,v in enumerate(values)]})
 # Preserve merged left labels as spans, never fill blank numeric cells.
 rendered=[]
 for i,b in enumerate(out['blocks']):
  cells=[]
  for j,label in enumerate(b['labels']):
   if not label:
    if not any(x['labels'][j] for x in out['blocks'][:i]):
     out['abstentions'].append('unanchored_blank_left_label');return out
    continue
   span=1
   for later in out['blocks'][i+1:]:
    if later['labels'][j]:break
    span+=1
   cells.append('<td rowspan="%d">%s</td>'%(span,html.escape(label)))
  rendered.append('<tr>'+''.join(cells)+''.join('<td>'+html.escape(v)+'</td>' for v in b['values'])+'</tr>')
 out['child_headers']=[t['text'] for t in head['tokens']]
 out['left_headers']=[t['text'] for t in left_headers]
 parent_tokens=[t for t in prior['tokens'] if t['x0']>=edges[0]]
 paths=[]
 if not 2<=len(parent_tokens)<n:
  out['abstentions'].append('parent_header_groups_unresolved');return out
 # This route supports left-aligned parent headings only. Nearest centres
 # are unsafe when a short heading (pH) follows a long heading with units.
 parent_starts=[]
 for token in parent_tokens:
  matches=[i for i,t in enumerate(head['tokens']) if abs(t['x0']-token['x0'])<=font*.35]
  if len(matches)!=1:
   out['abstentions'].append('parent_header_left_anchor_ambiguous');return out
  parent_starts.append(matches[0])
 if parent_starts!=sorted(set(parent_starts)) or parent_starts[0]!=0:
  out['abstentions'].append('parent_header_noncontiguous');return out
 groups=[out['child_headers'][a:b] for a,b in zip(parent_starts,parent_starts[1:]+[n])]
 if len(groups[0])<2 or any(g!=groups[0] for g in groups):
  out['abstentions'].append('parent_groups_do_not_repeat_same_child_sequence');return out
 assigned=[j for j,(a,b) in enumerate(zip(parent_starts,parent_starts[1:]+[n])) for _ in range(a,b)]
 for i,t in enumerate(head['tokens']):paths.append([parent_tokens[assigned[i]]['html'],t['html']])
 out['column_paths']=paths
 out['header_evidence']=[{'text':t['text'],'pdf_glyph_bboxes':[c['pdf_bbox'] for c in t['chars']]} for row in rows[:hi+1] for t in row['tokens']]
 out['body_html']=''.join(rendered)
 out['candidate']='<table><tr>'+''.join('<th>'+html.escape(t)+'</th>' for t in out['left_headers'])+''.join('<th>'+' / '.join(p)+'</th>' for p in paths)+'</tr>'+out['body_html']+'</table>'
 out['scope']='body with visible parent/child header paths; remaining source panels retained separately'
 return out

def repair_from_source(raw,evidence):
 """Replace a fragmented body only after exact mean and label binding.

 The independently reconstructed candidate must bind uniquely, monotonically
 and at the same column positions to every model mean row. Other panels and
 original headers survive unchanged. Unsupported patterns remain sidecars.
 """
 from bs4 import BeautifulSoup
 from audit import parse,canonical
 from native_recovery import _grid_widths
 result={'applied':False,'abstentions':[],'bindings':[]}
 if not evidence.get('candidate'):return raw,[],result
 try:p=parse(raw)
 except Exception:return raw,[],result
 blocks=evidence['blocks'];n=len(blocks[0]['values']);nl=len(blocks[0]['labels']);width=n+nl
 if p['columns']!=width:return raw,[],result
 def first_number(s):
  m=re.match(NUMBER,canonical(s));return m.group(0) if m else None
 means=[[v.split('±')[0] for v in b['values']] for b in blocks]
 starts=[]
 for expected in means:
  matches=[]
  for ri in range(p['rows']):
   cells=[p['occupied'].get((ri,j)) for j in range(nl,width)]
   if any(c is None or c['row']!=ri or c['column']!=j+nl or c['colspan']!=1 or c['rowspan']!=1 for j,c in enumerate(cells)):continue
   if [first_number(c['html']) for c in cells]==expected:matches.append(ri)
  if len(matches)!=1:
   result['abstentions'].append('non_unique_exact_mean_binding');return raw,[],result
  starts.append(matches[0])
 if starts!=sorted(set(starts)):
  result['abstentions'].append('nonmonotonic_mean_binding');return raw,[],result
 soup=BeautifulSoup(raw,'html.parser');trs=soup.table.find_all('tr')
 stop=next((ri for ri in range(starts[-1]+1,len(trs)) if any(int(c.get('colspan',1))==width and re.search('[A-Za-z]',c.get_text()) for c in trs[ri].find_all(['td','th'],recursive=False))),len(trs))
 if stop-starts[0]<=len(blocks):
  result['abstentions'].append('body_already_one_row_per_observation');return raw,[],result
 # Source parent/child headings and left-label titles must all occur in the
 # preserved model header. This protects against identical numerical blocks
 # under unrelated measurements.
 prefix=canonical(''.join(str(tr) for tr in trs[:starts[0]]))
 header_literals=evidence['left_headers']+[v for path in evidence['column_paths'] for v in path]
 if not all(canonical(v) in prefix for v in header_literals):
  result['abstentions'].append('source_header_vocabulary_not_preserved');return raw,[],result
 for j,path in enumerate(evidence['column_paths'],nl):
  cells=[];seen=set()
  for ri in range(starts[0]):
   c=p['occupied'].get((ri,j))
   if c and c['colspan']<width and (c['row'],c['column']) not in seen:
    cells.append(canonical(c['html']));seen.add((c['row'],c['column']))
  if not all(canonical(v) in cells for v in path):
   result['abstentions'].append('parent_child_header_column_binding_differs');return raw,[],result
 carry=['']*nl
 for i,b in enumerate(blocks):
  end=starts[i+1] if i+1<len(starts) else stop
  labels=[]
  for j in range(nl):
   seen=set();values=[]
   for ri in range(starts[i],end):
    c=p['occupied'].get((ri,j))
    if c is None or c['colspan']!=1:return raw,[],result
    identity=(c['row'],c['column'])
    if identity not in seen:values.append(canonical(c['html']));seen.add(identity)
   labels.append(''.join(values))
   if b['labels'][j]:carry[j]=canonical(b['labels'][j])
  if labels!=carry:
   result['abstentions'].append({'reason':'source_and_model_label_binding_differs','source':carry[:],'model':labels});return raw,[],result
  result['bindings'].append({'source_block':i,'ocr_rows':[starts[i],end],'labels':carry[:]})
 old=''.join(str(tr) for tr in trs[starts[0]:stop]);replacement=BeautifulSoup(evidence['body_html'],'html.parser')
 for tr in list(replacement.find_all('tr')):trs[starts[0]].insert_before(tr)
 for tr in trs[starts[0]:stop]:tr.decompose()
 if any(w!=width for w in (_grid_widths(soup.table) or [None])):
  result['abstentions'].append('global_grid_invalid_after_fold');return raw,[],result
 result['applied']=True
 change={'change_kind':'visible_native_multiline_cells_rebound','old':old,'new':evidence['body_html'],
         'reason':'exact_means_labels_headers_and_visible_vertical_glyph_positions',
         'source_blocks':blocks,'review_status':'automatic_evidence_bound_pending_visual_audit'}
 return str(soup),[change],result
