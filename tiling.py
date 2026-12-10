"""Pixel-preserving automatic tiling from inferred geometry and whitespace."""
from pathlib import Path
import math
from PIL import Image,ImageDraw
from audit import parse,render,canonical

def make_tiles(image,g,destination,max_columns=6,max_rows=22,max_tiles=8):
    if not g['geometry_reliable']:return [],'geometry_unresolved'
    dest=Path(destination);dest.mkdir(exist_ok=True)
    im=Image.open(image).convert('RGB');sx=im.width/g['width'];sy=im.height/g['height']
    section_rows={c['row'] for c in g['cells'] if c['column']==0 and c['colspan']==g['columns'] and c['text']}
    # A vertical cut must not cross any glyph or spanning header. Find a real
    # whitespace corridor around the inferred boundary; otherwise abstain.
    boundaries={0:0,g['columns']:im.width}
    for k in range(1,g['columns']):
        if any(c['column']<k<c['column']+c['colspan'] and c['text'] for c in g['cells'] if c['row']<min(g['body_rows']) and c['row'] not in section_rows):continue
        left=[c['glyph_bbox'][2] for c in g['cells'] if c['glyph_bbox'] and c['column']<k and c['column']+c['colspan']<=k]
        right=[c['glyph_bbox'][0] for c in g['cells'] if c['glyph_bbox'] and c['column']>=k]
        if not left or not right:continue
        lo,hi=max(left),min(right)
        if hi-lo>=3:boundaries[k]=round((lo+hi)/2*sx)
    cuts=[0];k=0
    while k<g['columns']:
        choices=[j for j in boundaries if k<j<=k+max_columns]
        if not choices:choices=[j for j in boundaries if j>k]
        j=max(choices) if any(k<j<=k+max_columns for j in choices) else min(choices)
        cuts.append(j);k=j
    # If no safe repeated stub boundary exists, split rows only.
    stub_end=next((j for j in sorted(boundaries) if j>0 and j<g['columns']),None)
    if len(cuts)>2 and (stub_end is None or stub_end>3):cuts=[0,g['columns']]
    first_body=min(g['body_rows']);headers=list(range(first_body));rowgroups=[]
    # Repeated non-stub headings indicate a new panel. Detect them by content
    # and position, not by a paper name, page or manually supplied split row.
    def headings(row):return {c['column']:canonical(c['html']) for c in g['cells'] if c['row']==row and c['column']>0 and c['text']}
    initial=[headings(r) for r in headers];panel_starts=[0]
    for r in range(first_body+1,g['rows']):
        h=headings(r)
        if r not in g['body_rows'] and len(h)>=2 and any(h==v for v in initial):panel_starts.append(r)
    for a,b in zip(panel_starts,panel_starts[1:]+[g['rows']]):
        panel_body=next((r for r in g['body_rows'] if a<=r<b),b)
        local_headers=list(range(a,panel_body));start=panel_body
        while start<b:
            end=min(b,start+max_rows);rowgroups.append(local_headers+list(range(start,end)));start=end
    if len(rowgroups)*(len(cuts)-1)>max_tiles:return [],'retry_tile_budget_exceeded'
    result=[]
    for rows in rowgroups:
        for a,b in zip(cuts,cuts[1:]):
            cols=list(range(a,b));segments=[(boundaries[a],boundaries[b])]
            if a and stub_end is not None:
                cols=list(range(stub_end))+cols;segments=[(0,boundaries[stub_end])]+segments
            # Repeated header/stub pixels retain source context. No text added.
            rowsegments=[]
            for ri in rows:
                y0=round(g['y_edges'][ri]*sy);y1=round(g['y_edges'][ri+1]*sy)
                rowsegments.append((y0,y1))
            w=sum(x1-x0 for x0,x1 in segments);h=sum(y1-y0 for y0,y1 in rowsegments)
            tile=Image.new('RGB',(w+16,h+16),'white');yy=8
            for ri,(y0,y1) in zip(rows,rowsegments):
                xx=8
                if ri in section_rows:
                    label_end=max(c['glyph_bbox'][2] for c in g['cells'] if c['row']==ri and c['glyph_bbox'])*sx
                    if label_end>w:return [],'section_label_exceeds_tile_width'
                    tile.paste(im.crop((0,y0,w,y1)),(8,yy))
                else:
                    for x0,x1 in segments:tile.paste(im.crop((x0,y0,x1,y1)),(xx,yy));xx+=x1-x0
                yy+=y1-y0
            # Faint guide rules are inserted only in glyph-free gaps. They
            # clarify existing boundaries without writing labels or values.
            draw=ImageDraw.Draw(tile);yy=8
            for ri,(y0,y1) in zip(rows,rowsegments):
                yy+=y1-y0
                boundary=g['y_edges'][ri+1]
                clear=not any(c['glyph_bbox'] and c['glyph_bbox'][1]<boundary<c['glyph_bbox'][3] for c in g['cells'])
                if clear:draw.line((4,yy,w+12,yy),fill=(170,170,170),width=1)
            path=dest/f'tile_{len(result)+1:02d}.png';tile.save(path)
            result.append({'file':str(path),'global_rows':rows,'global_columns':cols,'expected_rows':len(rows),'expected_columns':len(cols),'pixel_segments_x':segments,'pixel_segments_y':rowsegments,'input_size':[im.width,im.height],'guides':'horizontal_only_in_glyph_free_gaps','panel_starts':panel_starts})
    return result,'automatic_visible_glyph_whitespace_tiles'

def assemble(tiles,raws,g):
    evidence={};checks=[];reference={(c['row'],c['column']):c for c in g['cells']}
    for tile,raw in zip(tiles,raws):
        try:p=parse(raw)
        except Exception:checks.append({'file':tile['file'],'valid':False});continue
        valid=[p['rows'],p['columns']]==[tile['expected_rows'],tile['expected_columns']]
        checks.append({'file':tile['file'],'valid':valid,'shape':[p['rows'],p['columns']]})
        if not valid:continue
        for (r,c),cell in p['occupied'].items():
            key=tile['global_rows'][r],tile['global_columns'][c]
            source=reference.get(key)
            if source is not None:
                if not source['body']:
                    if canonical(source['html'])==canonical(cell['html']):
                        evidence.setdefault(key,[]).append(cell['html']);continue
                    if not source['text']:
                        supported=any(not v['body'] and v['text'] and canonical(v['html'])==canonical(cell['html']) and tile['global_rows'][cell['row']]<=v['row']<=tile['global_rows'][min(len(tile['global_rows'])-1,cell['row']+cell['rowspan']-1)] for v in g['cells'])
                        if supported:evidence.setdefault(key,[]).append('');continue
                expected_cols=[x for x in tile['global_columns'] if source['column']<=x<source['column']+source['colspan']]
                actual_cols=tile['global_columns'][cell['column']:cell['column']+cell['colspan']]
                if cell['row']!=r or expected_cols!=actual_cols:continue
            evidence.setdefault(key,[]).append(cell['html'])
    cells=[];missing=[]
    for source in g['cells']:
        key=source['row'],source['column'];values=evidence.get(key,[])
        if not values or len({canonical(v) for v in values})!=1:missing.append(key);continue
        cells.append({k:source[k] for k in ['row','column','rowspan','colspan']}|{'html':values[0]})
    if missing:return None,{'tiles':checks,'unbound_or_disagreeing_cells':missing}
    return render(cells,g['rows']),{'tiles':checks,'unbound_or_disagreeing_cells':[]}
