"""Recover literal source cells only after independent geometry and row binding.

No article IDs, answer files, arithmetic correction, or model-vote rules.
Every edit is an unapproved candidate with its source glyph rectangles retained.
"""
from collections import Counter
from difflib import SequenceMatcher
from statistics import median
import copy,re
from bs4 import BeautifulSoup
from audit import canonical
from geometry import is_value,MISSING

_NUMBER=r'(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+-]?\d+)?'
_RECOVERY_LITERAL=re.compile(r'^(?:[a-z*†‡]{0,3})?[<>≤≥=~]?[+-]?'+_NUMBER+
    r'(?:(?:±|\+/-|[-–])[+-]?'+_NUMBER+r')?(?:\('+_NUMBER+r'\))?[a-z*†‡%]{0,4}$',re.I)

def _literal_safe_for_recovery(html):
    text=_key(html)
    if text.lower() in MISSING or re.fullmatch(r'(?:\*{1,4}|ns|n\.s\.)(?:[a-z])?',text,re.I):return True
    # A locator may accept compact units and dates, but a numeric correction
    # needs a stricter literal. Confusable I/l/O next to digits are abstentions,
    # never silently replaced by 1/0 or copied over a clean model value.
    if re.search(r'\d[lIOo]|[.,][lIOo]|[lIOo]\d',text):return False
    return bool(_RECOVERY_LITERAL.fullmatch(text))

def _key(text):
    return canonical(text).replace('—','-').replace('−','-')

def _source_rows(g):
    grouped={}
    for c in g.get('cells',[]):grouped.setdefault(c['row'],[]).append(c)
    width=g['columns'];out=[]
    for row in g.get('body_rows',[]):
        cells=sorted(grouped.get(row,[]),key=lambda c:c['column'])
        if len(cells)!=width or [c['column'] for c in cells]!=list(range(width)):continue
        if any(c['rowspan']!=1 or c['colspan']!=1 or c.get('invalid_glyphs') or c.get('rare_symbol_font') for c in cells):continue
        if not cells[0]['text']:continue
        values=cells[1:];nonempty=[c for c in values if c['text']]
        # Even printable character maps can be corrupt (a visible dash may
        # decode to a letter). Every source data token must be a supported
        # value/missing marker before it can authorize numeric recovery.
        if not nonempty or any(not is_value(c['text']) for c in nonempty):continue
        if len(nonempty)<max(3,.6*(width-1)):continue
        if not any(re.search(r'\d',c['text']) for c in nonempty):continue
        # Source slots are independent only when glyph centres fall inside them.
        if any(c.get('glyph_bbox') and not(c['bbox'][0] <= (c['glyph_bbox'][0]+c['glyph_bbox'][2])/2 <= c['bbox'][2]) for c in cells):continue
        out.append({'row':row,'label':_key(cells[0]['html']),'cells':cells})
    return out

def _physical_rows(table):
    out=[]
    for index,tr in enumerate(table.find_all('tr')):
        cells=tr.find_all(['td','th'],recursive=False)
        if not cells:continue
        # Spanning numeric values are not independent cells and cannot be repaired here.
        values=[];safe=True
        for cell in cells[1:]:
            span=int(cell.get('colspan',1));rs=int(cell.get('rowspan',1))
            if rs!=1 or (span!=1 and _key(cell.decode_contents())):safe=False
            values.extend([cell.decode_contents()]*span)
        out.append({'index':index,'tr':tr,'cells':cells,'label':_key(cells[0].decode_contents()),'values':values,
                    'safe':safe and int(cells[0].get('rowspan',1))==1 and int(cells[0].get('colspan',1))==1})
    return out

def _lcs(a,b):
    prev=[0]*(len(b)+1)
    for x in a:
        cur=[0]
        for j,y in enumerate(b):cur.append(prev[j]+1 if x==y else max(prev[j+1],cur[-1]))
        prev=cur
    return prev[-1]

def _grid_widths(table):
    occupied={};widths=[]
    for ri,tr in enumerate(table.find_all('tr')):
        ci=0
        for cell in tr.find_all(['td','th'],recursive=False):
            while (ri,ci) in occupied:ci+=1
            rs=int(cell.get('rowspan',1));cs=int(cell.get('colspan',1))
            if not(1<=rs<=1000 and 1<=cs<=1000):return None
            for dr in range(rs):
                for dc in range(cs):
                    if (ri+dr,ci+dc) in occupied:return None
                    occupied[ri+dr,ci+dc]=True
            ci+=cs
        slots=[c for r,c in occupied if r==ri]
        widths.append(max(slots)+1 if slots else 0)
    return widths

def recover_native_cells(raw,g):
    audit={'applied':False,'method':'visible_native_glyphs_with_monotonic_unique_row_labels','source_accuracy_verified':False,
           'analysis_ready':False,'row_bindings':[],'abstentions':[],'header_paths':[],'source_annotations':[]}
    if not g.get('body_geometry_reliable') or not g.get('native_text_usable') or g.get('invalid_glyph_count') or g.get('unbound_glyph_count'):
        audit['abstentions'].append('visible_native_geometry_not_safe');return raw,[],audit
    if g.get('body_alignment_fraction',0)<.95:
        audit['abstentions'].append('native_column_support_below_95_percent');return raw,[],audit
    soup=BeautifulSoup(raw,'html.parser');tables=soup.find_all('table')
    if len(tables)!=1:return raw,[],audit
    table=tables[0]
    ambiguous=[{'row':c['row'],'column':c['column'],'literal':c['html']} for c in g.get('cells',[])
        if c['row'] in g.get('body_rows',[]) and c['column']>0 and c.get('text') and is_value(c['text']) and not _literal_safe_for_recovery(c['html'])]
    if ambiguous:
        audit['abstentions'].append({'reason':'source_literal_unsafe_for_numeric_recovery','cells':ambiguous})
        return raw,[],audit
    source=_source_rows(g);ocr=_physical_rows(table)
    # Repeated year subheaders can be classified as dense numeric body rows.
    # They require panel-specific binding, not a global header/footer rewrite.
    year_row_ids=set()
    for ri in {c['row'] for c in g['cells']}:
        data=[c['text'] for c in g['cells'] if c['row']==ri and c['column']>0 and c['text']]
        yearlike=lambda t:bool(re.fullmatch(r'(?:19|20)\d{2}(?:\s*[-–—/]\s*(?:\d{2}|(?:19|20)\d{2}))?',t.strip()))
        if len(data)>=3 and sum(yearlike(t) for t in data)>=.8*len(data):year_row_ids.add(ri)
    if len(year_row_ids)>=2:
        audit['abstentions'].append('repeated_year_header_panels_require_separate_binding');return raw,[],audit
    sc=Counter(r['label'] for r in source);oc=Counter(r['label'] for r in ocr)
    lookup={r['label']:r for r in ocr if oc[r['label']]==1 and r['safe']}
    pairs=[(s,lookup[s['label']]) for s in source if sc[s['label']]==1 and s['label'] in lookup]
    if len(pairs)<3 or [o['index'] for s,o in pairs]!=sorted(o['index'] for s,o in pairs):
        audit['abstentions'].append('insufficient_or_nonmonotonic_unique_row_labels');return raw,[],audit
    eligible={s['row'] for s in source};first=min(s['row'] for s,o in pairs);last=max(s['row'] for s,o in pairs)
    year_rows={r['row'] for r in g.get('source_year_rows',[])}
    for ri in range(first+1,last):
        if ri in eligible:continue
        interior=[c for c in g['cells'] if c['row']==ri and c['column']>0 and c['text']]
        # A new interior heading (for example ANOVA adds a df column, or a
        # weather panel follows a soil panel) invalidates a single global grid.
        if ri in year_rows or sum(not is_value(c['text']) for c in interior)>=2:
            audit['abstentions'].append('interior_header_or_panel_changes_column_schema');return raw,[],audit
    changes=[];width=g['columns'];corrected_body=False
    for s,o in pairs:
        expected=[_key(c['html']) for c in s['cells'][1:]];actual=[_key(v) for v in o['values']]
        a=[v for v in actual if v];b=[v for v in expected if v]
        support=_lcs(a,b)/max(1,len(a),len(b));delta=abs(len(actual)-len(expected))
        audit['row_bindings'].append({'source_row':s['row'],'ocr_row':o['index'],'label':s['label'],'ordered_value_support':support})
        if actual==expected:continue
        # A single sparse-data row can be bound by its label and the surrounding
        # independently established grid, but it cannot overwrite dense new content.
        if support<.8 or delta>2:
            audit['abstentions'].append({'row':s['row'],'reason':'row_values_insufficiently_supported','support':support});continue
        mismatches=[i for i in range(max(len(actual),len(expected))) if (actual[i] if i<len(actual) else None)!=(expected[i] if i<len(expected) else None)]
        if not mismatches:continue
        old=o['values'];new=[]
        for j,c in enumerate(s['cells'][1:]):
            new.append(old[j] if j<len(old) and _key(old[j])==_key(c['html']) else c['html'])
        for cell in o['cells'][1:]:cell.decompose()
        for value in new:
            td=soup.new_tag('td')
            if value:td.append(BeautifulSoup(value,'html.parser'))
            o['tr'].append(td)
        changes.append({'row':o['index'],'source_row':s['row'],'column':1,'old':old,'new':new,
          'change_kind':'native_anchored_row_recovery','reason':'unique_row_label_monotonic_order_and_80_percent_ordered_literal_support',
          'source_cells':[{'column':c['column'],'literal':c['html'],'glyph_bbox':c.get('glyph_bbox'),'pdf_glyph_bboxes':[x['pdf_bbox'] for x in c.get('glyphs',[])]} for c in s['cells'][1:]],
          'review_status':'automatic_evidence_bound_pending_visual_audit'})
        corrected_body=True
    # Header reconstruction is deliberately limited to a structurally incomplete
    # table with several independently matched dense body rows. Already matching
    # headers remain in their original form.
    bad_width=sum(len(o['values'])!=width-1 for s,o in pairs)
    dense_pairs=[(s,o) for s,o in pairs if sum(bool(c['text']) for c in s['cells'][1:])>=.75*(width-1)]
    if corrected_body and bad_width>=2 and len(dense_pairs)>=3 and not g.get('header_review_reasons'):
        header,paths,reason=_header_paths(g,min(s['row'] for s,o in pairs))
        first=min(o['index'] for s,o in pairs);trs=table.find_all('tr');existing=' '.join(tr.get_text(' ',strip=True) for tr in trs[:first])
        # The source and OCR must describe the same header vocabulary.
        letters=lambda x:re.sub('[^a-zA-Z]+','',_key(x)).casefold()
        a=letters(existing);b=letters(' '.join(' '.join(x) for x in paths))
        aset=set(re.findall(r'[A-Za-z]{3,}',existing.lower()));bset=set(re.findall(r'[A-Za-z]{3,}',BeautifulSoup(header or '', 'html.parser').get_text(' ').lower()))
        shared=len(aset&bset)/max(1,len(aset))
        if header and shared>=.75:
            old_header=''.join(str(t) for t in trs[:first])
            new_header=BeautifulSoup(header,'html.parser').find('tr')
            trs[first].insert_before(new_header)
            for tr in trs[:first]:tr.decompose()
            changes.append({'row':0,'column':0,'old':old_header,'new':str(new_header),'change_kind':'native_header_paths_rebuilt',
                'reason':'repeated_body_width_and_visible_header_tokens','header_paths':paths,'review_status':'automatic_evidence_bound_pending_visual_audit'})
            audit['header_paths']=paths
            _footer_annotations(soup,table,g,pairs,audit,changes)
        else:audit['abstentions'].append({'reason':'header_rebuild_abstained','detail':reason,'vocabulary_support':shared})
    width_changes=[c for c in changes if c['change_kind']=='native_anchored_row_recovery' and len(c['old'])!=len(c['new'])]
    if width_changes:
        final_widths=_grid_widths(table)
        if not final_widths or any(w!=width for w in final_widths):
            audit['abstentions'].append({'reason':'global_grid_width_unsafe_after_native_recovery',
                'expected_source_width':width,'candidate_row_widths':final_widths,'rolled_back_changes':len(changes)})
            audit.update(applied=False,header_paths=[],source_annotations=[])
            return raw,[],audit
    audit['applied']=bool(changes)
    return (str(soup) if changes else raw),changes,audit

def _header_paths(g,first_data):
    width=g['columns'];rows={}
    for c in g['cells']:
        if c['row']<first_data and c['text']:rows.setdefault(c['row'],[]).append(copy.deepcopy(c))
    if len(rows)<2:return None,[],'not_multilevel_header'
    if any(len(cs)==1 and cs[0]['colspan']>=width for cs in rows.values()):
        return None,[],'full_width_caption_not_a_column_header_tier'
    tiers=[]
    for ri,cs in sorted(rows.items()):
        cs.sort(key=lambda c:c['column'])
        previous=tiers[-1] if tiers else None
        merge=[]
        # Wrapped continuations attach by their left glyph anchor, never by the
        # overly broad span inferred from a sparse continuation line.
        if previous and len(cs)<len(previous) and all(c['colspan']==1 for c in previous if c['column']>0):
            for c in cs:
                if not c.get('glyphs'):break
                font=median(x['size'] for x in c['glyphs'])
                matches=[p for p in previous if p.get('glyph_bbox') and abs(p['glyph_bbox'][0]-c['glyph_bbox'][0])<=font*.8]
                if len(matches)!=1:break
                merge.append((matches[0],c))
            if len(merge)==len(cs):
                for p,c in merge:p['html']+='<br>'+c['html'];p['text']+=' '+c['text']
                continue
        tiers.append(cs)
    if not tiers or len(tiers)>6:return None,[],'too_many_header_tiers'
    paths=[[] for _ in range(width)]
    for tier in tiers:
        for c in tier:
            for j in range(c['column'],min(width,c['column']+c['colspan'])):
                if not paths[j] or _key(paths[j][-1])!=_key(c['html']):paths[j].append(c['html'])
    if any(not paths[j] for j in range(width)):return None,[],'uncovered_header_column'
    return '<tr>'+''.join('<th>'+'<br> / '.join(p)+'</th>' for p in paths)+'</tr>',paths,'visible_header_paths'

def _footer_annotations(soup,table,g,pairs,audit,changes):
    last=max(s['row'] for s,o in pairs);tail=[c for c in g['cells'] if c['row']>last and c['text']]
    if not tail:return
    # Statistical prose after the numeric body is kept as a source note rather
    # than spread across data columns with unverified colspan.
    if not any(re.search(r'\b(?:LSD|HSD|SEM|SE|SD|CV)\b',c['text'],re.I) for c in tail):return
    lines={}
    for c in tail:
        if c.get('invalid_glyphs') or c.get('rare_symbol_font'):return
        lines.setdefault(c['row'],[]).append(c)
    # Dense SE/LSD grids retain their existing column binding. A source-note
    # representation is reserved for sparse statistical prose.
    if any(sum(bool(c['text']) and c['column']>0 for c in cs)>=max(3,.5*(g['columns']-1)) for cs in lines.values()):
        audit['abstentions'].append('dense_statistical_grid_preserves_existing_columns');return
    if any(re.search('[¼½¾]',c['text']) for c in tail):
        audit['abstentions'].append('ambiguous_fraction_glyph_in_statistical_prose');return
    notes=[]
    for ri,cs in sorted(lines.items()):
        ordered=sorted(cs,key=lambda c:c.get('glyph_bbox',[0])[0])
        for c in ordered:notes.append({'source_row':ri,'text':c['html'],'glyph_bbox':c.get('glyph_bbox'),'source_column_anchor':c['column']})
    last_label=pairs[-1][0]['label'];trs=table.find_all('tr')
    last_index=next((i for i,t in reversed(list(enumerate(trs))) if t.find(['td','th']) and _key(t.find(['td','th']).decode_contents())==last_label),None)
    if last_index is None:return
    old=''.join(str(t) for t in trs[last_index+1:])
    if not old:return
    for tr in trs[last_index+1:]:tr.decompose()
    for ri,cs in sorted(lines.items()):
        tr=soup.new_tag('tr');td=soup.new_tag('td');td['colspan']=str(g['columns']);td['data-role']='source-note'
        td.append(BeautifulSoup(' &nbsp; | &nbsp; '.join(c['html'] for c in sorted(cs,key=lambda c:c['column'])),'html.parser'));tr.append(td);table.append(tr)
    audit['source_annotations']=notes
    changes.append({'row':last_index+1,'column':0,'old':old,'new':notes,'change_kind':'statistical_footer_preserved_as_source_notes',
        'reason':'visible_statistical_text_kept_outside_numeric_body_until_semantic_binding','review_status':'automatic_evidence_bound_pending_visual_audit'})
