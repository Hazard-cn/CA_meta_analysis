"""Preserve multiple tables without assigning invented panel/source bindings."""
import re
from bs4 import BeautifulSoup
from audit import parse

def split_panels(raw):
    starts=len(re.findall(r'<table\b',raw,re.I))
    ends=len(re.findall(r'</table\s*>',raw,re.I))
    if not starts or starts!=ends:raise ValueError('missing_or_unterminated_table')
    soup=BeautifulSoup(raw,'html.parser');tables=soup.find_all('table')
    if any(t.find('table') for t in tables):raise ValueError('nested_tables_not_supported')
    panels=[str(t) for t in tables]
    if len(panels)!=starts:raise ValueError('ambiguous_table_boundaries')
    for panel in panels:
        p=parse(panel)
        if not p['cells']:raise ValueError('empty_table')
    return panels

def save_panels(raw,destination):
    panels=split_panels(raw)
    for i,panel in enumerate(panels,1):
        (destination/f'panel_{i:02d}.html').write_text(panel,encoding='utf-8')
    return [{'file':f'panel_{i:02d}.html',**{k:parse(p)[k] for k in ['rows','columns']}}
            for i,p in enumerate(panels,1)]
