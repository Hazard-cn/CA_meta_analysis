"""Deterministic candidates for scoped management facts. No network or delivery writes."""
import re
from decimal import Decimal

COUNTS={'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8}


def season_irrigation(text):
    """Applied event count × per-event depth, scoped to an explicitly named year."""
    qty=r'\d+(?:\.\d+)?'
    count=r'\d+|'+'|'.join(COUNTS)
    pattern=rf'\b((?:19|20)\d\d)\s+({count})(?:\s+irrigations?)?\s*[x×]\s*({qty})\s*mm\b'
    result=[]
    for year,n,depth in re.findall(pattern,text,re.I):
        events=int(n) if n.isdigit() else COUNTS[n.lower()]
        result.append((year,events,depth,events*Decimal(depth)))
    return result


def crop_average_irrigation(text):
    """Only explicit depth per year in an average context; do not infer other crops."""
    if not re.search(r'\baverag(?:e|es|ed)\b',text,re.I):
        return []
    return re.findall(r'\b([A-Za-z]+)\s+(\d+(?:\.\d+)?)\s*mm\s*(?:yr-1|year-1|/\s*year)\b',text,re.I)


def matched_season_irrigation(notes,season,value):
    if not re.fullmatch(r'\d{4}[-–]\d{4}',season):
        return False
    return any(Decimal(mm)==Decimal(str(value)) and period.replace('–','-')==season.replace('–','-')
               for mm,period in re.findall(r'(\d+(?:\.\d+)?)\s*mm\s*\((\d{4}[-–]\d{4})\)',notes))


def typed_candidate(row):
    """Preserve distinct statistical objects. Return an append-only candidate for scoped fields."""
    kind=row['field']
    if kind=='灌水事实':
        value,unit=row['value'].split()
        return 'management_evidence.irrigation',dict(amount=float(value),unit=unit,period_or_crop=row['scope'])
    if kind=='重复数文字可规范':
        return 'experiments.replicate_units',dict(n=int(row['value']),unit_of_replication=row['scope'],wording=row['original'])
    if kind not in ('耕深原式','耕深跨栏','耕深共用规则新增关联'):
        raise ValueError('Unsupported recovery rule')
    return 'management_evidence.tillage_operations',dict(expression=row['value'],scope=row['scope'])

