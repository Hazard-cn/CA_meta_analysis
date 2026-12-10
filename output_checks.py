"""Non-mutating OCR output alarms, including crops without trustworthy PDF text."""
import re
from bs4 import BeautifulSoup


def output_checks(raw):
    findings = []
    soup = BeautifulSoup(raw, 'html.parser')
    for panel, table in enumerate(soup.find_all('table'), 1):
        prior = None
        for row, tr in enumerate(table.find_all('tr')):
            cells = tr.find_all(['td', 'th'], recursive=False)
            texts = [' '.join(c.get_text(' ', strip=True).split()) for c in cells]
            signature = [(text, c.get('rowspan', '1'), c.get('colspan', '1'))
                         for c, text in zip(cells, texts)]
            # Exact adjacent repetition is suspicious, never sufficient to delete.
            data_like = sum(bool(t) for t in texts) >= 3 and any(re.search(r'\d', t) for t in texts[1:])
            if prior is not None and signature == prior and data_like:
                findings.append({'kind': 'adjacent_duplicate_row', 'panel': panel,
                                 'rows_zero_based': [row - 1, row], 'cells': texts,
                                 'confirmed_error': False, 'automatic_edit': False})
            prior = signature
            for column, text in enumerate(texts):
                # A closing parenthesis placed inside a numeric exponent is a
                # visible markup problem; no exponent or unit is inferred here.
                if re.search(r'\^\s*\{+\s*-\d+\)+\s*\}+', text):
                    findings.append({'kind': 'parenthesis_inside_numeric_exponent',
                                     'panel': panel, 'row_zero_based': row,
                                     'cell_ordinal_zero_based': column, 'text': text,
                                     'confirmed_error': False, 'automatic_edit': False})
    return findings
