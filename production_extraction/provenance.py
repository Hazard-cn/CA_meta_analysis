"""Layout-only quote matching; preserve digits, numeric signs and unmatched wording."""
import copy,html,re,unicodedata
from bs4 import BeautifulSoup

CONTROL='\ufff0'
def plain(text):
    return BeautifulSoup(text,'html.parser').get_text(' ') if re.search(r'<(?:table|td|th|tr)\b',text,re.I) else html.unescape(text)

def canonical(text):
    text=unicodedata.normalize('NFKC',plain(text)).replace('\u00ad','')
    text=text.translate(str.maketrans({'‐':'-','‑':'-','‒':'-','–':'-','—':'-','−':'-','﹘':'-','﹣':'-','“':'"','”':'"','‘':"'",'’':"'",'✕':'×','✖':'×'}))
    text=text.replace('\\times','×')
    text=re.sub(r'(?<=\w)-\s*\n\s*(?=\w)','',text)
    text=re.sub(r'\s+[x*]\s+(?=\d)','×',text)
    text=''.join(CONTROL if ord(c)<32 and not c.isspace() else c for c in text)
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
    if q in s:return True,'layout_normalized_exact'
    # Unknown control glyphs from a PDF font may stand in for a printed operator.
    # They may never replace digits, words, decimal separators, or numeric value signs.
    pattern=''
    for i,ch in enumerate(q):
        if ch=='×':pattern+='[×'+CONTROL+']'
        elif ch=='-' and re.search(r'(?:ha|kg|mg|cm|mm|mol|day|yr)$',q[:i]) and i+1<len(q) and q[i+1].isdigit():pattern+='[-'+CONTROL+']'
        else:pattern+=re.escape(ch)
    if CONTROL in s and re.search(pattern,s):return True,'pdf_control_operator_layout'
    return False,None

def quote_match(quote,source,table=False):
    ok,kind=single_match(quote,source,table)
    if ok:return ok,kind
    parts=re.split(r'\s*(?:\.{3,}|…|\[\s*\.\.\.\s*\])\s*',quote)
    if len(parts)>1 and all(len(canonical(x))>=12 for x in parts):
        source_normal=canonical(source);offset=0
        for part in parts:
            q=canonical(part);at=source_normal.find(q,offset)
            if at<0:return False,None
            offset=at+len(q)
        return True,'ordered_quoted_fragments'
    return False,None

def bind_provenance(row,bundle):
    sources={s['source_id']:s for s in bundle['sources']};bound=[]
    for original in row.get('provenance',[]):
        e=copy.deepcopy(original);src=sources.get(e['source_id']);ok,kind=quote_match(e['quote'],src['text'],'table' in src['kind']) if src else (False,None)
        if not ok and len(canonical(e['quote']))>=12:
            hits=[(s,*quote_match(e['quote'],s['text'],'table' in s['kind'])) for s in sources.values()];hits=[h for h in hits if h[1]]
            if len(hits)==1:src,ok,kind=hits[0];e.setdefault('model_source_id',e['source_id']);e['source_id']=src['source_id']
        e.update(physical_page=src['physical_page'] if src else None,source_pdf_sha256=bundle['pdf_sha256'],quote_match=ok,quote_match_method=kind,source_artifact=src.get('artifact_path') if src else None);bound.append(e)
    row.update(provenance=bound,source_pdf_sha256=bundle['pdf_sha256'],source_accuracy_verified=False,source_evidence_located=bool(bound) and all(e['quote_match'] for e in bound))
    row['core_evidence_located']=row['source_evidence_located']
    # Climate/site-description quotations are not evidence for replication or treatment.
    # Keep their transcription mismatch visible instead of rewriting it or blocking a
    # separately located design/replication statement.
    if any(k in row for k in ('design_type','tillage_category','comparison_id')) and bound and not row['source_evidence_located']:
        unmatched=[e for e in bound if not e['quote_match']]
        core=r'replicat|random|split.?plot|experimental design|block design|survey|independent (?:field|farm|plot)|no.?till|tillage|plou?gh|plow|chisel|mould.?board|mold.?board|treatment'
        background=r'precipitation|air temperature|mean annual|climate|elevation|latitude|longitude|soil samples?|surface soil|samples? (?:were )?(?:collected|obtained|taken)|soil texture|soil sampling'
        ancillary=all(re.search(background,e['quote'],re.I) and not re.search(core,e['quote'],re.I) for e in unmatched)
        anchor=any(e['quote_match'] and re.search(core,e['quote'],re.I) for e in bound)
        if ancillary and anchor:row['core_evidence_located']=True;row['ancillary_citation_mismatch_preserved']=True
    return row
