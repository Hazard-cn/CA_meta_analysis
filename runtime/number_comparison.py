"""Comparison-only notation handling; source strings remain untouched."""
from collections import Counter
import re
from bs4 import BeautifulSoup
from numeric_tokens import cell_text,tokens

DOT_LITERAL=re.compile(r'^[+-]?\d+[·⋅]\d{1,4}(?:[a-zA-Z*†‡]{0,4})$')
def comparison_inventory(raw):
    cells=BeautifulSoup(raw,'html.parser').find_all(['td','th']);texts=[cell_text(c).strip() for c in cells]
    dotted=[s for s in texts if DOT_LITERAL.fullmatch(s)]
    # A lone multiplication expression is not converted. Repeated standalone
    # tabular decimal-style literals permit a flagged comparison interpretation.
    decimal_convention=len(dotted)>=6 and sum(bool(re.match(r'^[+-]?0[·⋅]',s)) for s in dotted)>=3
    values=Counter()
    for text in texts:
        normalized=re.sub('[·⋅]','.',text) if decimal_convention and DOT_LITERAL.fullmatch(text) else text
        values.update(tokens(normalized))
    return {'inventory':dict(values),'middle_dot_decimal_comparison':decimal_convention,
            'normalization_scope':'comparison only; literal outputs preserved','source_accuracy_verified':False}

def source_literal_alerts(raw):
    findings=[]
    for i,cell in enumerate(BeautifulSoup(raw,'html.parser').find_all(['td','th'])):
        text=cell_text(cell).strip()
        if re.fullmatch(r'[+-]?0\d{2,}(?:\s*[*a-zA-Z†‡]{0,4})',text):
            findings.append({'kind':'leading_zero_literal_requires_interpretation','physical_cell_ordinal':i,'source_literal':text,
                'normalized_value':None,'do_not_numeric_normalize':True,'automatic_edit':False})
    return findings
