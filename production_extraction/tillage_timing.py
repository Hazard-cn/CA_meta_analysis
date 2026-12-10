"""Observation-local intervention chronology, using located source evidence only."""
import re,unicodedata
from datetime import date

OPERATION=r'(?:plow(?:ed|ing)?|plough(?:ed|ing)?|rototill(?:ed|ing)?|chisel(?:ed|led|ing|ling)?|tillage)'

def words(value):
    text=unicodedata.normalize('NFKC',str(value or '')).casefold()
    text=re.sub(r'(?<=\w)-\s*\n\s*(?=\w)','',text)
    return re.sub(r'\s+',' ',text.replace('_',' ')).strip()

def located(record):
    return [p for p in record.get('provenance',[]) if p.get('quote_match') is True]

def iso_date(text):
    hits=re.findall(r'(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)',text)
    if len(set(hits))!=1:return None
    for hit in hits:
        try:return date.fromisoformat(hit)
        except ValueError:continue  # except-class: probe
    return None

def annotate_tillage_timing(row,arm):
    """Fallow-until-event statements are arm-local, never paper-wide keywords.

    Overlapping date ranges alone do not establish an order. Unknown order
    stays unknown. A baseline label alone may refer to a later co-intervention.
    """
    stage=words(row.get('timepoint_within_year',''))
    evidence=[];rule=None
    own=located(row);methods=located(arm)
    pre=r'\bpre[ -]?tillage\b|\bbefore (?:the )?(?:first )?(?:tillage|plowing|ploughing)\b|\bprior to (?:the )?(?:tillage|plowing|ploughing)\b'
    if re.search(pre,stage) and any(re.search(pre,words(p['quote'])) for p in own):
        evidence=own;rule='located_explicit_pre_tillage_sampling'
    if not rule and arm.get('tillage_category')!='no_till':
        for p in methods:
            quote=words(p['quote'])
            m=re.search(r'\b(?:fallow|untilled|unplowed|unploughed)\s+until\s+([a-z][a-z -]{2,55}?)(?=\s+(?:on|was|began|started|in)\b|[,;.]|$)',quote)
            if not m:continue
            event=m[1].strip()
            at_start=event in stage and bool(re.search(r'\bstart|\bbegin|\bonset|\bbefore|\bprior',stage))
            if at_start and re.search(OPERATION,quote[m.end():]) and not re.search(r'\bafter\b',stage):
                evidence=[p];rule='located_fallow_until_sampling_event_then_tillage';break
    if not rule:
        sampled=iso_date(stage)
        if sampled and any(sampled.isoformat() in words(p['quote']) for p in own):
            for p in methods:
                q=words(p['quote']);applied=iso_date(q)
                if applied and sampled<applied and re.search(OPERATION+r'.{0,30}'+re.escape(applied.isoformat()),q):
                    evidence=[p,*own];rule='located_sampling_date_before_tillage_date';break
    if rule:
        row.update(pre_intervention_tillage_timing=True,intervention_applied_before_sampling=False,
                   tillage_timing_rule=rule,tillage_timing_evidence=evidence,
                   tillage_timing_arm_id=arm.get('arm_id'))
    row['tillage_timing_search_status']='matched' if rule else 'unresolved'
    return row
