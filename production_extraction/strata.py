"""Evidence-derived site/stratum keys from existing structured rows, never a paper map."""
import re,hashlib
from bs4 import BeautifulSoup
from provenance import canonical

GEO=re.compile(r'\b(district|location|site|region|station|village|county|zone|stratum|strata|soil type|soil class)\b|地区|地点|站点|区域|分层',re.I)
def infer_stratum(row,bundle):
    row.setdefault('site_id','');row.setdefault('site_name_reported','');row.setdefault('stratum_id','');row.setdefault('stratum_label_reported','')
    if row['site_id'] or row['site_name_reported'] or row['stratum_id'] or row['stratum_label_reported']:
        row['pair_stratum_status']='explicit_structured_field';return row
    sources={s['source_id']:s for s in bundle['sources']};tables=[]
    for e in row.get('provenance',[]):
        src=sources.get(e['source_id'])
        if src and 'table' in src['kind']:
            parent=sources.get(src.get('parent_source_id'),src)
            if parent not in tables:tables.append(parent)
    candidates=[];geo_seen=False
    for table in tables:
        trs=BeautifulSoup(table['text'],'html.parser').find_all('tr');cells=[[c.get_text(' ',strip=True) for c in tr.find_all(['td','th'],recursive=False)] for tr in trs]
        header=next(((i,cs) for i,cs in enumerate(cells[:5]) if cs and GEO.search(cs[0])),None)
        if header is None:
            # A printed interaction factor is a stratum even when it is not a place.
            factors=set();in_factor=False;in_interaction=False
            for cs in cells:
                if len(cs)==1:
                    in_factor=bool(re.search(r'crop rotation|stratum|soil type',cs[0],re.I));in_interaction=bool(re.search('interaction',cs[0],re.I));continue
                if in_factor and cs:factors.add(canonical(cs[0]))
            for e in row.get('provenance',[]):
                src=sources.get(e['source_id'],{});rn=src.get('row_number')
                if src.get('parent_source_id')!=table['source_id'] or not rn:continue
                label=cells[rn-1][0] if rn<=len(cells) and cells[rn-1] else ''
                suffix=re.search(r'\(([^()]+)\)\s*$',label)
                if suffix and canonical(suffix[1]) in factors:
                    candidates.append(('',suffix[1],e['source_id']))
            continue
        geo_seen=True;hi,hcells=header;sitecol=0
        stratumcol=next((i for cs in cells[:5] for i,c in enumerate(cs) if re.search(r'rotation|stratum|soil type',c,re.I)),None)
        for e in row.get('provenance',[]):
            source=sources.get(e['source_id'],{});rn=source.get('row_number')
            if source.get('parent_source_id')==table['source_id'] and rn and 0<rn<=len(cells) and rn-1>hi:
                cs=cells[rn-1]
                if cs and cs[0] and not GEO.fullmatch(cs[0]):
                    aggregate=bool(re.fullmatch(r'(?:mean|average|total|overall)(?:\s.*)?',cs[0],re.I))
                    site='' if aggregate else cs[0]
                    stratum=('aggregate_source_row:'+e['source_id']) if aggregate else (cs[stratumcol] if stratumcol is not None and stratumcol<len(cs) else '')
                    if aggregate:row['is_aggregate_source_row']=True
                    candidates.append((site,stratum,e['source_id']))
        if not candidates:
            context=canonical(row.get('row_context',''))
            matches=[cs for cs in cells[hi+1:] if cs and len(canonical(cs[0]))>=3 and canonical(cs[0]) in context]
            if len(matches)==1:candidates.append((matches[0][0],matches[0][1] if len(hcells)>1 and re.search('rotation|stratum',hcells[1],re.I) else '',table['source_id']))
    labels={(canonical(a),canonical(b)) for a,b,_ in candidates}
    if len(labels)==1:
        site,stratum,source=candidates[0]
        row.update(site_id=('site_'+hashlib.sha256(canonical(site).encode()).hexdigest()[:12]) if site else '',site_name_reported=site,stratum_id=('stratum_'+hashlib.sha256(canonical(stratum).encode()).hexdigest()[:12]) if stratum else '',stratum_label_reported=stratum,pair_stratum_status='source_table_geographic_row' if site else 'source_table_stratum_row',stratum_source_id=source)
    elif geo_seen:row['pair_stratum_status']='unresolved_multisite'
    else:row['pair_stratum_status']='single_or_unspecified_site'
    return row
