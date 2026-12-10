"""Opt-in lexical reader for accepted OCR math; raw source is never rewritten."""
import re
from decimal import Decimal,localcontext

def parse(raw,unit,fmt):
    from numeric_contract import NUMBER,decimal_value
    if fmt.get('syntax')!='accepted_ocr_math_v1':raise ValueError('Unknown OCR numeric syntax')
    text=str(raw).strip().replace('−','-')
    if text.count('$')%2:raise ValueError('Unbalanced OCR math delimiters')
    # A separated math-letter token is a footnote only with explicit role proof.
    match=re.search(r'\s+\$\s*([a-zA-Z]+)\s*\$\s*$',text)
    if match and match[1] in fmt.get('footnote_markers',[]):
        text=text[:match.start()]+' ^{'+match[1]+'}'
    # Dollar delimiters and explicit LaTeX operators carry typography only.
    text=text.replace('$','').replace('\\pm','±').replace('\\times','×')
    number=rf'(?:{NUMBER})(?:\s*×\s*10\s*\^\s*\{{[+-]?\d+\}})?'
    pattern=rf'(?P<mean>{number})(?P<ann>[a-zA-Z]{{0,8}})(?:\s*\^\{{(?P<foot>[a-zA-Z]+)\}})?\s*(?:(?P<open>\()\s*(?P<pm1>±)?\s*(?P<u1>{number})\s*\)|\s*±\s*(?P<u2>{number}))?\s*(?P<tail>[a-zA-Z]{{0,8}})'
    m=re.fullmatch(pattern,text)
    if not m:raise ValueError('Unsupported accepted-OCR numeric expression: '+str(raw))
    def value(token):
        power=re.fullmatch(rf'({NUMBER})\s*×\s*10\s*\^\s*\{{([+-]?\d+)\}}',token)
        if power:
            if abs(int(power[2]))>1000:raise ValueError('OCR exponent out of range')
            with localcontext() as context:
                context.prec=5000
                coefficient=decimal_value(power[1].replace(',',''))
                if coefficient is None:raise ValueError('Nonfinite OCR coefficient')
                result=coefficient*Decimal(10)**int(power[2])
        else:result=decimal_value(token.replace(',',''))
        if result is None or not result.is_finite():raise ValueError('Nonfinite OCR number')
        return result
    annotation=m['ann'] or m['tail']
    if m['ann'] and m['tail']:raise ValueError('Ambiguous annotation positions')
    if annotation and not fmt.get('annotation_evidence'):raise ValueError('OCR letters need bound legend evidence')
    foot=m['foot'] or ''
    if foot and foot not in fmt.get('footnote_markers',[]):raise ValueError('OCR superscript needs explicit footnote-role evidence')
    token=m['u1'] or m['u2'];unc=value(token) if token else None
    if unc is not None and unc<0:raise ValueError('Negative uncertainty')
    if m['open'] and not m['pm1'] and fmt.get('parenthetical_uncertainty') not in ('SD','SE','SEM'):
        raise ValueError('Parenthetic number needs a source-defined uncertainty role')
    return {'status':'parsed','mean':value(m['mean']),'uncertainty':unc,'percent':False,'approximate':False,
            'mean_annotation':annotation,'uncertainty_annotation':'','source_footnote':foot,'reason':''}

def validate_format(fmt,check_evidence):
    if fmt.get('syntax')!='accepted_ocr_math_v1':raise ValueError('Unknown accepted OCR syntax')
    annotation=fmt.get('annotation_evidence')
    if annotation:
        check_evidence(annotation)
        if not re.search(r'letter|superscript',annotation['quote'],re.I):raise ValueError('Legend does not identify letter annotations')
    for foot in fmt.get('footnote_markers',[]):
        if not annotation or not re.search(r'(?m)^\s*'+re.escape(foot)+r'(?:\W|[A-Z])',annotation['quote']):
            raise ValueError('Footnote role is not explicit in bound legend')
    kind=fmt.get('parenthetical_uncertainty')
    if kind:
        proof=fmt.get('uncertainty_evidence')
        if not proof:raise ValueError('Parenthetic error type lacks evidence')
        check_evidence(proof)
        pattern=r'standard\s+error|\bSEM?\b' if kind in ('SE','SEM') else r'standard\s+deviation|\bSD\b'
        if kind not in ('SE','SEM','SD') or not re.search(pattern,proof['quote'],re.I):raise ValueError('Uncertainty type not supported by bound legend')

def canonical_number(parsed):
    return str(parsed['mean'])+(' ± '+str(parsed['uncertainty']) if parsed['uncertainty'] is not None else '')
