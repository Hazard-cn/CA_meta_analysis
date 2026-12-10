"""Infer table geometry from visible PDF glyphs without document-specific rules.

The inference result is evidence, not a truth certificate. Ambiguous geometry,
broken character maps, hidden text and unsupported layouts cause abstention.
All thresholds are dimensionless multiples of the observed font size.
"""
from collections import Counter
from statistics import median
import html,math,re
import pymupdf as fitz

VERSION='1.6.0'
VALUE=re.compile(r'^(?:[a-z*†‡]{0,3})?[<>≤≥=~]?[-+−]?\d[\d.,]*(?:(?:±|\+/-|[-–])\d[\d.,]*)?(?:\([\d.,]+\))?[a-z*†‡%]{0,4}$',re.I)
STRICT_VALUE=re.compile(VALUE.pattern.replace('[a-z*†‡]','[*†‡]'),re.I)
MISSING={'ns','n.s.','nd','n.d.','udl','u.d.l.','na','n/a','n.a.','-','—','–','?'}

def plain(s):return re.sub(r'\s+','',s)
def is_value(s):
    text=plain(s)
    # A numerical literal followed by a compact unit or date is also useful
    # for locating a column; this is classification, never numeric parsing.
    measure=bool(re.fullmatch(r'[<>≤≥]?[-+−]?\d[\d.,]*[A-Za-zμµ%°][A-Za-z0-9μµ%°−+*/^().,–-]{0,60}',text))
    annotation=bool(re.fullmatch(r'(?:\*{1,4}|ns|n\.s\.)(?:[a-z])?',text,re.I))
    formula=bool(re.fullmatch(r'(?:[A-Z][a-z]?\d*){1,6}',text)) and bool(re.search(r'\d',text))
    return (bool(VALUE.fullmatch(text)) or text.lower() in MISSING or measure or annotation) and not formula

def collect_glyphs(page,bbox,clockwise=0,dpi=200):
    box=fitz.Rect(bbox);scale=dpi/72
    visible=set()
    for span in page.get_texttrace():
        if span['type'] not in (0,1) or span.get('opacity',0)<.9:continue
        for c in span['chars']:visible.add((round(c[2][0]*10),round(c[2][1]*10)))
    def pt(p):
        p=fitz.Point(p)*page.rotation_matrix;x=(p.x-box.x0)*scale;y=(p.y-box.y0)*scale
        if clockwise==90:return [box.height*scale-y,x]
        if clockwise==180:return [box.width*scale-x,box.height*scale-y]
        if clockwise==270:return [y,box.width*scale-x]
        return [x,y]
    chars=[];excluded=0
    for block in page.get_text('rawdict')['blocks']:
        for line in block.get('lines',[]):
            for span in line['spans']:
                for ch in span['chars']:
                    if ch['c'].isspace() or span['size']<1:continue
                    if not fitz.Point(ch['origin'])*page.rotation_matrix in box:continue
                    ox,oy=[round(v*10) for v in ch['origin']]
                    if not any((ox+dx,oy+dy) in visible for dx in [-1,0,1] for dy in [-1,0,1]):excluded+=1;continue
                    rect=fitz.Rect(ch['bbox']);points=[pt(v) for v in [rect.tl,rect.tr,rect.bl,rect.br]]
                    chars.append({'c':ch['c'],'x0':min(x for x,y in points),'x1':max(x for x,y in points),'y0':min(y for x,y in points),'y1':max(y for x,y in points),'origin':pt(ch['origin']),'size':span['size']*scale,'font':span['font'],'pdf_bbox':list(rect)})
    width,height=box.width*scale,box.height*scale
    if clockwise in (90,270):width,height=height,width
    return chars,width,height,excluded

def rich_text(chars):
    if not chars:return ''
    chars=sorted(chars,key=lambda c:c['x0']);base=max(c['size'] for c in chars)
    baseline=median(c['origin'][1] for c in chars if c['size']>=.9*base)
    out=[];prev=None
    for c in chars:
        if prev and c['x0']-prev['x1']>.23*base:out.append(' ')
        v=html.escape(c['c']);shift=c['origin'][1]-baseline
        if c['size']<.9*base and shift<-.10*base:v='<sup>'+v+'</sup>'
        elif c['size']<.9*base and shift>.06*base:v='<sub>'+v+'</sub>'
        out.append(v);prev=c
    return ''.join(out)

def make_rows(chars):
    """Keep established rows; recover smaller independent baseline runs.

    A long caption can dominate the global font-size mode. Smaller body text
    must not disappear solely because it did not seed the initial rows. Recover
    only multi-character runs outside every existing row's attachment band,
    largest size first, so nearby superscripts/subscripts attach to base text
    instead of becoming new rows. An isolated detached glyph stays unresolved.
    """
    if not chars:return [],0
    font=Counter(round(c['size'],1) for c in chars).most_common(1)[0][0]
    anchors=[c for c in chars if c['size']>=font*.9]
    rows=[]
    for c in sorted(anchors,key=lambda c:c['origin'][1]):
        if rows and abs(c['origin'][1]-rows[-1]['baseline'])<=font*.28:
            rows[-1]['anchors'].append(c);rows[-1]['baseline']=median(x['origin'][1] for x in rows[-1]['anchors'])
        else:rows.append({'baseline':c['origin'][1],'anchors':[c]})
    def outside_rows(c):
        return all(abs(c['origin'][1]-r['baseline'])>r.get('recovered_font',font)*.85 for r in rows)
    # Recovery uses source geometry only. No article ID, target count or OCR
    # answer is consulted, and downstream reliability checks remain unchanged.
    for size in sorted({round(c['size'],1) for c in chars if c['size']<font*.9},reverse=True):
        missing=[c for c in chars if round(c['size'],1)==size and outside_rows(c)]
        runs=[]
        for c in sorted(missing,key=lambda c:c['origin'][1]):
            if runs and abs(c['origin'][1]-runs[-1]['baseline'])<=size*.28:
                runs[-1]['anchors'].append(c)
                runs[-1]['baseline']=median(x['origin'][1] for x in runs[-1]['anchors'])
            else:runs.append({'baseline':c['origin'][1],'anchors':[c],'recovered_font':size})
        rows.extend(r for r in runs if len(r['anchors'])>=2)
    rows.sort(key=lambda r:r['baseline'])
    for row in rows:row['chars']=[]
    unbound=0
    for c in chars:
        nearest=min(rows,key=lambda r:abs(r['baseline']-c['origin'][1]))
        if abs(nearest['baseline']-c['origin'][1])>nearest.get('recovered_font',font)*.85:unbound+=1;continue
        nearest['chars'].append(c)
    for row in rows:
        row['chars'].sort(key=lambda c:c['x0']);tokens=[]
        row_font=row.get('recovered_font',font)
        for c in row['chars']:
            if tokens and c['x0']-max(x['x1'] for x in tokens[-1])<=row_font*.68:tokens[-1].append(c)
            else:tokens.append([c])
        row['tokens']=[{'x0':min(c['x0'] for c in t),'x1':max(c['x1'] for c in t),'text':''.join(c['c'] for c in t),'html':rich_text(t),'chars':t} for t in tokens]
        row['y0']=min(c['y0'] for c in row['chars']);row['y1']=max(c['y1'] for c in row['chars'])
        row['data_count']=sum(is_value(t['text']) for t in row['tokens'])
        row.pop('anchors')
        row.pop('recovered_font',None)
    return rows,unbound

def infer(page,bbox,clockwise=0,dpi=200):
    chars,width,height,hidden=collect_glyphs(page,bbox,clockwise,dpi)
    result={'version':VERSION,'width':width,'height':height,'glyph_count':len(chars),'hidden_glyphs_excluded':hidden,'geometry_reliable':False,'reasons':[],'source_bbox_points':list(bbox),'rotation_clockwise':clockwise,'dpi':dpi}
    if len(chars)<20:return {**result,'reasons':['insufficient_visible_native_text']}
    bad=sum(ord(c['c'])<32 or c['c']=='\ufffd' for c in chars)
    result['invalid_glyph_count']=bad
    rows,unbound=make_rows(chars);font=median(c['size'] for c in chars)
    def numeric_row(r):
        return r['data_count']>=2 or (2<=len(r['tokens'])<=4 and r['data_count']==1 and is_value(r['tokens'][-1]['text']) and not is_value(r['tokens'][0]['text']))
    # Join wrapped header continuations using matching x anchors, before any
    # data row. Do not join repeated headings or independently positioned rows.
    first_data=next((i for i,r in enumerate(rows) if numeric_row(r)),len(rows))
    merged=[]
    for i,row in enumerate(rows):
        prev=merged[-1] if merged else None
        matches=[]
        caption_wrap=bool(prev and i<first_data and len(prev['tokens'])==len(row['tokens'])==1 and re.match(r'^(?:Table|Tab\.?|表)\s*\d',prev['tokens'][0]['text'],re.I) and abs(prev['tokens'][0]['x0']-row['tokens'][0]['x0'])<font*.8 and Counter(c['font'] for c in prev['chars']).most_common(1)[0][0]==Counter(c['font'] for c in row['chars']).most_common(1)[0][0])
        short_labels=bool(prev and len(prev['tokens'])>=2 and all(len(t['text'])<=8 for t in prev['tokens']))
        if caption_wrap:matches=[(prev['tokens'][0],row['tokens'][0])]
        elif prev and i<first_data and not short_labels and len(row['tokens'])<len(prev['tokens'])/2:
            for token in row['tokens']:
                options=[t for t in prev['tokens'] if abs(t['x0']-token['x0'])<font*.8]
                if len(options)==1:matches.append((options[0],token))
        if matches and len(matches)==len(row['tokens']):
            for target,token in matches:
                target['text']+='\n'+token['text'];target['html']+='<br>'+token['html'];target['chars']+=token['chars'];target['x1']=max(target['x1'],token['x1'])
            prev['y1']=row['y1'];prev['chars']+=row['chars']
        else:merged.append(row)
    rows=merged
    result['unbound_glyph_count']=unbound
    # At least two numeric/missing-value cells or two explicit date cells.
    candidates=[r for r in rows if numeric_row(r) and r['data_count']/max(1,len(r['tokens']))>=.25]
    date=re.compile(r'(?:January|February|March|April|May|June|July|August|September|October|November|December)\s*\d',re.I)
    if len(candidates)<3:
        dates=[r for r in rows if sum(bool(date.search(t['text'])) for t in r['tokens'])>=2]
        if len(dates)>len(candidates):candidates=dates
    # One/two data rows can establish a small grid only with independently
    # aligned header anchors. Units are not evidence for a data row.
    if len(candidates)<3:
        numeric=[r for r in candidates if sum(bool(STRICT_VALUE.fullmatch(plain(t['text']))) for t in r['tokens'])>=2]
        accepted=[]
        for row in numeric:
            for header in rows:
                if header['baseline']>=row['baseline'] or len(header['tokens'])!=len(row['tokens']):continue
                if header['data_count']>len(header['tokens'])/2:continue
                aligned=sum(min(abs(a['x0']-b['x0']),abs(a['x1']-b['x1']))<=font*1.5 for a,b in zip(header['tokens'],row['tokens']))
                if aligned==len(row['tokens']):accepted.append(row);break
            if row not in accepted:
                # Column anchors may be distributed across multiple header tiers.
                pool=[t for h in rows if h['baseline']<row['baseline'] and h['data_count']<=len(h['tokens'])/2 for t in h['tokens']]
                used=set();matched=0
                for token in row['tokens']:
                    options=sorted((min(abs(token['x0']-h['x0']),abs(token['x1']-h['x1'])),i) for i,h in enumerate(pool) if i not in used)
                    if options and options[0][0]<=font*1.5:used.add(options[0][1]);matched+=1
                if matched==len(row['tokens']):accepted.append(row)
        if accepted:
            candidates=accepted
            result['short_table_evidence']={'data_rows':len(accepted),'independent_header_anchors':True}
        else:return {**result,'reasons':['native_layout_not_established'],'rows_evidence':compact_rows(rows)}
    counts=Counter(len(r['tokens']) for r in candidates)
    supported=[n for n,count in counts.items() if count>=max(3,math.ceil(len(candidates)*.15))]
    n=max(supported) if supported else counts.most_common(1)[0][0]
    regular=[r for r in candidates if len(r['tokens'])==n]
    if n<2 or n>60:return {**result,'reasons':['unsupported_column_count'],'rows_evidence':compact_rows(rows)}
    # Infer each column from repeated rows, not one OCR output or one exemplar.
    left=[median(r['tokens'][j]['x0'] for r in regular) for j in range(n)]
    right=[median(r['tokens'][j]['x1'] for r in regular) for j in range(n)]
    edges=[0]+[(right[j]+left[j+1])/2 for j in range(n-1)]+[width]
    if any(edges[i+1]-edges[i]<font*.7 for i in range(n)):
        return {**result,'reasons':['overlapping_or_unstable_columns'],'rows_evidence':compact_rows(rows)}
    aligned=0
    for row in candidates:
        ids=[next((i for i in range(n) if edges[i]<=(t['x0']+t['x1'])/2<edges[i+1]),-1) for t in row['tokens']]
        # Missing source cells must not collapse the grid. Sparse rows support
        # it when their visible tokens remain in distinct, ordered columns.
        ordered=ids==sorted(set(ids)) and all(0<=j<n for j in ids)
        near=all(min(abs(t['x0']-left[j]),abs(t['x1']-right[j]))<font*2.5 for t,j in zip(row['tokens'],ids) if 0<=j<n)
        if ordered and near:aligned+=1
    coherence=aligned/len(candidates)
    result.update(body_candidate_rows=len(candidates),modal_columns=n,body_alignment_fraction=coherence,header_review_reasons=[])
    if coherence<.80:result['reasons'].append('mixed_panel_or_irregular_body_geometry')
    if unbound/max(1,len(chars))>.01:result['reasons'].append('unbound_visible_glyphs')
    # Row bounds are inferred whitespace between adjacent baseline clusters.
    yedges=[0]+[(rows[i]['y1']+rows[i+1]['y0'])/2 for i in range(len(rows)-1)]+[height]
    cells=[];body_indices=[]
    font_counts=Counter(c['font'] for c in chars)
    font_alphabet={f:set(c['c'] for c in chars if c['font']==f) for f in font_counts}
    for ri,row in enumerate(rows):
        body=row in candidates
        if body:body_indices.append(ri)
        used=set()
        header_starts=[min(range(n),key=lambda j:abs(left[j]-t['x0'])) for t in row['tokens']]
        for ti,token in enumerate(row['tokens']):
            ci=header_starts[ti];ce=header_starts[ti+1]-1 if ti+1<len(header_starts) else n-1
            ce=max(ci,ce)
            if body:
                ci=next((j for j in range(n) if edges[j]<=(token['x0']+token['x1'])/2<edges[j+1]),ci);ce=ci
            if any(j in used for j in range(ci,ce+1)):
                if not body:
                    # Wrapped/merged headers are a separate validation scope.
                    # Do not certify the header or discard a reliable body grid.
                    result['header_review_reasons'].append('header_fragment_mapping_ambiguous')
                else:result['reasons'].append('two_text_runs_share_a_cell')
                continue
            used.update(range(ci,ce+1))
            rare_symbol=any(c['c'].isdigit() and font_counts[c['font']]<len(chars)*.03 and len(font_alphabet[c['font']])<=2 for c in token['chars'])
            cells.append({'row':ri,'column':ci,'colspan':ce-ci+1,'rowspan':1,'html':token['html'],'text':token['text'],'body':body,'bbox':[edges[ci],yedges[ri],edges[ce+1],yedges[ri+1]],'glyph_bbox':[token['x0'],row['y0'],token['x1'],row['y1']],'invalid_glyphs':any(ord(c['c'])<32 or c['c']=='\ufffd' for c in token['chars']),'rare_symbol_font':rare_symbol,'glyphs':token['chars']})
        # Empty locations are evidence gaps, never numeric zero or invented values.
        for ci in range(n):
            if ci not in used:cells.append({'row':ri,'column':ci,'colspan':1,'rowspan':1,'html':'','text':'','body':body,'bbox':[edges[ci],yedges[ri],edges[ci+1],yedges[ri+1]],'glyph_bbox':None,'invalid_glyphs':False,'glyphs':[]})
    years=[]
    for ri,row in enumerate(rows):
        found=[int(x) for t in row['tokens'] for x in re.findall(r'(?<!\d)(?:18|19|20)\d{2}(?!\d)',t['text'])]
        if len(found)>=3:years.append({'row':ri,'years':found})
    result.update(rows=len(rows),columns=n,x_edges=edges,y_edges=yedges,cells=sorted(cells,key=lambda c:(c['row'],c['column'])),body_rows=body_indices,source_year_rows=years,rows_evidence=compact_rows(rows))
    result['reasons']=sorted(set(result['reasons']))
    result['body_geometry_reliable']=not result['reasons']
    result['header_review_reasons']=sorted(set(result['header_review_reasons']))
    # Legacy consumers require the ENTIRE grid; partial body evidence must not
    # authorize their structural repairs or auto-pass a merged header.
    result['geometry_reliable']=not result['reasons'] and not result['header_review_reasons']
    result['native_text_usable']=bad==0 and not unbound
    return result

def compact_rows(rows):return [{'baseline':r['baseline'],'text':[t['text'] for t in r['tokens']],'data_count':r['data_count']} for r in rows]
