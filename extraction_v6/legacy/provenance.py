"""Layout-only quote matching; preserve digits, numeric signs and unmatched wording."""
import copy,html,re,unicodedata
from functools import lru_cache
from bs4 import BeautifulSoup

CONTROL='\ufff0'
def plain(text):
    return BeautifulSoup(text,'html.parser').get_text(' ') if re.search(r'<(?:table|td|th|tr)\b',text,re.I) else html.unescape(text)

def canonical(text):
    # Some PDF readers serialize font control bytes as literal escape sequences.
    text=re.sub(r'\\x(0[0-8be-f]|1[0-9a-f])',lambda m:chr(int(m[1],16)),str(text),flags=re.I)
    text=unicodedata.normalize('NFKC',plain(text)).replace('\u00ad','')
    text=text.translate(str.maketrans({'‐':'-','‑':'-','‒':'-','–':'-','—':'-','−':'-','﹘':'-','﹣':'-','“':'"','”':'"','‘':"'",'’':"'",'✕':'×','✖':'×'}))
    text=text.replace('\\times','×').replace('\\pm','±')
    text=re.sub(r'(?<=m)\s*�\s*(?=\d+(?:\.\d+)?\s*m\b)',CONTROL,text)
    text=re.sub(r'(?<=\w)-\s*\n\s*(?=\w)','',text)
    text=re.sub(r'\s+[x*]\s+(?=\d)','×',text)
    text=''.join(CONTROL if ord(c)<32 and c not in '\t\n\r' else c for c in text)
    unit=r'(?<![A-Za-z])((?:ha|kg|mg|cm|mm|mol|day|yr|g|m|h|s))'
    text=re.sub(unit+r'\s*\^?\s*(-)\s*(?=\d)',r'\1^\2',text,flags=re.I)
    text=re.sub(unit+r'\^?('+CONTROL+r')(?=\d)',r'\1^\2',text,flags=re.I)
    text=re.sub(r'\s+','',text).casefold()
    text=re.sub(r'-{2,}','-',text)
    text=re.sub(r'(?<=[^\W\d_])-(?=[^\W\d_])','',text)
    return text

def single_match(quote,source,table=False):
    q=canonical(quote);s=canonical(source)
    if not q:return False,None
    if len(q)<4:
        if table:
            cells=[x.get_text(' ',strip=True) for x in BeautifulSoup(source,'html.parser').find_all(['td','th'])] if '<' in source else source.split('|')
            if q in [canonical(c) for c in cells]:return True,'exact_table_token'
        return False,None
    def safe_boundary(start,end):
        if q[0].isdigit() and start and s[start-1] in '0123456789.+-±'+CONTROL:return False
        if q[-1].isdigit() and end<len(s) and (s[end].isdigit() or s[end]=='.' and end+1<len(s) and s[end+1].isdigit()):return False
        return True
    if any(safe_boundary(m.start(),m.end()) for m in re.finditer(re.escape(q),s)):return True,'layout_normalized_exact'
    # Unknown control glyphs from a PDF font may stand in for a printed operator.
    # They may never replace digits, words, decimal separators, or numeric value signs.
    pattern=''
    for i,ch in enumerate(q):
        if ch in ('×','±'):pattern+='['+ch+CONTROL+']'
        elif ch=='-' and q[:i].endswith('^') and i+1<len(q) and q[i+1].isdigit():pattern+='[-'+CONTROL+']'
        else:pattern+=re.escape(ch)
    if CONTROL in s and any(safe_boundary(m.start(),m.end()) for m in re.finditer(pattern,s)):return True,'pdf_control_operator_layout'
    return False,None

def quote_match(quote,source,table=False):
    ellipsis=r'(?:\[\s*(?:\.{3,}|…)\s*\]|\.{3,}|…)'
    quote=re.sub(r'^(?:\s*'+ellipsis+r')+|(?:'+ellipsis+r'\s*)+$','',quote).strip()
    ok,kind=single_match(quote,source,table)
    if ok:return ok,kind
    parts=[p.strip() for p in re.split(r'\s*'+ellipsis+r'\s*',quote) if p.strip()]
    if len(parts)>1 and all(len(canonical(x))>=12 for x in parts):
        source_normal=canonical(source);offset=0
        for part in parts:
            q=canonical(part);at=-1
            for candidate in re.finditer(re.escape(q),source_normal[offset:]):
                start=offset+candidate.start();end=start+len(q)
                if q[0].isdigit() and start and source_normal[start-1] in '0123456789.+-±'+CONTROL:continue
                if q[-1].isdigit() and end<len(source_normal) and (source_normal[end].isdigit() or source_normal[end]=='.' and end+1<len(source_normal) and source_normal[end+1].isdigit()):continue
                at=start;break
            if at<0:return False,None
            offset=at+len(q)
        return True,'ordered_quoted_fragments'
    return False,None

@lru_cache(maxsize=256)
def native_body(pdf_path,pdf_sha256,page,excluded_boxes=()):
    import fitz
    with fitz.open(pdf_path) as doc:
        if not 1<=page<=len(doc):return ''
        pg=doc[page-1];lines=[]
        for block in pg.get_text('dict')['blocks']:
            for line in block.get('lines',[]):
                box=line['bbox']
                if box[3]<=pg.rect.height*.075 or box[1]>=pg.rect.height*.96:continue
                if any(fitz.Rect(box).intersects(fitz.Rect(x)) for x in excluded_boxes):continue
                lines.append(''.join(s['text'] for s in line['spans']))
        return '\n'.join(lines)

def adjacent_page_match(quote,bundle,page):
    if not bundle.get('pdf_path') or len(canonical(quote))<40 or not page:return None
    q=canonical(quote);hits=[]
    for first in (page-1,page):
        def exclusions(p):return tuple(tuple(a.get('context_bbox_points') or a['source_bbox_points']) for a in bundle.get('assets',[]) if a.get('physical_page')==p and a.get('kind') in ('table','figure') and a.get('source_bbox_points'))
        left=native_body(bundle['pdf_path'],bundle['pdf_sha256'],first,exclusions(first));right=native_body(bundle['pdf_path'],bundle['pdf_sha256'],first+1,exclusions(first+1))
        if not left or not right:continue
        a=canonical(left);b=canonical(right);joined=a+b;pos=joined.find(q)
        # Exact consecutive body fragments, at least 12 normalized characters
        # on each page. Only native geometric margins were excluded.
        if pos>=0 and pos+12<=len(a) and pos+len(q)>=len(a)+12:
            hits.append(dict(physical_pages=[first,first+1],native_pdf_margin_exclusion_fraction=[.075,.96],excluded_floating_asset_boxes=[list(x) for x in exclusions(first)+exclusions(first+1)],quote_match_method='exact_native_adjacent_page_body_fragments'))
    return hits[0] if len(hits)==1 else None

TILLAGE_DEFINITION_TERMS={
    'conventional_inversion':r'\b(?:moldboard|mouldboard)\s+pl(?:ow|ough)(?:ing|ed)?\b|\bconventional\s+tillage\b',
    'no_till':r'\bno[ -]?till(?:age)?\b|\bdirect\s+drill(?:ing|ed)?\b',
    'reduced_noninversion':r'\bchisel(?:ing|ling|ed)?\b|\bshallow(?:\s+surface)?\s+tillage\b|\breduced\s+tillage\b',
}

def treatment_definition_anchor(row,quote):
    # Called only after a quote has been located. A category must match THIS
    # arm, and a bare letter or a generic method word is not a new identity.
    label=str(row.get('arm_label_reported','')).strip()
    definition=r'tillage|no.?till|direct drill|plou?gh|plow|chisel|mould.?board|mold.?board|treatment|management|(?:burn|incorporat|remov|retain)(?:ed|ing)'
    if not re.search(definition,quote,re.I):return False
    if label and re.search(r'(?<!\w)'+re.escape(label)+r'(?!\w)',quote,re.I):return True
    # A multi-arm definition sentence cannot identify an absent label by one
    # category alone; keep the previous wrong-arm regression conservative.
    categories={k for k,pattern in TILLAGE_DEFINITION_TERMS.items() if re.search(pattern,quote,re.I)}
    if len(categories)>1:return False
    terms=TILLAGE_DEFINITION_TERMS.get(row.get('tillage_category'))
    if terms and re.search(terms,quote,re.I):
        # Negated methods must not establish the opposite tillage identity.
        hit=re.search(terms,quote,re.I)
        if not re.search(r'\b(?:no|not|without)\s+(?:any\s+)?$',quote[max(0,hit.start()-25):hit.start()],re.I):return True
    for key in ('tillage_name_reported','arm_definition','tillage_definition'):
        phrase=str(row.get(key,'')).strip(' .;')
        if len(re.findall(r'\b\w+\b',phrase))>=3 and len(canonical(phrase))>=15 and single_match(phrase,quote)[0]:return True
    return False

def bind_provenance(row,bundle,arms=None):
    sources={s['source_id']:s for s in bundle['sources']};bound=[]
    for original in row.get('provenance',[]):
        e=copy.deepcopy(original);src=sources.get(e['source_id']);ok,kind=quote_match(e['quote'],src['text'],'table' in src['kind']) if src else (False,None)
        # A short arm token is not a searchable body sentence. Bind it only to
        # an exact whole cell in one uniquely identified table on the cited page.
        # This never relaxes numeric observation quotations or treatment meaning.
        if not ok and src and any(k in row for k in ('arm_id','comparison_id')) and 'mean_value' not in row and len(canonical(e['quote']))<12 and re.search(r'[A-Za-z]',e['quote']):
            hits=[]
            for candidate in sources.values():
                if candidate.get('kind')!='archived_v190_table' or candidate.get('physical_page')!=src.get('physical_page'):continue
                cells=BeautifulSoup(candidate['text'],'html.parser').find_all(['td','th'])
                if canonical(e['quote']) in [canonical(cell.get_text(' ',strip=True)) for cell in cells]:hits.append(candidate)
            if len(hits)==1:
                e.setdefault('model_source_id',e['source_id']);src=hits[0];e['source_id']=src['source_id'];ok=True;kind='exact_short_arm_cell_unique_same_page_table'
        if not ok and len(canonical(e['quote']))>=12:
            hits=[(s,*quote_match(e['quote'],s['text'],'table' in s['kind'])) for s in sources.values()];hits=[h for h in hits if h[1]]
            if len(hits)==1:src,ok,kind=hits[0];e.setdefault('model_source_id',e['source_id']);e['source_id']=src['source_id']
        if not ok:
            adjacent=adjacent_page_match(e['quote'],bundle,src.get('physical_page') if src else None)
            if adjacent:e.update(adjacent);ok=True;kind=adjacent['quote_match_method']
        e.update(physical_page=src['physical_page'] if src else None,source_pdf_sha256=bundle['pdf_sha256'],quote_match=ok,quote_match_method=kind,source_artifact=src.get('artifact_path') if src else None);bound.append(e)
    row.update(provenance=bound,source_pdf_sha256=bundle['pdf_sha256'],source_accuracy_verified=False,source_evidence_located=bool(bound) and all(e['quote_match'] for e in bound))
    row['core_evidence_located']=row['source_evidence_located']
    if 'tillage_category' in row and 'arm_id' in row and 'mean_value' not in row:
        label=str(row.get('arm_label_reported','')).strip()
        definition=r'tillage|no.?till|plou?gh|plow|chisel|mould.?board|mold.?board|treatment|management|(?:burn|incorporat|remov|retain)(?:ed|ing)'
        anchors=[e for e in bound if e['quote_match'] and treatment_definition_anchor(row,e['quote'])]
        if anchors:
            row['core_evidence_located']=True
            row['arm_definition_anchor_source_ids']=sorted({e['source_id'] for e in anchors})
            if not row['source_evidence_located']:row['ancillary_citation_mismatch_preserved']=True
    if 'design_type' in row and bound:
        core=r'replicat|randomi[sz]|split.?plot|experimental design|block design|independent (?:field|farm|plot)|survey (?:design|sample|of)'
        anchors=[e for e in bound if e['quote_match'] and re.search(core,e['quote'],re.I)]
        row['core_evidence_located']=row['source_evidence_located'] or bool(anchors)
        if anchors and not row['source_evidence_located']:row['ancillary_citation_mismatch_preserved']=True
    if 'comparison_id' in row and bound:
        contrast=r'compar|contrast|versus|\bvs\.?\b|tillage|management systems?|treatments?|experimental design|plou?gh|plow|no.?till|(?:higher|lower|greater|less|larger|smaller|more)\b.{0,60}\bthan\b|differen(?:t|ces?)\b.{0,60}\bbetween\b|\brelative to\b'
        both=bool(arms) and all(arms.get(row.get(k),{}).get('core_evidence_located') is True for k in ('treatment_arm_id','control_arm_id'))
        anchors=[e for e in bound if e['quote_match'] and (re.search(contrast,e['quote'],re.I) or both and 'table' in sources.get(e['source_id'],{}).get('kind',''))]
        if anchors:
            row['core_evidence_located']=True
            row['comparison_anchor_source_ids']=sorted({e['source_id'] for e in anchors})
            if not row['source_evidence_located']:row['ancillary_citation_mismatch_preserved']=True
    if 'mean_value' in row and row.get('data_location_type')!='figure':
        from .gate import numeric_located
        primary=[]
        for e in bound:
            src=sources.get(e['source_id'],{})
            is_cell='table' in src.get('kind','') and not re.search(r'caption|footnote|note',e.get('location',''),re.I)
            is_mean_sentence=src.get('kind') in ('native_pdf_text','archived_body_ocr') and not re.search(r'^\s*(?:Table|Fig(?:ure)?\.?|Note)\s*\d',e['quote'],re.I)
            hit=e['quote_match'] and (is_cell or is_mean_sentence) and numeric_located({**row,'data_location_type':'text','provenance':[e]})
            e['evidence_role']='primary_numeric' if hit else 'supporting'
            if hit:primary.append(e)
        row['core_evidence_located']=bool(primary)
        if primary and not row['source_evidence_located']:row['ancillary_citation_mismatch_preserved']=True
    # Climate/site-description quotations are not evidence for replication or treatment.
    # Keep their transcription mismatch visible instead of rewriting it or blocking a
    # separately located design/replication statement.
    if 'design_type' not in row and any(k in row for k in ('tillage_category','comparison_id')) and bound and not row['source_evidence_located']:
        unmatched=[e for e in bound if not e['quote_match']]
        core=r'replicat|random|split.?plot|experimental design|block design|(?:farmer|household) survey|survey (?:design|sample|of)|independent (?:field|farm|plot)|no.?till|plou?gh|plow|chisel|mould.?board|mold.?board|treatment\s+(?:consist|compris|receiv|was|were)|(?:burn|incorporat|remov|retain)(?:ed|ing)'
        background=r'precipitation|air temperature|mean annual|climate|elevation|latitude|longitude|soil samples?|surface soil|samples? (?:were )?(?:collected|obtained|taken)|soil texture|soil sampling|(?:research|experimental|experiment|field) station|Entisol|Vertisol|Alfisol|Mollisol|Cambisol|soil class|field (?:trial|experiment)|long.term (?:trial|experiment)|Instituto|located|conducted at'
        ancillary=all(re.search(background,e['quote'],re.I) and not re.search(core,e['quote'],re.I) for e in unmatched)
        anchor=any(e['quote_match'] and re.search(core,e['quote'],re.I) for e in bound)
        if ancillary and anchor:row['core_evidence_located']=True;row['ancillary_citation_mismatch_preserved']=True
    return row
