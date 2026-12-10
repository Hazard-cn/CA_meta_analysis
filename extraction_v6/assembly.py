"""P4: copied v5.11 gate/flags/derivations plus v6 identity and scope adapters."""
import copy
import itertools
import re
from collections import defaultdict
from .legacy.assembly_io import csv_write, scope_guard
from .legacy.gate import build_pairs, compute_tiers, independent_n, sd_value
from .legacy.flag_rules import emit, FLAGS
from .legacy.coordinates import printed_coordinates
from .legacy.derived_fields import annual_n
from .checks import standardized
from .crop_scope import eligibility
from .util import PROVISIONAL, write, digest, allowed

CORE = ('papers','experiments','treatment_arms','comparisons','observations')

def exclusion(grid, arm, inv):
    if grid.get('supporting_variable')=='bulk_density': return 'SUPPORTING_BD_NOT_TARGET'
    if inv['paper']['study_design_class']=='observational_survey': return 'SURVEY_DEFERRED'
    if arm['reference_plot'] or arm['arm_estimand_type']=='natural_reference': return 'NON_CROPPED_REFERENCE'
    if eligibility(grid)=='non_target': return 'NON_TARGET_CROP'
    text=' '.join(str(grid.get(k,'')) for k in ('outcome_metric','measurement_basis')).casefold().replace('_',' ')
    if 'wfps' in text or 'water filled pore' in text: return 'WFPS_EXCLUDED'
    if 'depletion' in text: return 'SIGNED_DEPLETION_EXCLUDED'
    if grid['outcome_domain']=='Yield' and grid['outcome_metric'] not in ('grain_dry','grain_moisture_std','grain_yield'):
        return 'NON_TARGET_OUTCOME'
    return ''

def block_key(row, with_arm=True):
    fields=('experiment_id','site_id','outcome_domain','outcome_metric','carbon_pool','carbon_pool_label',
            'measurement_year','season_label','soil_depth_top_cm','soil_depth_bottom_cm','crop_name','crop_phase',
            'measurement_basis','is_marginal_mean','unit_standard')
    return tuple(str(row.get(k,'')) for k in fields)+((row['arm_id'],) if with_arm else ())

def pair_rows(rows):
    """Retain original dated rows; assemble one non-pooled block placeholder per arm."""
    grouped=defaultdict(list)
    for row in rows:
        if row.get('target_crop_eligible') is False or row.get('target_outcome_eligible') is False: continue
        grouped[block_key(row)].append(row)
    result=[]
    for values in grouped.values():
        seasonal=[r for r in values if r['timepoint_scope']=='seasonal_aggregate']
        if seasonal:
            selected=seasonal
        elif any(r['timepoint_scope'] in ('date','repeated_measures') for r in values):
            dates=[r for r in values if r['timepoint_scope'] in ('date','repeated_measures')]
            block=copy.deepcopy(dates[0])
            block.update(arm_observation_id='block:'+digest([r['arm_observation_id'] for r in dates])[:24],
                timepoint_scope='repeated_measures',timepoint_within_year='repeated_measures',
                mean_value=None,mean_standard=None,uncertainty_value=None,sd_standard=None,variance_standard=None,
                mean_status='not_applicable',error_status='not_applicable',
                repeated_measurements=[{'observation_id':r['arm_observation_id'],'date':r['timepoint_within_year'],
                    'mean_value':r['mean_value'],'mean_standard':r['mean_standard'],'unit_reported':r['unit_reported'],
                    'uncertainty_value':r['uncertainty_value'],'uncertainty_type':r['uncertainty_type']} for r in dates],
                block_member_observation_ids=[r['arm_observation_id'] for r in dates])
            selected=[block]
        else:
            selected=values
        # Duplicate sources are retained in observations but cannot multiply comparisons.
        dedup={}
        for row in selected:
            key=(row['timepoint_scope'],row['timepoint_within_year'])
            if key not in dedup: dedup[key]=copy.deepcopy(row)
            else:
                old=dedup[key]
                old.setdefault('duplicate_observation_ids',[]).append(row['arm_observation_id'])
                if old.get('mean_standard')!=row.get('mean_standard') or old.get('sd_standard')!=row.get('sd_standard'):
                    old['value_conflict']=True
        result.extend(dedup.values())
    return result

def assemble(pid,inv,rows,folder):
    inv=copy.deepcopy(inv)
    for exp in inv['experiments']:
        lat,lon,errors=printed_coordinates(exp['metadata'])
        exp.update(latitude=lat,longitude=lon,coordinate_conversion_errors=errors)
        exp['sites']=[]
    for site in inv.get('site_registry',[]):
        lat,lon,errors=printed_coordinates(site['metadata'])
        site.update(latitude=lat,longitude=lon,coordinate_conversion_errors=errors,
                    coordinate_precision='reported' if not errors else 'unclear')
        for exp in inv['experiments']:
            if exp['experiment_id']==site['experiment_id']: exp['sites'].append(site)
    for arm in inv['treatment_arms']:
        arm['annual_n_kg_ha']=annual_n(arm['metadata'])
    arms={a['arm_id']:a for a in inv['treatment_arms']}
    exps={e['experiment_id']:e for e in inv['experiments']}
    sites={s['site_id']:s for s in inv.get('site_registry',[])}
    excluded=[]
    for row in rows:
        arm=arms[row['arm_id']];exp=exps[row['experiment_id']]
        row['site_name_reported']=sites.get(row.get('site_id'),{}).get('site_name') or exp.get('site_name','')
        n,code=independent_n(row,arm,exp)
        if code:emit(row,code)
        row.update(standardized(row,row,validated_n=n))
        if row.get('mean_status')=='read' and row['mean_standard'] is None:
            emit(row,'H02','No finite normalized mean is available; see unit/basis findings')
        _,code=sd_value(row,n)
        if code:emit(row,code)
        if eligibility(row)=='conflict':emit(row,'H12','Sampled crop/phase conflicts with structured scope or ambiguous rotation text')
        reason=exclusion(row,arms[row['arm_id']],inv)
        if reason:
            row.update(target_outcome_eligible=False,scope_exclusion_rule=reason)
            excluded.append({'paper_id':pid,'cell_id':row['cell_id'],'rule_code':reason})
        else:
            scope_guard(row)
        row.update(**{k:v for k,v in PROVISIONAL.items() if k!='defaults'})
    selected=pair_rows(rows)
    pairs=build_pairs(pid,inv,selected)
    byid={r['arm_observation_id']:r for r in selected}
    for pair in pairs:
        treatment=byid[pair['treatment_observation_id']]
        control=byid[pair['control_observation_id']]
        for k in ('outcome_metric','carbon_pool','carbon_pool_label','timepoint_scope','crop_phase'):
            pair[k]=treatment[k]
        pair['unit_standard']=treatment['unit_standard']
        for side,row in (('treatment',treatment),('control',control)):
            pair[side+'_mean_standard']=row['mean_standard']
            pair[side+'_sd_standard']=row['sd_standard']
            pair[side+'_variance_standard']=row['variance_standard']
            if 'repeated_measurements' in row: pair[side+'_repeated_measurements']=row['repeated_measurements']
        if pair['timepoint_scope']=='repeated_measures':
            pair['timepoint']='repeated_measures'
            pair['scalar_effect_available']=False
        else: pair['scalar_effect_available']=True
        if any(not r.get('cell_binding_checked') for r in (treatment,control)):
            pair['flag_codes']=sorted(set(pair['flag_codes'])|{'H01','H12'})
            pair['flag_reasons'].setdefault('H12',[]).append('v6 source cell binding unresolved')
        # Every candidate with an unknown crop/phase remains explicitly review-only.
        if any(r['crop_scope']=='unclear' or not r['crop_phase'] or r['crop_phase']=='unclear' for r in (treatment,control)):
            pair['flag_codes']=sorted(set(pair['flag_codes'])|{'H12'})
            pair['flag_reasons'].setdefault('H12',[]).append('Crop/phase matching unresolved')
        pair.update(compute_tiers(pair['flag_codes']))
        pair['mean_blockers']=[code for code in pair['flag_codes'] if FLAGS[code]['blocks']=='effect']
        pair.update(**{k:v for k,v in PROVISIONAL.items() if k!='defaults'})
    core={'papers':[{'paper_id':pid,**inv['paper']}], 'observations':rows}
    for group in ('experiments','treatment_arms','comparisons'):
        core[group]=[{'paper_id':pid,**r} for r in inv[group]]
    for records in core.values():
        for row in records: row.update(**{k:v for k,v in PROVISIONAL.items() if k!='defaults'})
    for name, records in core.items():
        csv_write(allowed(folder/'five_core_tables'/(name+'.csv')),records,fields=None if records else ['paper_id','scope_status','source_accuracy_verified','analysis_ready'])
    csv_write(allowed(folder/'level1_pairs.csv'),pairs,fields=None if pairs else ['pair_id','paper_id','scope_status'])
    write(folder/'core_tables.json',core)
    write(folder/'metadata_registry.json',{'sites':inv.get('site_registry',[]),'metrics':inv.get('metric_registry',[]),**PROVISIONAL})
    write(folder/'pairs.json',pairs)
    write(folder/'pairing_observations.json',selected)
    write(folder/'scope_exclusions.json',{'exclusions':excluded,**PROVISIONAL})
    return core,pairs
