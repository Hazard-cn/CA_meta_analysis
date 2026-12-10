"""Lossless span expansion and context-preserving table slices; no paper rules."""
import re,copy,html,io,hashlib
from pathlib import Path
from .util import read, packed
from bs4 import BeautifulSoup

ERROR_LABEL=re.compile(r'^\s*(?:S\.?E\.?M?\.?|S\.?D\.?|LSD|SED|standard\s+(?:error|deviation))\b',re.I)
NUMBER=re.compile(r'^\s*[$\\{}\s]*[+−-]?\d+(?:[.,]\d+)?')

def dispersion_kind(cells):
    """Explicit statistic stubs can follow a row-spanned treatment label."""
    for text in cells[:2]:
        text=re.sub(r'[.\s]+','',str(text)).casefold()
        if text in ('sd','stdv','stdev','standarddeviation'):return 'SD'
        if text in ('se','sem','standarderror'):return 'SE'
    return None
def cell_text(c):return c.get_text(' ',strip=True)
def expand_html(markup):
    soup=BeautifulSoup(markup,'html.parser');table=soup.find('table')
    if table is None:raise ValueError('No HTML table')
    grid=[];origins=[];raw=[];occupied=[];header_end=0
    trs=[t for t in table.find_all('tr') if t.find_parent('table') is table]
    for ri,tr in enumerate(trs):
        while len(grid)<=ri:grid.append([]);origins.append([])
        cells=tr.find_all(['td','th'],recursive=False);raw.append(cells);col=0
        for ci,cell in enumerate(cells):
            while col<len(grid[ri]) and grid[ri][col] is not None:col+=1
            rs=int(cell.get('rowspan',1));cs=int(cell.get('colspan',1))
            if rs==0:rs=len(trs)-ri
            if min(rs,cs)<1 or max(rs,cs)>1000:raise ValueError('Invalid HTML span')
            for rr in range(ri,ri+rs):
                while len(grid)<=rr:grid.append([]);origins.append([])
                while len(grid[rr])<col+cs:grid[rr].append(None);origins[rr].append(None)
                for cc in range(col,col+cs):
                    if grid[rr][cc] is not None:raise ValueError('Overlapping HTML spans')
                    grid[rr][cc]=cell_text(cell);origins[rr][cc]=dict(row=ri+1,cell=ci+1,rowspan=rs,colspan=cs)
            col+=cs
        if tr.find_parent('thead') or (ri==header_end and cells and all(c.name=='th' and c.get('scope')!='row' for c in cells)):header_end=max(header_end,ri+1)
        occupied.append(max(col,len(grid[ri])))
    width=max(map(len,grid),default=0)
    for row,origin in zip(grid,origins):row.extend(['']*(width-len(row)));origin.extend([None]*(width-len(origin)))
    grid=[[v or '' for v in row] for row in grid]
    if not header_end and grid:
        header_end=max([1]+[o['row']+o['rowspan']-1 for o in origins[0] if o])
        # Continue through text-only column labels and four-digit year headers.
        while header_end<len(grid):
            row=grid[header_end];nonempty=[v for v in row if v.strip()]
            if len(set(nonempty))<=1:break
            data_values=[v for v in row[1:] if NUMBER.match(v) and not re.fullmatch(r'(?:19|20)\d{2}',v.strip())]
            if data_values:break
            if any(v in ('*','**','NS','NA') for v in row[1:]):break
            header_end+=1
    header_width=max(occupied[:header_end],default=width)
    headers=grid[:header_end];rows=[];group=[];block=0;active_titles={};shape_alerts=[]
    for ri,row in enumerate(grid[header_end:],header_end):
        nonempty=list(dict.fromkeys(v for v in row if v.strip()))
        tr=trs[ri] if ri<len(trs) else None
        if tr and tr.find_parent('tfoot'):role='footnote'
        elif len(nonempty)==1 and not NUMBER.match(nonempty[0]) and not ERROR_LABEL.match(nonempty[0]):
            role='group';block+=1;title=nonempty[0]
            if re.search(r'short.term|long.term|experiment|trial',title,re.I):active_titles={};level='experiment'
            elif re.search(r'\bsite\b|\bstation\b',title,re.I):active_titles={k:v for k,v in active_titles.items() if k=='experiment'};level='site'
            elif re.search(r'rhizosphere|bulk soil',title,re.I):active_titles={k:v for k,v in active_titles.items() if k in ('experiment','site')};level='soil_compartment'
            else:level='factor_or_section'
            active_titles[level]=title;group=list(active_titles.values())
        elif ERROR_LABEL.match(row[0]) or dispersion_kind(row):role='dispersion'
        elif not any(NUMBER.match(v) or re.search(r'[<>≤≥]|\bLOD\b',v,re.I) for v in row[1:]):role='test_or_note'
        else:role='data'
        actual=occupied[ri] if ri<len(occupied) else len([o for o in origins[ri] if o])
        if role in ('data','dispersion') and (actual!=header_width or any(o is None for o in origins[ri][:header_width])):
            shape_alerts.append({'reason':'incomplete_row_width','row':ri+1,'occupied_width':actual,'header_width':header_width,'role':role})
        rows.append(dict(row_index=ri+1,cells=row,cell_origins=origins[ri],role=role,group_titles=list(group),group_id=block,occupied_width=actual))
    # Dispersion and comparison-statistic rows belong to the same row group.
    for row in rows:
        row['group_tail_rows']=[x['row_index'] for x in rows if x['group_id']==row['group_id'] and x['role'] in ('dispersion','test_or_note')]
    return dict(width=width,header_width=header_width,structural_alerts=shape_alerts,header_rows=headers,header_row_count=header_end,rows=rows,caption=' '.join(c.get_text(' ',strip=True) for c in table.find_all('caption')),footnotes=[x['cells'] for x in rows if x['role']=='footnote'],span_count=sum(int(c.get('rowspan',1))>1 or int(c.get('colspan',1))>1 for cs in raw for c in cs),column_header_paths=[' | '.join(dict.fromkeys(row[c] for row in headers if row[c])) for c in range(width)])

def render_packet(table,indices=None):
    data=[r for r in table['rows'] if r['role']=='data'];indices=set(indices if indices is not None else [r['row_index'] for r in data])
    selected=[r for r in data if r['row_index'] in indices];tail_ids={i for r in selected for i in r['group_tail_rows']}
    context_rows=[r for r in table['rows'] if r['row_index'] in tail_ids or r['role']=='footnote']
    def tr(row,tag='td'):return '<tr>'+''.join('<'+tag+'>'+html.escape(v)+'</'+tag+'>' for v in row)+'</tr>'
    markup='<table><caption>'+html.escape(table.get('caption',''))+'</caption><thead>'+''.join(tr(row,'th') for row in table['header_rows'])+'</thead><tbody>'
    last_group=None
    for row in selected:
        if row['group_titles']!=last_group:
            for title in row['group_titles']:markup+=tr([title]*table['width'])
            last_group=row['group_titles']
        markup+=tr(row['cells'])
    markup+='</tbody><tfoot>'+''.join(tr(r['cells']) for r in context_rows)+'</tfoot></table>'
    return dict(expanded_html=markup,caption=table.get('caption',''),complete_headers=table['header_rows'],column_header_paths=table['column_header_paths'],complete_notes=table.get('context_notes',[]),data_rows=selected,group_tail_rows=context_rows,source_context=table.get('source_context',[]),source_id=table['source_id'],source_row_ids={str(r['row_index']):table['source_id']+'_expanded_r'+str(r['row_index']).zfill(3) for r in selected})

def split_indices(table,indices):
    if len(indices)<=1:return []
    # Split by independent groups first. If a group is large, duplicate its SEM
    # tail and all inherited labels in both halves instead of severing it.
    groups={r['row_index']:r['group_id'] for r in table['rows']};mid=len(indices)//2
    candidates=[i for i in range(1,len(indices)) if groups[indices[i-1]]!=groups[indices[i]]]
    if candidates:mid=min(candidates,key=lambda i:abs(i-mid))
    return [indices[:mid],indices[mid:]]


def current_study_row_indices(table):
    columns=[i for i,header in enumerate(table['column_header_paths']) if re.search(r'\b(?:references?|sources?)\b',header,re.I)]
    if not columns:return None
    rows=[r for r in table['rows'] if r['role']=='data']
    own=[r['row_index'] for r in rows if any(re.search(r'\b(?:this|present|current)\s+(?:study|work|experiment|research)\b',r['cells'][i],re.I) for i in columns)]
    return own or None

def adjacent_table_context(bundle,asset):
    """Read native PDF text around the original table, never re-run OCR."""
    import fitz
    page=asset['physical_page'];context=[]
    if not asset.get('source_bbox_points') or not Path(bundle['pdf_path']).is_file(): return context
    box=fitz.Rect(asset['source_bbox_points'])
    with fitz.open(bundle['pdf_path']) as doc:
        pg=doc[page-1]
        # Native blocks are often columns; retain only horizontally overlapping
        # nearby caption/footnote lines, plus the original row-region text.
        blocks=pg.get_text('blocks')
        corrections=font_micro_unit_corrections(doc,pg)
        for b in blocks:
            rect=fitz.Rect(b[:4]);overlap=max(0,min(box.x1,rect.x1)-max(box.x0,rect.x0))/max(1,min(box.width,rect.width))
            if overlap<.6:continue
            above=rect.y1<=box.y0+8 and box.y0-rect.y1<140 and bool(re.match(r'^\s*Table\s+\d+',b[4],re.I))
            below=rect.y0>=box.y1-8 and rect.y0-box.y1<80 and bool(re.match(r'^\s*(?:[a-z]\s+|[A-Za-z][\w+/-]*\s*,\s+|[*†‡]|Notes?\b|Values?\b|Numbers?\b|Means?\b|Standard\b|S\.?E\.?M?\.?\b|S\.?D\.?)',b[4]))
            if above or below:
                quote=b[4].strip();changes=[]
                for correction in corrections:
                    if correction['original_line'] in quote:
                        quote=quote.replace(correction['original_line'],correction['corrected_line']);changes.append(correction)
                context.append(dict(source_id=next((s['source_id'] for s in bundle['sources'] if s['physical_page']==page and s['kind'] in ('native_pdf_text','archived_body_ocr')),''),physical_page=page,quote=quote,original_native_quote=b[4].strip(),font_unit_corrections=changes,bbox=list(rect)))
    return context

def prepare_table(bundle,asset,inventory_asset=None):
    source=next(s for s in bundle['sources'] if s['source_id']=='table_'+asset['region_id']);table=expand_html(source['text']);table['source_id']=source['source_id'];table['physical_page']=source['physical_page']
    context=adjacent_table_context(bundle,asset);table['source_context']=context
    ia=inventory_asset or {};table['caption']='\n'.join(dict.fromkeys(x for x in (table['caption'],ia.get('caption','')) if x))
    table['context_notes']=[x['quote'] for x in context]+[ia.get('footnotes','')]
    table['experiment_ids']=ia.get('experiment_ids',[])
    table['original_artifact_path']=source.get('artifact_path')
    binding=printed_table_binding(bundle,{**asset,"inventory_caption":ia.get("caption","")})
    table['printed_table_binding']=binding
    table['table_figure_id']=binding['table_figure_id'] if binding else ''
    table['particle_size_map']=particle_size_definitions(table)
    return table


def font_micro_unit_corrections(doc,page):
    """Recover an isolated micro-prefix glyph, never replace ordinary 'mm'.

    Some embedded symbol subsets label the Greek mu glyph as Latin m in BOTH
    ToUnicode and the glyph name. Require a single-letter symbol subset, a deep
    descender in that glyph's actual outline, and numeric SI-unit context.
    Preserve every correction with font hash and outline evidence for review.
    """
    from fontTools.cffLib import CFFFontSet
    from fontTools.pens.boundsPen import BoundsPen
    possible={}
    for font in page.get_fonts(full=True):
        try:
            name,ext,kind,data=doc.extract_font(font[0])
            if ext!='cff':continue
            cff=CFFFontSet();cff.decompile(io.BytesIO(data),None);top=cff[cff.fontNames[0]]
            letters=[v for v in top.charset if v not in ('.notdef','space')]
            if letters not in (['m'],['mu'],['uni03BC'],['uni00B5']):continue
            glyph=top.CharStrings[letters[0]];pen=BoundsPen(None);glyph.draw(pen)
            if not pen.bounds:continue
            x0,y0,x1,y1=pen.bounds
            ratio=-y0/max(1,y1-y0)
            if letters==['m'] and not (y0<0 and ratio>=.18):continue
            possible[name.split('+')[-1]]=dict(font_sha256=hashlib.sha256(data).hexdigest(),glyph_name=letters[0],glyph_bounds=list(pen.bounds),descender_ratio=ratio)
        except (ValueError,KeyError,TypeError,AttributeError):continue  # except-class: probe
    changes=[]
    for block in page.get_text('dict')['blocks']:
        for line in block.get('lines',[]):
            spans=line['spans'];original=''.join(s['text'] for s in spans);new=[];evidence=[]
            for i,s in enumerate(spans):
                text=s['text'];prior=''.join(q['text'] for q in spans[:i]);after=''.join(q['text'] for q in spans[i+1:])
                support=possible.get(s['font'].split('+')[-1])
                if support and text.strip()=='m' and re.search(r'\d\s*$',prior) and re.match(r'm\b',after):
                    text=text.replace('m','µ');evidence.append(support)
                new.append(text)
            if evidence:changes.append(dict(original_line=original,corrected_line=''.join(new),evidence=evidence,rule='isolated_symbol_glyph_descender_and_numeric_micro_metre_context'))
    return changes


def particle_size_definitions(table):
    """Parse current-table component definitions; never use a global code map."""
    contexts=[{'quote':table.get('caption',''),'physical_page':table.get('physical_page')}]
    contexts+=table.get('source_context',[])
    # Notes supplied by the inventory are lower precedence than original PDF
    # context, especially when native font mappings were demonstrably repaired.
    contexts += [{'quote':s,'physical_page':table.get('physical_page')} for s in table.get('context_notes',[]) if s]
    result=[];seen=set()
    number=r'\d+(?:\.\d+)?'
    size=r'(?P<size>'+number+r'\s*[–−-]\s*'+number+r'|[<>≤≥]\s*'+number+r')\s*(?P<unit>[µμu]m|mm)\b'
    for context in contexts:
        for clause in re.split(r';|\n',context['quote']):
            matches=list(re.finditer(size,clause))
            if len(matches)!=1:continue
            match=matches[0];prefix=clause[:match.start()].strip(' (,:')
            if not re.search(r'aggregate|fraction|particle|particulate',prefix,re.I):continue
            alias=re.match(r'^\s*([A-Za-z][A-Za-z0-9_+\-/]{0,30})\s*[,=:]\s*(.+)',prefix)
            aliases=[alias[1],alias[2].strip(' (,:')] if alias else [prefix]
            value=re.sub(r'\s+','',match['size']).replace('–','-').replace('−','-')
            unit='µm' if match['unit'] in ('µm','μm','um') else 'mm'
            key=tuple(a.casefold() for a in aliases)
            if key in seen:continue
            seen.add(key)
            result.append(dict(aliases=aliases,size_range_reported=value,unit_reported=unit,source_quote=clause.strip(),physical_page=context.get('physical_page'),table_figure_id=table.get('table_figure_id',''),font_unit_corrections=context.get('font_unit_corrections',[])))
    return result

def printed_table_binding(bundle,asset):
    """Geometric caption binding; printed ID is never an archive region ID."""
    import fitz
    if not asset.get('source_bbox_points') or not Path(bundle['pdf_path']).is_file():return None
    box=fitz.Rect(asset['source_bbox_points']);hits=[];page=asset['physical_page']
    with fitz.open(bundle['pdf_path']) as doc:
        pg=doc[page-1];lines=[]
        for block in pg.get_text('dict')['blocks']:
            for line in block.get('lines',[]):
                lines.append((''.join(s['text'] for s in line['spans']).strip(),fitz.Rect(line['bbox'])))
        candidates=list(lines)
        for text,rect in lines:
            if not re.fullmatch(r'Table',text,re.I):continue
            # PDF blocks may split a caption into consecutive lines or spans.
            near=[(t,r) for t,r in lines if re.fullmatch(r'\d+|[IVX]+',t,re.I) and (0<=r.y0-rect.y1<=18 and abs(r.x0-rect.x0)<35 or abs(r.y0-rect.y0)<4 and 0<=r.x0-rect.x1<25)]
            if len(near)==1:candidates.append((text+' '+near[0][0],rect|near[0][1]))
        for text,rect in candidates:
            m=re.match(r'^Table\s+(\d+|[IVX]+)\b',text,re.I)
            if not m:continue
            distance=box.y0-rect.y1
            if not(box.x0-12<=rect.x0<=box.x1 and -12<=distance<=160):continue
            label=m[1];correction=None
            if label.upper()=='I':
                # A lone font-mapped I is ambiguous, not automatically Roman 1.
                page_text=pg.get_text();same={int(v) for v in re.findall(r'\bTable\s+(\d+)\b',page_text,re.I)}
                auxiliary=' '.join([asset.get('inventory_caption','')]+[x['text'] for x in bundle.get('sources',[]) if x.get('physical_page')==page and x.get('kind')=='archived_body_ocr'])
                strong={int(v) for v in re.findall(r'\bTable\s+(\d+)\b',auxiliary,re.I)}
                prev={int(v) for v in re.findall(r'\bTable\s+(\d+)\b',doc[page-2].get_text(),re.I)} if page>1 else set()
                nxt={int(v) for v in re.findall(r'\bTable\s+(\d+)\b',doc[page].get_text(),re.I)} if page<len(doc) else set()
                supported={v for v in same|strong if v-1 in prev and v+1 in nxt}
                if len(supported)==1:
                    resolved=next(iter(supported));correction=dict(native_token=label,arabic_same_page=sorted(same),auxiliary_caption_numbers=sorted(strong),previous_page_numbers=sorted(prev),next_page_numbers=sorted(nxt),rule='same_page_arabic_and_adjacent_sequence_consistent');label=str(resolved)
                elif len(strong)==1 and (not same or same==strong):
                    resolved=next(iter(strong));correction=dict(native_token=label,auxiliary_caption_numbers=sorted(strong),rule='unique_same_page_ocr_or_caption_arabic_agreement');label=str(resolved)
            hits.append(dict(table_figure_id='Table '+label,physical_page=page,quote=text,bbox=list(rect),distance=max(0,distance),font_mapping_correction=correction,source_pdf_sha256=bundle['pdf_sha256']))
    hits.sort(key=lambda h:h['distance'])
    if not hits or len(hits)>1 and abs(hits[0]['distance']-hits[1]['distance'])<2 and hits[0]['table_figure_id']!=hits[1]['table_figure_id']:return None
    return {**hits[0],'method':'native_pdf_adjacent_caption_lines_and_font_context_validation'}

def table_file(base,tid):
    candidates=[base/'regions'/tid/'v190/candidate.html',base/tid/'candidate_table.html',base/'original_output'/tid/'candidate_table.html',base/'original_output/tables'/tid/'candidate_table.html']
    return next((p for p in candidates if p.exists()),None)
def table_guard(html,native,folder):
    soup=BeautifulSoup(html,'html.parser');widths=[];years=[]
    for row in soup.find_all('tr'):
        widths.append(sum(int(c.get('colspan',1)) for c in row.find_all(['td','th'],recursive=False)))
        years.append(len(re.findall(r'\b(?:19|20)\d{2}\b',row.get_text(' '))))
    flags=[]
    if len(set(widths))>2:flags.append('variable_row_width_check_rowspan_and_missing_cells')
    if years and max(years)>0 and len(set(widths[:min(3,len(widths))]))>1:flags.append('year_header_expansion_requires_alignment_check')
    numbers=lambda x:set(re.findall(r'(?<!\w)[+-]?\d+(?:\.\d+)?',x))
    nums=numbers(soup.get_text(' '));nnums=numbers(native)
    if len(nums)>8 and len(nnums)>8 and len(nums-nnums)/len(nums)>.35:flags.append('ocr_native_numeric_disagreement_check_original_table')
    for p in [folder/'table_shape_guard.json',folder/'diagnostics.json']:
        if p.exists():
            data=read(p);text=packed(data).lower()
            if any(x in text for x in ['left_shift','header_expansion','missing_cell','review_required":true']):flags.append('archived_vl_boundary_warning')
    return sorted(set(flags))

