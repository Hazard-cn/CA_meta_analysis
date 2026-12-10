"""Conservative structural repairs from visible source geometry and OCR rows.

No document IDs or reference answers. No new numeric values are generated.
Unknown source glyphs remain unresolved; they never authorize a value edit.
"""
import re,math,copy
from audit import parse,render,canonical,body_alignment

def same_visible(source,ocr):
    a,b=canonical(source['html']),canonical(ocr)
    if not source.get('invalid_glyphs'):return a==b
    # A damaged encoded glyph can bind a row only when every other visible
    # character agrees and one OCR character occupies that exact position.
    # This does not certify the unknown character's identity.
    pieces=['[^0-9A-Za-z\\s]' if ord(c)<32 or c=='\ufffd' else re.escape(c) for c in a]
    return bool(re.fullmatch(''.join(pieces),b))

def repair_structure(raw,g):
    if not g['geometry_reliable']:return raw,[]
    try:p=parse(raw)
    except Exception:return raw,[]
    changes=[];refs={(c['row'],c['column']):c for c in g['cells']}
    # Remove only an entirely empty excess right margin. The full numeric
    # source body must already agree at its existing positions.
    if p['rows']==g['rows'] and p['columns']>g['columns']:
        width=g['columns'];extra=[c for c in p['cells'] if c['column']>=width]
        safe=bool(extra) and all(not canonical(c['html']) for c in extra)
        compared=0
        for source in g['cells']:
            if not source['body'] or source.get('invalid_glyphs'):continue
            o=p['occupied'].get((source['row'],source['column']))
            if not source['text'] and source['column']==0 and o and o['row']<source['row']:continue
            compared+=1
            safe=safe and bool(o) and same_visible(source,o['html'])
        if safe and compared>=6:
            cells=[copy.deepcopy(c) for c in p['cells'] if c['column']<width]
            for c in cells:c['colspan']=min(c['colspan'],width-c['column'])
            fixed=render(cells,p['rows']);q=parse(fixed)
            if q['columns']==width:
                changes.append({'row':-1,'column':width,'old':p['columns'],'new':width,'change_kind':'empty_excess_columns_removed','reason':'all_removed_cells_empty_and_existing_source_body_agrees','review_status':'automatic_evidence_bound_pending_visual_audit'})
                raw=fixed;p=q
    # A constant header offset is allowed only when ALL source body row
    # labels agree at their existing OCR positions. Values may then be
    # rebound as whole rows, with unique source signatures, never sorted.
    alignment=body_alignment(p,g)
    if not alignment or p['columns']!=g['columns']:return raw,changes
    offset=alignment['row_offset'];width=g['columns']
    bodyrows=[r for r in g.get('body_rows',[]) if refs.get((r,0),{}).get('text')]
    if len(bodyrows)<3:return raw,changes
    source_rows={r:[refs.get((r,c)) for c in range(1,width)] for r in bodyrows}
    if any(any(c is None or c['colspan']!=1 for c in values) for values in source_rows.values()):return raw,changes
    vectors={}
    for r in range(p['rows']):
        cs=[p['occupied'].get((r,c)) for c in range(1,width)]
        if all(c and c['row']==r and c['column']==i+1 and c['rowspan']==c['colspan']==1 for i,c in enumerate(cs)):
            vectors[r]=[c['html'] for c in cs]
    selected={}
    for r,values in source_rows.items():
        reliable=sum(bool(c['text']) and not c.get('invalid_glyphs') and bool(re.search(r'\d',c['text'])) for c in values)
        if reliable<max(3,math.ceil(len(values)*.7)):return raw,changes
        options=[(i,vector) for i,vector in vectors.items() if all(same_visible(c,v) for c,v in zip(values,vector))]
        distinct={tuple(canonical(v) for v in vector) for _,vector in options}
        if len(distinct)!=1:return raw,changes
        donor,vector=options[0]
        # A matching vector must identify exactly one source body row.
        if sum(all(same_visible(c,v) for c,v in zip(other,vector)) for other in source_rows.values())!=1:return raw,changes
        if r+offset not in vectors:return raw,changes
        selected[r]=(donor,vector)
    cells=copy.deepcopy(p['cells']);positions={(c['row'],c['column']):c for c in cells};edits=[]
    for r,(donor,vector) in selected.items():
        target=r+offset;old=vectors[target]
        if [canonical(v) for v in old]==[canonical(v) for v in vector]:continue
        for col,value in enumerate(vector,1):positions[target,col]['html']=value
        edits.append({'row':target,'source_row':r,'column':1,'old':old,'new':vector,'donor_ocr_row':donor,'change_kind':'whole_row_rebound','reason':'all_row_labels_aligned_and_unique_source_numeric_vector','review_status':'automatic_evidence_bound_pending_visual_audit'})
    if not edits:return raw,changes
    # Clear values erroneously attached to a verified full-width section
    # label only if those values were preserved in an identified body row.
    section_rows=[]
    for source in g['cells']:
        if source['body'] or source['column']!=0 or source['colspan']!=width or not source['text']:continue
        target=source['row']+offset;o=positions.get((target,0))
        if not o or canonical(o['html'])!=canonical(source['html']):continue
        old=vectors.get(target)
        if not old or not any(canonical(v) for v in old):continue
        if not any([canonical(v) for v in old]==[canonical(v) for v in vector] for _,vector in selected.values()):return raw,changes
        section_rows.append(target);o['colspan']=width
        edits.append({'row':target,'column':1,'old':old,'new':[],'change_kind':'section_values_rebound_to_body','reason':'source_section_has_no_data_and_all_values_preserved_in_verified_body_row','review_status':'automatic_evidence_bound_pending_visual_audit'})
    cells=[c for c in cells if c['row'] not in section_rows or c['column']==0]
    fixed=render(cells,p['rows']);q=parse(fixed)
    if q['columns']!=p['columns'] or q['rows']!=p['rows']:return raw,changes
    for r,values in source_rows.items():
        if not all(same_visible(c,q['occupied'].get((r+offset,col),{}).get('html','')) for col,c in enumerate(values,1)):return raw,changes
    return fixed,changes+edits
