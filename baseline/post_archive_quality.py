"""Flag explicitly named but wholly empty numeric-body columns after download.

This is a review cue, not proof of a missing value. Never calculate or fill cells.
It also applies to scans without a usable native text layer.
"""
from pathlib import Path
import re,json
from bs4 import BeautifulSoup


def empty_named_columns(raw):
    alerts=[]
    for ti,table in enumerate(BeautifulSoup(raw,'html.parser').find_all('table')):
        occupied={};anchors=[]
        try:
            for ri,tr in enumerate(table.find_all('tr')):
                ci=0
                for c in tr.find_all(['td','th'],recursive=False):
                    while (ri,ci) in occupied:ci+=1
                    rs,cs=int(c.get('rowspan',1)),int(c.get('colspan',1));text=c.get_text(' ',strip=True)
                    if not (1<=rs<=200 and 1<=cs<=100):raise ValueError('span')
                    anchors.append((ri,ci,rs,cs,text))
                    for dr in range(rs):
                        for dc in range(cs):
                            if (ri+dr,ci+dc) in occupied:raise ValueError('overlap')
                            occupied[(ri+dr,ci+dc)]=text
                    ci+=cs
        except ValueError:continue
        byrow={}
        for ri,ci,rs,cs,text in anchors:byrow.setdefault(ri,[]).append((ci,text))
        body=[ri for ri,cs in byrow.items() if sum(bool(re.match(r'^\s*[+−-]?(?:\d|\.\d)',t.replace('$',''))) for ci,t in cs if ci)>2]
        if len(body)<3:continue
        first=min(body);cols=max((ci for ri,ci in occupied),default=0)+1
        for ci in range(1,cols):
            header=[t for ri,cj,rs,cs,t in anchors if ri<first and cj<=ci<cj+cs and t and re.search(r'[A-Za-z]',t)]
            if header and all(not occupied.get((ri,ci),'').strip() for ri in body):
                alerts.append({'kind':'entire_named_body_column_empty_requires_review','table_index':ti,'column_zero_based':ci,
                    'header_literals':header,'numeric_body_rows_zero_based':body,'confirmed_error':False,'automatic_edit':False,
                    'scope':'May be a true blank, a triangular matrix, or OCR omission; check the source image.'})
    return alerts


def archive_quality(folder):
    folder=Path(folder);records=[]
    for p in sorted((folder/'results').glob('S*/p*/candidate_table.html')):
        a=empty_named_columns(p.read_text(encoding='utf-8'))
        if a:records.append({'candidate':str(p),'alerts':a})
    out={'records':records,'flagged_regions':len(records),'raw_files_modified':False,'source_accuracy_verified':False,'analysis_ready':False}
    (folder/'post_archive_quality.json').write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
    return out
