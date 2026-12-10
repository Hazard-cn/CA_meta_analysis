"""P4: copied v5.11 gate/flags/derivations plus v6 identity and scope adapters."""
import copy
import itertools
import re
from collections import defaultdict
from .legacy.assembly_io import csv_write, scope_guard
from .legacy.gate import build_pairs, compute_tiers, independent_n, sd_value, mean_issues
from .legacy.flag_rules import emit, FLAGS
from .legacy.coordinates import printed_coordinates
from .legacy.derived_fields import annual_n
from .checks import standardized, number
from .canonical import canonical_key, normalize_row, key_values, KEY_FIELDS, broad_projection
from .comparisons import generate_comparisons
from .crop_scope import eligibility
from .util import PROVISIONAL, write, digest, allowed

CORE = ('papers','experiments','treatment_arms','comparisons','observations')

def exclusion(grid, arm, inv):
    if grid.get('target_outcome_eligible') is False:return grid.get('scope_exclusion_rule','out_outcome')
    if grid.get('supporting_variable')=='bulk_density' or grid.get('outcome_metric')=='bulk_density':return 'SUPPORTING_BD_NOT_TARGET'
    if inv['paper'].get('study_design_class') not in ('field_experiment','field_trial','on_farm_experiment','field_study'):return 'NON_FIELD_STUDY'
    if arm.get('reference_plot') or arm.get('arm_estimand_type')=='natural_reference':return 'NON_CROPPED_REFERENCE'
    if eligibility(grid)=='non_target':return 'NON_TARGET_CROP'
    if re.search(r'\b(?:potato|cassava|sugarcane)\b',str(grid.get('crop_name','')),re.I):return 'NON_TARGET_CROP'
    if grid.get('pre_intervention_tillage_timing') is True or grid.get('intervention_applied_before_sampling') is False:return 'out_pretreatment'
    timing=' '.join(str(grid.get(k) or '') for k in ('timepoint_within_year','season_label'))
    if grid.get('is_baseline_zero') is True or re.search(r'pre[ -]?(?:treatment|tillage)|\binitial point\b|before (?:the )?(?:treatment|tillage)',timing,re.I) or ('baseline' in timing.casefold() and not re.search(r'\bto\b|\brate\b|\bchange\b|\bsince\b',timing,re.I)):return 'out_pretreatment'
    domain=grid.get('outcome_domain');metric=grid.get('outcome_metric','')
    text=' '.join(str(grid.get(k,'')) for k in ('outcome_metric','outcome_name_reported','measurement_basis')).casefold().replace('_',' ')
    if domain not in ('Yield','SOC','MBC','SWC','CE/SCE/CO2','Cost','NUE','WUE','Runoff'):return 'out_outcome'
    if domain=='SOC' and grid.get('carbon_pool') not in ('bulk_soil','unclear',''):return 'out_outcome_SOC_fraction_or_bound'
    if domain=='SOC' and metric not in ('soc_concentration','soc_stock'):return 'out_outcome_SOC_nonabsolute_or_undefined'
    if domain=='CE/SCE/CO2' and re.search(r'\b(?:nee|gpp|reco)\b|ecosystem (?:exchange|respiration)|gross primary productivity',text):return 'out_outcome_ecosystem_CO2'
    if 'wfps' in text or 'water filled pore' in text:return 'WFPS_EXCLUDED'
    if 'depletion' in text:return 'SIGNED_DEPLETION_EXCLUDED'
    if domain=='Yield' and (metric not in ('grain_dry','grain_moisture_std','grain_yield') or any(t in text for t in ('equivalent','straw','stover','biomass','silage','relative change'))):return 'NON_TARGET_OUTCOME'
    if domain=='WUE' and metric in ('WUE_biomass','unclear'):return 'NON_GRAIN_OR_UNDEFINED_WUE'
    return ''

def block_key(row, with_arm=True):
    return canonical_key(row,with_arm,dates=False)

def inherit_members(target,members):
    for member in members:
        for code in member.get('flag_codes',[]):emit(target,code)
        for code,reasons in member.get('flag_reasons',{}).items():
            for reason in reasons:emit(target,code,reason)
    target['local_validation_errors']=list(dict.fromkeys(str(e) for m in members for e in m.get('local_validation_errors',[])))

def dedup_dates(values):
    dedup={}
    for row in values:
        key=(row['timepoint_scope'],row['timepoint_within_year'])
        if key not in dedup:dedup[key]=copy.deepcopy(row)
        else:
            old=dedup[key];old.setdefault('duplicate_observation_ids',[]).append(row['arm_observation_id'])
            inherit_members(old,[old,row])
            if any(old.get(k)!=row.get(k) for k in ('mean_value','mean_standard','uncertainty_value','sd_standard')):
                old['value_conflict']=True;emit(old,'H05','Conflicting observations on the same arm and date')
    return list(dedup.values())

def date_block(values,comparison):
    dates=dedup_dates(values);block=copy.deepcopy(dates[0]);members=[]
    for r in dates:
        member={'observation_id':r['arm_observation_id'],'date':r['timepoint_within_year']}
        for k in ('mean_value','mean_standard','unit_reported','uncertainty_value','uncertainty_type','sd_standard',
                  'flag_codes','flag_reasons','local_validation_errors','source_artifact','provenance','duplicate_observation_ids'):
            member[k]=copy.deepcopy(r.get(k,[] if k in ('flag_codes','local_validation_errors','provenance') else {} if k=='flag_reasons' else None))
        member['independent_n']=r.get('resolved_independent_n')
        member['n_evidence']={k:copy.deepcopy(v) for k,v in r.items() if k.startswith('n_') or k.startswith('independent_n') or k in ('resolved_independent_n','uncertainty_n_scope','uncertainty_n_quote')}
        members.append(member)
    block.update(arm_observation_id='block:'+digest([comparison.get('comparison_id'),[r['arm_observation_id'] for r in dates]])[:24],
        timepoint_scope='repeated_measures',timepoint_within_year='repeated_measures',mean_value=None,mean_standard=None,
        uncertainty_value=None,sd_standard=None,variance_standard=None,mean_status='not_applicable_repeated_measures_series',
        error_status='not_applicable',scalar_effect_available=False,repeated_measurements=members,
        block_member_observation_ids=[r['arm_observation_id'] for r in values])
    inherit_members(block,dates)
    if len({r.get('resolved_independent_n') for r in dates})>1:emit(block,'W03','Member dates have different resolved independent n; see member n_evidence')
    return block

def pair_rows(rows,comparison=None):
    """Choose the temporal representation jointly for (T,C,non-date key)."""
    comparison=comparison or {};grouped=defaultdict(lambda:defaultdict(list));result=[]
    armids=(comparison.get('treatment_arm_id'),comparison.get('control_arm_id'))
    for row in rows:
        if row.get('target_crop_eligible') is False or row.get('target_outcome_eligible') is False or row.get('duplicate_of'):continue
        if comparison and row['arm_id'] not in armids:continue
        grouped[block_key(broad_projection(row,comparison),False)][row['arm_id']].append(row)
    for group in grouped.values():
        sides=[group.get(a,[]) for a in armids] if comparison else list(group.values())
        seasonal=[[r for r in side if r['timepoint_scope']=='seasonal_aggregate'] for side in sides]
        dated=[[r for r in side if r['timepoint_scope'] in ('date','single_date_in_season','repeated_measures')] for side in sides]
        if all(seasonal):
            for values in seasonal:result.extend(dedup_dates(values))
        elif all(dated):
            keys=[{r['timepoint_within_year'] for r in side} for side in dated]
            single=all(len(k)==1 for k in keys) and len(set.union(*keys))==1
            for values in dated:
                if single:
                    for r in dedup_dates(values):r.update(timepoint_scope='single_date_in_season',scalar_effect_available=True);result.append(r)
                else:result.append(date_block(values,comparison))
        else:
            # Keep unmatched source rows visible in diagnostics, without
            # manufacturing a seasonal/date join or a repeated empty scalar.
            for values in sides:result.extend(dedup_dates(values))
    return result

def assemble(pid,inv,rows,folder):
    inv=copy.deepcopy(inv)
    for exp in inv['experiments']:
        lat,lon,errors=printed_coordinates(exp.get('metadata',{}))
        exp.update(latitude=lat,longitude=lon,coordinate_conversion_errors=errors)
        exp['sites']=[]
    for site in inv.get('site_registry',[]):
        lat,lon,errors=printed_coordinates(site.get('metadata',{}))
        site.update(latitude=lat,longitude=lon,coordinate_conversion_errors=errors,
                    coordinate_precision='reported' if not errors else 'unclear')
        for exp in inv['experiments']:
            if exp['experiment_id']==site.get('experiment_id') or exp['experiment_id'] in site.get('experiment_ids',[]): exp['sites'].append(site)
    for arm in inv['treatment_arms']:
        arm['annual_n_kg_ha']=annual_n(arm.get('metadata',{}))
    arms={a['arm_id']:a for a in inv['treatment_arms']}
    exps={e['experiment_id']:e for e in inv['experiments']}
    sites={s['site_id']:s for s in inv.get('site_registry',[])}
    inv['comparisons'],excluded_contrasts=generate_comparisons(inv)
    inv['comparisons_generated']=True
    excluded=[]
    for row in rows:
        arm=arms[row['arm_id']];exp=exps[row['experiment_id']]
        normalize_row(row,arm)
        row['site_name_reported']=sites.get(row.get('site_id'),{}).get('site_name') or exp.get('site_name','')
        n,code=independent_n(row,arm,exp)
        if code:emit(row,code)
        row.update(standardized(row,row,validated_n=n))
        if row.get('mean_status')=='read' and row['mean_standard'] is None:
            emit(row,'R04' if number(row.get('mean_value')) else 'H02','No normalized mean; raw value and unit retained')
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
    link_duplicates(rows)
    for row in rows:mean_issues(row)
    selected=[];pairs=[]
    for comp in inv['comparisons']:
        current=pair_rows(rows,comp)
        for pair in build_pairs(pid,{**inv,'comparisons':[comp]},current):
            pair['pair_id']=f'{pid}:pair:{len(pairs)+1}';pairs.append(pair)
        selected.extend(current)
    represented={r['arm_observation_id'] for r in selected}|{i for r in selected for i in r.get('block_member_observation_ids',[])}|{i for r in selected for i in r.get('duplicate_observation_ids',[])}
    selected.extend(copy.deepcopy(r) for r in rows if r['arm_observation_id'] not in represented and not r.get('duplicate_of') and r.get('target_outcome_eligible') is not False and r.get('target_crop_eligible') is not False)
    unique={}
    for r in selected:
        old=unique.get(r['arm_observation_id'])
        # An orphan copy from another comparison must not erase the temporal
        # decision of a real one-date pair using this same source observation.
        if old is None or not (old['timepoint_scope']=='single_date_in_season' and r['timepoint_scope']=='date'):
            unique[r['arm_observation_id']]=r
    selected=list(unique.values())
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
        comp=next(c for c in inv['comparisons'] if c['comparison_id']==pair['comparison_id'])
        for key in ('comparison_class','figure1_subcategory','components_changed','management_differences','management_unknown_fields','management_conflict_fields','management_states','rule_codes'):
            pair[key]=comp[key]
        pair['temporal_aggregation']=treatment['temporal_aggregation'];pair['factor_aggregation']=treatment['factor_aggregation']
        pair['input_modes']=sorted({treatment.get('input_mode','live'),control.get('input_mode','live')})
        if pair['timepoint_scope']=='repeated_measures':
            td={r['date']:r for r in treatment.get('repeated_measurements',[])};cd={r['date']:r for r in control.get('repeated_measurements',[])}
            pair['aligned_timepoints']=[{'date':d,'treatment':td[d],'control':cd[d]} for d in sorted(td.keys()&cd.keys())]
            pair['unmatched_dates']={'treatment':sorted(td.keys()-cd.keys()),'control':sorted(cd.keys()-td.keys())}
        if treatment.get('unit_standard') is None and norm_unit(treatment)==norm_unit(control) and norm_unit(treatment):
            pair['same_raw_unit_ratio_compatible']=True
            emit(pair,'R04','Same reported raw units; canonical conversion unresolved')
        if any(r.get('crop_scope')=='unclear' or not r.get('crop_phase') or r.get('crop_phase')=='unclear' for r in (treatment,control)):
            emit(pair,'R17','Crop/phase matching unresolved')
        pair['clean_analysis_filter']=comp['comparison_class'] in ('in_strict','in_broad_joint')
        pair['treatment_stratum_identity']={k:treatment.get(k) for k in ('crop_sequence_key','stratum_dimensions','stratum_id','stratum_label_reported','crop_phase','source_panel_id','source_panel_pairing_key','stratum_identity_status')}
        pair['control_stratum_identity']={k:control.get(k) for k in ('crop_sequence_key','stratum_dimensions','stratum_id','stratum_label_reported','crop_phase','source_panel_id','source_panel_pairing_key','stratum_identity_status')}
        pair['cross_stratum']=key_values(treatment)!=key_values(control)
        pair['supported_broad_component_difference']=pair['cross_stratum'] and comp['comparison_class']=='in_broad_joint' and key_values(broad_projection(treatment,comp))==key_values(broad_projection(control,comp))
        blockers=[]
        if pair['timepoint_scope']=='repeated_measures' and not pair['aligned_timepoints']:blockers.append('no_aligned_dates')
        if comp['comparison_class'] not in ('in_strict','in_broad_joint'):blockers.append(comp['comparison_class'])
        if any(r.get('stratum_identity_status')=='unknown' for r in (treatment,control)):blockers.append('unknown_stratum')
        if pair['cross_stratum'] and not pair['supported_broad_component_difference']:blockers.append('inequivalent_stratum')
        if blockers:
            emit(pair,'H12','Scientific pairing blocker: '+','.join(blockers));pair['clean_analysis_filter']=False
        pair['scientific_pairing_blockers']=blockers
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
    write(folder/'excluded_contrasts.json',excluded_contrasts)
    write(folder/'unpaired_observations_diagnostic.json',unpaired_diagnostics(selected,pairs,inv['comparisons']))
    return core,pairs


def norm_unit(row):
    return re.sub(r'\s+','',str(row.get('unit_reported',''))).replace('−','-')

def link_duplicates(rows):
    tables=defaultdict(list)
    for row in rows:
        if row.get('data_location_type')=='table':tables[canonical_key(row)].append(row)
    for row in rows:
        if row.get('data_location_type')!='figure':continue
        choices=tables.get(canonical_key(row),[])
        if len(choices)==1:
            table=choices[0]
            row['duplicate_of']=table['arm_observation_id'];row['duplicate_resolution_rule']='prefer_table_same_scientific_cell'
            table.setdefault('duplicate_observation_ids',[]).append(row['arm_observation_id'])
            emit(row,'I02');emit(table,'I02')

def unpaired_diagnostics(rows,pairs,comparisons):
    paired={p[k] for p in pairs for k in ('treatment_observation_id','control_observation_id')};out=[]
    for row in rows:
        if row['arm_observation_id'] in paired:continue
        partners={c['control_arm_id'] if c['treatment_arm_id']==row['arm_id'] else c['treatment_arm_id'] for c in comparisons if row['arm_id'] in (c['treatment_arm_id'],c['control_arm_id'])}
        candidates=[r for r in rows if r['arm_id'] in partners]
        a=key_values(row);nearest=[]
        for candidate in candidates:
            b=key_values(candidate);diff=[k for k in KEY_FIELDS if a[k]!=b[k]]
            nearest.append((len(diff),candidate['arm_observation_id'],diff,b))
        nearest.sort(key=lambda x:(x[0],x[1]));best=nearest[0] if nearest else None
        out.append({'observation_id':row['arm_observation_id'],'arm_id':row['arm_id'],
                    'first_mismatching_key_field':best[2][0] if best and best[2] else 'ambiguous_duplicate_identity' if best else 'no_comparable_arm_observation' if partners else 'no_eligible_comparison',
                    'nearest_observation_id':best[1] if best else None,'mismatching_fields':best[2] if best else [],'key':a,'nearest_key':best[3] if best else None})
    return out
