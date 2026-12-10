"""Parsed scientific keys shared by input modes and the assembler."""
import re
from .outcomes import canonical_outcome
from .rescope_article import norm, crop_norm
from .checks import units

def parse_depth(text):
    s=norm(text);m=re.search(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*(cm|m)\b',s)
    if m:
        c=100 if m[3]=='m' else 1
        return {'depth_kind':'interval_cm','soil_depth_top_cm':float(m[1])*c,'soil_depth_bottom_cm':float(m[2])*c}
    m=re.fullmatch(r'(?:at\s+)?(\d+(?:\.\d+)?)\s*(cm|m)(?:\s+depth)?',s)
    if m:return {'depth_kind':'point_cm','sensor_depth_cm':float(m[1])*(100 if m[2]=='m' else 1),'soil_depth_top_cm':None,'soil_depth_bottom_cm':None}
    return {'depth_kind':'unspecified','soil_depth_top_cm':None,'soil_depth_bottom_cm':None}

def temporal(row):
    if row.get('temporal_aggregation'):return row['temporal_aggregation']
    years=re.findall(r'\b(?:19|20)\d{2}\b',str(row.get('measurement_year','')))
    if row.get('aggregation_level')=='multi_year_mean' or (len(set(years))>1 and row.get('is_marginal_mean')):return 'multi_year_mean'
    if 'cumulative' in str(row.get('aggregation_level','')):return 'study_period_cumulative'
    return 'single_year' if len(set(years))==1 else 'unclear'

def basis_keys(row):
    text=norm(row.get('measurement_basis',''))
    esm=row.get('equivalent_soil_mass_Mg_ha')
    mass='ESM' if esm is not None or (re.search(r'equivalent soil mass|\besm\b',text) and not re.search(r'no equivalent|not.*equivalent',text)) else 'fixed_depth'
    yield_basis='dry' if 'dry' in text and row.get('outcome_domain')=='Yield' else 'moisture_standard' if 'moisture' in text and row.get('outcome_domain')=='Yield' else ''
    return mass,esm,yield_basis

def normalize_row(row,arm=None):
    arm=arm or {}; row.setdefault('normalization_original',{})
    for k in ('outcome_metric','carbon_pool','carbon_pool_label','measurement_year','season_label','timepoint_within_year','measurement_basis','crop_name'):
        row['normalization_original'].setdefault(k,row.get(k))
    raw_metric=row.get('outcome_metric') or row.get('outcome_name_reported','')
    domain=row.get('outcome_domain','')
    if domain=='MBC':
        unit=units(domain,raw_metric,row.get('unit_reported',''))[0] or ''
        metric='mbc_stock' if '/ha' in unit else 'mbc_concentration' if '/kg' in unit else raw_metric
    else:
        mapped=canonical_outcome(raw_metric,row.get('measurement_basis',''),domain,row.get('carbon_pool',''),row.get('carbon_pool_label',''))
        metric=mapped['outcome_metric'] if mapped['outcome_domain']==domain else raw_metric
    row['outcome_metric']=metric
    pool=row.get('carbon_pool')
    if domain=='SOC':
        if pool in ('bulk','whole_soil','total_soc','bulk_soil'):row['carbon_pool']='bulk_soil';row['carbon_pool_label']=''
        elif not pool or pool=='not_applicable':
            mapped=canonical_outcome(row.get('outcome_name_reported') or metric,row.get('measurement_basis',''),domain)
            row['carbon_pool']=mapped['carbon_pool'];row['carbon_pool_label']=mapped['carbon_pool_label']
    else:row['carbon_pool']='not_applicable';row['carbon_pool_label']=''
    row.setdefault('timepoint_scope','unspecified')
    tp=norm(row.get('timepoint_within_year',''))
    if tp in ('','annual','harvest','mean','overall','study period','average','seasonal','season') or tp in {norm(row.get('measurement_year')),norm(row.get('season_label'))}:
        row['timepoint_within_year']=''
    if row['timepoint_scope']=='unspecified':row['timepoint_scope']='date' if row.get('timepoint_within_year') else 'seasonal_aggregate'
    if row.get('soil_depth_top_cm') is not None and row.get('soil_depth_bottom_cm') is not None:row.setdefault('depth_kind','interval_cm')
    else:row.setdefault('depth_kind','unspecified')
    row['temporal_aggregation']=temporal(row)
    over=row.get('marginal_over_factors',arm.get('marginal_over_factors')) or []
    row['factor_aggregation']='pooled_sites' if set(over)&{'site','experiment'} else 'marginal_mean' if arm.get('arm_estimand_type')=='marginal_mean' else 'factorial_cell' if arm.get('arm_estimand_type')=='factorial_cell' else 'unclear'
    sequence=(arm.get('metadata') or {}).get('crop_sequence') or (arm.get('management') or {}).get('crop_sequence') or []
    row['crop_sequence_key']=tuple(crop_norm(c).replace('corn','maize') for c in sequence)
    row.setdefault('stratum_dimensions',{})
    panel=norm(row.get('source_panel_pairing_key',''));time=norm(row.get('timepoint_within_year',''))
    if panel and time and panel in time and re.search(r'\b(?:19|20)\d{2}\b|january|february|march|april|may|june|july|august|september|october|november|december',panel):
        row['panel_key_role']='timepoint';row['stratum_dimensions'].pop('figure_panel',None)
    row['stratum_identity_status']='resolved' if row.get('stratum_dimensions') or sequence or row.get('stratum_id') or row.get('stratum_label_reported') or (row.get('crop_name') and row.get('crop_phase') not in (None,'','unclear')) else 'unknown'
    return row

KEY_FIELDS=('experiment_id','site_id','canonical_crop','crop_phase','year_key','season_key','timepoint_key',
            'depth_kind','soil_depth_top_cm','soil_depth_bottom_cm','sensor_depth_cm','outcome_domain','outcome_metric','carbon_pool','carbon_pool_label',
            'basis_tuple','temporal_aggregation','factor_aggregation','crop_sequence_key','non_tillage_strata','unit_key','panel_key')

def stratum_text(value,row):
    """Remove only depth/basis information already represented by strict keys."""
    value=norm(value)
    if row.get('depth_kind') in ('interval_cm','point_cm'):
        def redundant_depth(m):
            depth=parse_depth(m.group().replace('_',' ').replace('=',' '))
            return '' if all(depth.get(k)==row.get(k) for k in ('depth_kind','soil_depth_top_cm','soil_depth_bottom_cm','sensor_depth_cm')) else m.group()
        value=re.sub(r'(?:depth[ _]cm\s*=\s*)?\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\s*(?:cm|m)\b',redundant_depth,value)
        # Explicit depth_cm notation without a trailing unit.
        value=re.sub(r'depth_cm\s*=\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)',lambda m:'' if (float(m[1]),float(m[2]))==(row.get('soil_depth_top_cm'),row.get('soil_depth_bottom_cm')) else m.group(),value)
    parts=[]
    for part in re.split(r';|\|',value):
        part=part.strip(' ;,')
        if not part or part in ('depth','soil depth','soil layer','layer'):continue
        if part in ('whole soil','bulk soil','whole soil layer') and row.get('carbon_pool')=='bulk_soil':continue
        if part in ('equivalent soil mass','esm') and basis_keys(row)[0]=='ESM':continue
        if part in ('fixed depth','equivalent soil depth') and basis_keys(row)[0]=='fixed_depth':continue
        parts.append(part)
    return ' | '.join(sorted(set(parts)))

def key_values(row,dates=True):
    crop=crop_norm(row.get('crop_name','')).replace('corn','maize')
    crop=re.sub(r'\b(?:winter|spring)\s+','',crop)
    dims=row.get('stratum_dimensions') or {}
    # Unparsed subgroup text cannot silently create or erase a distinct factor.
    strata=[]
    for k,v in dims.items():
        if k in ('depth_cm','tillage') or v in ('',None):continue
        value=norm(v)
        if k in ('reported_stratum','reported_subgroup'):
            value=stratum_text(value,row)
            if not value:continue
        strata.append((k,value))
    for k in ('stratum_id','stratum_label_reported'):
        value=stratum_text(row.get(k,''),row)
        if value:strata.append((k,value))
    strata=tuple(sorted(strata))
    if row.get('pair_stratum_status')=='unresolved_multisite':strata+=(('unresolved',row['arm_observation_id']),)
    values={k:row.get(k) for k in KEY_FIELDS}
    values.update(canonical_crop=crop,year_key=norm(row.get('measurement_year')),season_key=norm(row.get('season_label')),
                  timepoint_key=norm(row.get('timepoint_within_year')) if dates else '',basis_tuple=basis_keys(row),non_tillage_strata=strata,
                  unit_key=row.get('unit_standard') or ('raw:'+norm(row.get('unit_reported',''))),
                  panel_key=(dims.get('figure_panel_residual','') if row.get('single_tillage_sibling_panel') else '' if row.get('panel_key_role')=='timepoint' else row.get('source_panel_pairing_key','')))
    return {k:'' if v is None else v for k,v in values.items()}

def canonical_key(row,with_arm=True,dates=True):
    v=key_values(row,dates)
    return tuple(v[k] for k in KEY_FIELDS)+((row.get('arm_id'),) if with_arm else ())

def broad_projection(row,comparison):
    """Only explicit supported CA-component differences may relax their own key."""
    if comparison.get('comparison_class')!='in_broad_joint':return row
    r=dict(row);dims=dict(row.get('stratum_dimensions') or {})
    proven=[]
    if 'CR' in comparison.get('components_changed',[]):
        r['crop_sequence_key']=()
        for k in ('cropping_system','crop_system','rotation','crop_sequence'):
            if dims.get(k):proven.append(norm(dims.pop(k)))
        # Some saved rows encode the same typed rotation factor in a legacy
        # label and ID instead of dimensions. Only a wholly component-specific
        # phrase, corroborated by the arm's CR state, can be relaxed.
        label=norm(row.get('stratum_label_reported',''))
        side='treatment' if row.get('arm_id')==comparison.get('treatment_arm_id') else 'control'
        state=comparison.get('management_states',{}).get(side,{}).get('CR')
        crop=r'(?:maize|corn|wheat|rice|barley|soybean|soybeans|oat|oats|sorghum|millet|fallow)'
        crop_list=crop+r'(?:\s*(?:and|or|[-/,])\s*'+crop+r')*'
        mono=bool(re.fullmatch(r'(?:monoculture|continuous (?:cropping|crop|cultivation))(?: of)?\s+'+crop_list,label))
        rotation=bool(re.fullmatch(r'(?:(?:yearly|annual|crop|cereal)\s+)?rotation(?: of)?\s+'+crop_list,label))
        if (mono and state=='no') or (rotation and state=='yes'):
            proven.append(label)
            ident=norm(row.get('stratum_id',''))
            if re.fullmatch(r'(?:stratum[_ -])?rotation[_ -](?:mono|monoculture|rot|rotation)',ident):proven.append(ident)
    if 'RR' in comparison.get('components_changed',[]):
        for k in ('residue','residue_management'):
            if dims.get(k):proven.append(norm(dims.pop(k)))
    # Only remove whole, independently typed component tokens, never arbitrary
    # free-text strata or accompanying site/subgroup labels.
    for k in ('stratum_id','stratum_label_reported'):
        value=norm(row.get(k,''))
        for token in proven:
            value=re.sub(r'(?<!\w)'+re.escape(token)+r'(?!\w)','',value)
        r[k]=value.strip(' ;,|')
    r['stratum_dimensions']=dims
    return r
