"""Opt-in exact-quote fallback for native PDF column reading order.

No fuzzy matching, numeric normalization, OCR or automatic paraphrase downgrade.
The original layout text and PDF are preserved. The alternative text is read
directly from the same SHA256-verified PDF as the model's V3.2 body input.
"""
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import re

POLICY = 'v32_source_reading_policy.json'

def literal_text(value):
    # Only typographic ligatures and minus variants already interpreted by the
    # legacy quote matcher. Never NFKC: m² and m2 must remain distinct.
    for old,new in [('ﬀ','ff'),('ﬁ','fi'),('ﬂ','fl'),('ﬃ','ffi'),('ﬄ','ffl'),('−','-'),('–','-')]:
        value = value.replace(old,new)
    return re.sub(r'\s+', '', value)

@lru_cache(maxsize=256)
def native_page(path, sha, page):
    import fitz
    with fitz.open(path) as doc:
        if not 1 <= page <= len(doc):
            return ''
        return doc[page-1].get_text('text', sort=False)

def exact_quote_in_v32_pdf(paper, page, quote):
    paper=Path(paper)
    policy=paper/POLICY
    if not policy.exists():
        return False
    mode=json.loads(policy.read_text(encoding='utf-8'))
    if mode.get('mode') != 'native_pdf_reading_order_exact_quote_v1':
        return False
    packet=json.loads((paper/'semantic_input/source_lines.json').read_text(encoding='utf-8'))
    pdf=Path(packet['pdf'])
    sha=hashlib.sha256(pdf.read_bytes()).hexdigest()
    if sha != packet['pdf_sha256'] or sha != mode.get('pdf_sha256'):
        raise ValueError('V3.2 quote source PDF changed')
    query=literal_text(quote)
    return bool(query) and query in literal_text(native_page(str(pdf),sha,page))
