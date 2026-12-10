"""Generic source/OCR diagnostics. No paper IDs, hand boundaries or answers."""
import re,html
from bs4 import BeautifulSoup

def canonical(s):
    s=BeautifulSoup(s or '', 'html.parser').get_text('',strip=False)
    for a,b in [('\\mu','μ'),('\\times','×'),('\\circ','°'),('\\cdot','·'),('\\pm','±'),('\\,',''),('\\;',''),('−','-'),('–','-'),('µ','μ')]:s=s.replace(a,b)
    s=re.sub(r'\\(?:mathrm|text|textrm|mathbf|operatorname)\s*','',s)
    return re.sub(r'[\s${}^_\\]','',s)

def parse(raw):
    if '<table' in raw.lower() and '</table>' not in raw.lower():raise ValueError('unterminated_table_possible_token_limit')
    tables=BeautifulSoup(raw,'html.parser').find_all('table')
    if len(tables)!=1:raise ValueError('expected_one_table')
    cells=[];occupied={}
    for ri,tr in enumerate(tables[0].find_all('tr')):
        ci=0
        for td in tr.find_all(['th','td'],recursive=False):
            while (ri,ci) in occupied:ci+=1
            rs,cs=int(td.get('rowspan',1)),int(td.get('colspan',1))
            if not(1<=rs<=200 and 1<=cs<=100):raise ValueError('invalid_span')
            c={'row':ri,'column':ci,'rowspan':rs,'colspan':cs,'html':td.decode_contents()}
            for dr in range(rs):
                for dc in range(cs):
                    if (ri+dr,ci+dc) in occupied:raise ValueError('overlapping_span')
                    occupied[ri+dr,ci+dc]=c
            cells.append(c);ci+=cs
    return {'rows':max((r for r,c in occupied),default=-1)+1,'columns':max((c for r,c in occupied),default=-1)+1,'cells':cells,'occupied':occupied}

def render(cells,rows):
    return '<table>'+''.join('<tr>'+''.join(f'<td rowspan="{c["rowspan"]}" colspan="{c["colspan"]}">{c["html"]}</td>' for c in sorted(cells,key=lambda c:c['column']) if c['row']==r)+'</tr>' for r in range(rows))+'</table>'

def body_alignment(p,g):
    """Diagnose header wrapping without authorizing edits to a shifted grid."""
    from geometry import is_value
    if p['columns']!=g['columns']:return None
    offset=p['rows']-g['rows'];body=set(g.get('body_rows',[]))
    labels=[c for c in g['cells'] if c['row'] in body and c['column']==0 and c['text']]
    if len(labels)<3 or len({canonical(c['html']) for c in labels})<2:return None
    if not all(0<=c['row']+offset<p['rows'] and canonical(p['occupied'].get((c['row']+offset,0),{}).get('html'))==canonical(c['html']) for c in labels):return None
    columns=[]
    for ci in range(1,g['columns']):
        values=[c for c in g['cells'] if c['row'] in body and c['column']==ci and c['text']]
        if values and sum(is_value(c['text']) for c in values)/len(values)>=.8:columns.append(ci)
    differences=[];compared=0
    for c in g['cells']:
        if c['row'] not in body or c['column'] not in columns or c.get('invalid_glyphs') or c['colspan']!=1:continue
        ri=c['row']+offset;o=p['occupied'].get((ri,c['column']));compared+=1
        if o is None or (o['row'],o['column'],o['rowspan'],o['colspan'])!=(ri,c['column'],1,1) or canonical(o['html'])!=canonical(c['html']):differences.append({'source_row':c['row'],'ocr_row':ri,'column':c['column'],'source':c['html'],'ocr':o['html'] if o else None})
    return {'row_offset':offset,'compared_numeric_or_missing_cells':compared,'differences':differences,'all_compared_body_cells_match':compared>=6 and not differences,'authorizes_repairs':False}

def check(raw,g):
    result={'geometry_reliable':g['geometry_reliable'],'positional_binding':False,'source_accuracy_verified':False,'issues':[],'compared_cells':0,'agree_cells':0,'differences':[]}
    try:p=parse(raw)
    except Exception as e:return {**result,'issues':['malformed_or_multiple_tables'],'parse_error':str(e)}
    result['shape']=[p['rows'],p['columns']]
    # Check year identity even when other parts of the geometry are ambiguous.
    for row in g.get('source_year_rows',[]):
        expected=row['years'];ocr_rows=[]
        for ri in range(p['rows']):
            values=[int(x) for c in p['cells'] if c['row']==ri for x in re.findall(r'(?<!\d)(?:18|19|20)\d{2}(?!\d)',canonical(c['html']))]
            if len(values)>=3:ocr_rows.append(values)
        if expected not in ocr_rows:result['issues'].append('source_year_sequence_mismatch')
    if not g['geometry_reliable']:
        result['issues']+=['geometry_unresolved']+g.get('reasons',[])+g.get('header_review_reasons',[])
        if g.get('body_geometry_reliable') and not g.get('invalid_glyph_count'):
            result['body_alignment']=body_alignment(p,g)
        return result
    result['expected_shape']=[g['rows'],g['columns']]
    if result['shape']!=result['expected_shape']:
        alignment=body_alignment(p,g);result['body_alignment']=alignment
        if alignment and alignment['all_compared_body_cells_match']:
            result['issues'].append('header_layout_difference_body_values_match');return result
        result['issues'].append('row_column_count_mismatch');return result
    result['positional_binding']=True
    for c in g['cells']:
        if c.get('invalid_glyphs'):
            result['issues'].append('invalid_source_character_map');continue
        o=p['occupied'].get((c['row'],c['column']));text=o['html'] if o else ''
        # A model merge across distinct source cells is a binding conflict.
        span_ok=bool(o) and (o['row'],o['column'],o['rowspan'],o['colspan'])==(c['row'],c['column'],c['rowspan'],c['colspan'])
        # Header merges have multiple equivalent HTML representations. Accept
        # them only when the same visible text occupies the proposed span;
        # data-row binding remains strict.
        header_equivalent=False
        if not c['body'] and o:
            if canonical(text)==canonical(c['html']):header_equivalent=True
            elif not c['text']:
                header_equivalent=any(not v['body'] and o['row']<=v['row']<o['row']+o['rowspan'] and o['column']<=v['column']<o['column']+o['colspan'] and canonical(v['html'])==canonical(text) for v in g['cells'] if v['text'])
        if c.get('rare_symbol_font') and canonical(text)!=canonical(c['html']):
            result['issues'].append('native_symbol_font_conflict_requires_pixel_review');continue
        result['compared_cells']+=1
        if (span_ok and canonical(text)==canonical(c['html'])) or header_equivalent:result['agree_cells']+=1
        else:result['differences'].append({'row':c['row'],'column':c['column'],'source':c['html'],'ocr':text,'body':c['body'],'span_matches':span_ok,'reason':'cell_text_disagrees' if span_ok else 'cell_span_or_anchor_disagrees'})
    if result['differences']:result['issues'].append('source_cell_conflicts')
    result['issues']=sorted(set(result['issues']));return result

def typography_guard(raw,g):
    """Change markers only in aligned cells with matching base and row context."""
    report=check(raw,g);changes=[]
    if not report['positional_binding']:return raw,changes
    p=parse(raw);ref={(c['row'],c['column']):c for c in g['cells']}
    def sup_letters(s):
        tokens=re.findall(r'<sup\b[^>]*>(.*?)</sup>',s,re.S)+re.findall(r'\^\s*\{([^}]*)\}',s)+re.findall(r'\^([a-z])',s)
        return ''.join(re.findall(r'[a-z]',canonical(''.join(tokens))))
    def base(s):
        # Keep subscript identities, unit powers, charges and numeric
        # superscripts. Only alphabetic annotation marks are ignored here.
        def without_marks(value):return re.sub(r'[a-z*,†‡()]','',canonical(value))
        s=re.sub(r'<sup\b[^>]*>(.*?)</sup>',lambda m:without_marks(m[1]),s,flags=re.S)
        s=re.sub(r'\$?\s*\^\s*\{([^}]*)\}\s*\$?',lambda m:without_marks(m[1]),s)
        return canonical(s)
    for c in p['cells']:
        source=ref.get((c['row'],c['column']))
        if not source or source.get('invalid_glyphs') or not (sup_letters(source['html']) or sup_letters(c['html'])):continue
        if (c['rowspan'],c['colspan'])!=(source['rowspan'],source['colspan']):continue
        neighbors=[v for v in g['cells'] if v['row']==source['row'] and v['column']!=source['column'] and not v.get('invalid_glyphs')]
        agree=sum(canonical(p['occupied'].get((v['row'],v['column']),{}).get('html',''))==canonical(v['html']) for v in neighbors)
        if len(neighbors)<2 or agree/len(neighbors)<.8:continue
        numeric_marker_equivalent=False
        if source['body']:
            # Statistical letters and true superscript footnotes may be fused
            # by OCR. Restore their positions only with identical signed
            # numeric literal and a bounded alphabetic marker suffix.
            pattern=r'^([+-]?\d+(?:[.,]\d+)?)([a-z*,†‡()]{1,8})$'
            a=re.fullmatch(pattern,canonical(c['html']));b=re.fullmatch(pattern,canonical(source['html']))
            numeric_marker_equivalent=bool(a and b and a[1]==b[1] and re.sub(r'[,()]','',a[2])==re.sub(r'[,()]','',b[2]))
        source_sup=''.join(re.findall(r'<sup\b[^>]*>(.*?)</sup>',source['html'],re.S))
        def without_all_sup(s):
            s=re.sub(r'<sup\b[^>]*>.*?</sup>','',s,flags=re.S)
            return canonical(re.sub(r'\^\s*(?:\{[^}]*\}|[a-z0-9])','',s))
        annotation_substitution=bool(source['body'] and re.fullmatch(r'[a-z*,†‡()]+',canonical(source_sup)) and without_all_sup(c['html'])==without_all_sup(source['html']))
        if (base(c['html'])!=base(source['html']) and not numeric_marker_equivalent and not annotation_substitution) or c['html']==source['html']:continue
        kind='marker_text_or_placement' if canonical(c['html'])!=canonical(source['html']) else 'marker_position_only' if sup_letters(c['html'])!=sup_letters(source['html']) else 'markup_only'
        changes.append({'row':c['row'],'column':c['column'],'old':c['html'],'new':source['html'],'change_kind':kind,'reason':'visible_typography_and_equal_base_with_row_context','review_status':'automatic_evidence_bound_pending_visual_audit'})
        c['html']=source['html']
    return render(p['cells'],p['rows']),changes

def retry_needed(diagnostics,g,adjudication=None,source_sha256=None,ocr_sha256=None):
    # This review-stage entry point requires a current pixel-confirmed finding.
    # No text layer / ambiguous headers alone must never trigger GPU spending.
    from validation import retry_decision
    return retry_decision(diagnostics,adjudication,source_sha256=source_sha256,
                          ocr_sha256=ocr_sha256)['retry']

def choose(baseline,candidate,g):
    a,b=check(baseline,g),check(candidate,g)
    if not b['positional_binding']:return baseline,'retry_not_positionally_bound'
    # Never prefer a new conflict to an old agreeing location.
    old={(v['row'],v['column']) for v in a['differences']};new={(v['row'],v['column']) for v in b['differences']}
    if a['positional_binding'] and not new.issubset(old):return baseline,'retry_introduced_new_conflicts'
    # A smaller conflict count can still hide regression inside an already
    # conflicting cell (especially an unreliable native character map).
    old_text={(v['row'],v['column']):canonical(v['ocr']) for v in a['differences']}
    if a['positional_binding'] and any(old_text.get((v['row'],v['column']))!=canonical(v['ocr']) for v in b['differences']):
        return baseline,'retry_changed_unresolved_conflict_text'
    if (not a['positional_binding'] and not b['differences'] and not b['issues']) or (a['positional_binding'] and len(new)<len(old)):
        return candidate,'retry_reduced_source_conflicts'
    return baseline,'retry_no_safe_improvement'
