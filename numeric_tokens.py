"""Occurrence alarms with HTML cell boundaries; not a semantic value parser."""
import re, unicodedata
from collections import Counter
from bs4 import BeautifulSoup


def cell_text(cell):
    # PDF glyph reconstruction may emit one sup/sub element per character.
    # Join within the same script run, but keep numeric footnotes separate
    # from the baseline value (1<sup>2</sup> must not become 12).
    markup=str(cell)
    previous=None
    while markup!=previous:
        previous=markup;markup=re.sub(r'</(sup|sub)>\s*<\1\b[^>]*>','',markup,flags=re.I)
    soup=BeautifulSoup(markup,'html.parser')
    for tag in list(soup.find_all(['sup','sub'])):
        if tag.parent is not None:tag.replace_with(' '+tag.get_text('',strip=False)+' ')
    for tag in soup.find_all('br'):tag.replace_with(' ')
    return soup.get_text('',strip=False).strip()


def tokens(text):
    text = unicodedata.normalize('NFKC', text)
    for a, b in [(r'\pm', '±'), (r'\leq', '≤'), (r'\geq', '≥'),
                 (r'\le', '≤'), (r'\ge', '≥'), ('−', '-'), ('–', '-')]:
        text = text.replace(a, b)
    text = re.sub(r'\\[a-zA-Z]+', ' ', text)
    # A grouped thousands separator is recognized only within one physical cell.
    text = re.sub(r'(?<=\d)[ ,\u00a0](?=\d{3}(?:\D|$))', '', text)
    text = re.sub(r'(?<=[\d.])(?=[±<>≤≥])', ' ', text)
    pattern = r'(?<![\d.])(?:<=|>=|[<>≤≥=~±])?\s*[+-]?\s*(?:\d+\.\d+|\.\d+|\d+)(?:[eE][+-]?\d+)?(?![\d.])'
    return [re.sub(r'\s+', '', x).replace('<=', '≤').replace('>=', '≥')
            for x in re.findall(pattern, text)]


def numeric_inventory(raw):
    soup = BeautifulSoup(raw, 'html.parser')
    cells = soup.find_all(['td', 'th'])
    parts = [cell_text(c) for c in cells] if cells else [soup.get_text(' ')]
    return Counter(token for part in parts for token in tokens(part))
