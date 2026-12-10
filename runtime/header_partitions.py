"""Repeated child headers expose parent-span conflicts; only clean PDF anchors permit edits.

No paper identifiers, answer lists, body values, units or statistical marks are changed.
Unsupported partitions remain explicit review candidates.
"""
import re
from statistics import median
from bs4 import BeautifulSoup
from audit import canonical,parse
from geometry import collect_glyphs,make_rows


def cells(tr):return tr.find_all(['th','td'],recursive=False)
def span(c,key):return int(c.get(key,1))
def literal(c):return canonical(c.decode_contents())


def proposal(table):
    rows=table.find_all('tr')
    if len(rows)<5:return None
    top=cells(rows[0]);child=cells(rows[1]);start=0
    while start<len(top) and span(top[start],'colspan')==1 and span(top[start],'rowspan')==2:start+=1
    if not 1<=start<=3:return None
    groups=top[start:]
    while groups and not literal(groups[-1]):groups=groups[:-1]
    if not 2<=len(groups)<=8 or any(span(c,'colspan')<2 for c in groups):return None
    if len(child)%len(groups):return None
    k=len(child)//len(groups)
    if k<2 or any(span(c,'rowspan')!=1 or not literal(c) for c in child):return None
    signature=[(literal(c),span(c,'colspan')) for c in child]
    if len(set(x[0] for x in signature[:k]))<2 or signature!=signature[:k]*len(groups):return None
    width=sum(s for _,s in signature[:k]);old=[span(c,'colspan') for c in groups]
    if sum(old)!=width*len(groups):return None
    rowspans=[span(c,'rowspan') for c in groups]
    if old==[width]*len(groups) and rowspans==[1]*len(groups):return None
    return {'groups':groups,'child':child,'rows':rows,'new_spans':[width]*len(groups),
            'old_spans':old,'old_rowspans':rowspans,'group_size':k,'stub_count':start}


def partition_alerts(raw):
    out=[]
    try:
        for ti,table in enumerate(BeautifulSoup(raw,'html.parser').find_all('table')):
            p=proposal(table)
            if p:out.append({'kind':'repeated_child_header_parent_span_conflict','table_index':ti,
                'parent_literals':[c.get_text(' ',strip=True) for c in p['groups']],
                'old_spans':p['old_spans'],'proposed_spans':p['new_spans'],
                'old_rowspans':p['old_rowspans'],'confirmed_error':False,'automatic_edit':False,
                'requires_source_header_binding':True})
    except (ValueError,TypeError):pass
    return out


def repair_repeated_headers(raw,page,bbox,rotation=0):
    evidence={'method':'repeated_children_and_independent_pdf_header_anchors','applied':False,
              'source_accuracy_verified':False,'analysis_ready':False,'abstentions':[]}
    soup=BeautifulSoup(raw,'html.parser');tables=soup.find_all('table')
    if len(tables)!=1:return raw,[],evidence
    try:p=proposal(tables[0])
    except (ValueError,TypeError):return raw,[],evidence
    if not p:return raw,[],evidence
    # Interior panels and grouped footer values need an independently bound schema.
    if any(span(c,'colspan')!=1 for tr in p['rows'][2:] for c in cells(tr)):
        evidence['abstentions'].append('body_or_footer_has_independent_merged_schema');return raw,[],evidence
    chars,_,_,_=collect_glyphs(page,bbox,rotation)
    if not chars or any(c['c']=='\ufffd' or ord(c['c'])<32 for c in chars):
        evidence['abstentions'].append('untrusted_source_encoding');return raw,[],evidence
    rows,unbound=make_rows(chars)
    if unbound:return raw,[],evidence
    names=[literal(c) for c in p['groups']]
    # Never strip units/formula pieces to manufacture a matching parent label.
    candidates=[]
    for ri,row in enumerate(rows):
        ts=row['tokens'];found=[]
        for name in names:
            matches=[t for t in ts if canonical(t['html'])==name]
            if len(matches)!=1:break
            found.append(matches[0])
        if len(found)==len(names) and [t['x0'] for t in found]==sorted(t['x0'] for t in found):candidates.append((ri,found))
    if len(candidates)!=1:
        evidence['abstentions'].append('parent_source_identity_not_unique');return raw,[],evidence
    pi,parents=candidates[0];font=median(c['size'] for c in chars)
    # Anchor every child by its first visible line; wrapped remainder stays untouched.
    wanted=[literal(c) for c in p['child']]
    matches=[]
    for ri,row in enumerate(rows[pi+1:pi+4],pi+1):
        ts=row['tokens']
        if len(ts)!=len(wanted):continue
        if all(w.startswith(canonical(t['html'])) and len(canonical(t['html']))>=1 for w,t in zip(wanted,ts)):
            matches.append((ri,ts))
    if len(matches)!=1:
        evidence['abstentions'].append('child_source_sequence_not_unique');return raw,[],evidence
    ci,children=matches[0];k=p['group_size']
    for j,(want,token) in enumerate(zip(wanted,children)):
        observed=canonical(token['html'])
        left=token['x0']-font*.25
        right=children[j+1]['x0']-font*.25 if j+1<len(children) else float('inf')
        for extra in rows[ci+1:ci+3]:
            if observed==want:break
            suffix=''.join(canonical(t['html']) for t in extra['tokens'] if left<=t['x0']<right)
            if not suffix or not want.startswith(observed+suffix):break
            observed+=suffix
        if observed!=want:
            evidence['abstentions'].append('wrapped_child_literal_not_fully_bound');return raw,[],evidence
    # Parent starts must align with the first child in their own source group.
    if any(abs(t['x0']-children[i*k]['x0'])>font for i,t in enumerate(parents)):
        evidence['abstentions'].append('parent_child_source_geometry_conflict');return raw,[],evidence
    before_text=[c.decode_contents() for tr in p['rows'] for c in cells(tr)]
    before_body=[str(tr) for tr in p['rows'][2:]]
    for c,width in zip(p['groups'],p['new_spans']):
        c['colspan']=str(width)
        if 'rowspan' in c.attrs:c['rowspan']='1'
    try:parsed=parse(str(soup))
    except ValueError:return raw,[],{**evidence,'abstentions':['repaired_grid_invalid']}
    if parsed['columns']!=p['stub_count']+sum(p['new_spans']):
        return raw,[],{**evidence,'abstentions':['independent_body_width_conflict']}
    assert before_body==[str(tr) for tr in p['rows'][2:]]
    assert before_text==[c.decode_contents() for tr in p['rows'] for c in cells(tr)]
    evidence.update(applied=True,parent_labels=names,source_parent_row=pi,source_child_row=ci,
        source_parent_glyph_bboxes=[[c['pdf_bbox'] for c in t['chars']] for t in parents],
        source_child_glyph_bboxes=[[c['pdf_bbox'] for c in t['chars']] for t in children])
    change={'change_kind':'source_bound_repeated_child_parent_partition','old_spans':p['old_spans'],
            'new_spans':p['new_spans'],'old_rowspans':p['old_rowspans'],
            'body_values_changed':False,'all_cell_literals_unchanged':True}
    return str(soup),[change],evidence
