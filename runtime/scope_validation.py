"""Flag numeric merges without expanding them into repeated observations."""
import re
from run_vl_tables import cell_map


def scope_alerts(raw):
 alerts=[]
 try:tables=cell_map(raw)
 except (ValueError,TypeError):return []
 number=re.compile(r'^[+−-]?(?:\d+(?:[.·]\d+)?|[.]\d+)')
 for table in tables:
  cells=table['cells']
  for cell in cells:
   if cell['rowspan']==cell['colspan']==1:continue
   text=cell['text'].replace('$','').strip()
   if not number.match(text):continue
   labels=[c for c in cells if c['row']==cell['row'] and c['column']<cell['column'] and
           re.search('[A-Za-z]',c['text']) and not number.match(c['text'].strip())]
   if not labels:continue  # Years and other numeric headings are not body observations.
   label=' '.join(c['text'] for c in labels)
   headers=[c for c in cells if c['row']<cell['row'] and c['colspan']==1 and
            cell['column']<=c['column']<cell['column']+cell['colspan'] and
            re.fullmatch(r'[A-Za-z][A-Za-z0-9+-]{0,15}',c['text'].strip())]
   hits={c['text'].strip() for c in headers if re.search(r'(?<!\w)'+re.escape(c['text'].strip())+r'(?!\w)',label)}
   distinct={c['text'].strip() for c in headers}
   alerts.append({'kind':'numeric_merge_scope_requires_review','table_index':table['table_index'],
      'row':cell['row'],'column':cell['column'],'rowspan':cell['rowspan'],'colspan':cell['colspan'],
      'source_literal':cell['text'],'row_label':label,'anchor_only':True,'automatic_edit':False,
      'do_not_duplicate_as_observations':True,
      'possible_scope_overreach':bool(hits and distinct-hits),
      'row_label_matches_headers':sorted(hits),'other_spanned_headers':sorted(distinct-hits)})
 return alerts
