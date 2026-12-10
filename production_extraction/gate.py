"""Conservative Level-1 candidate gate; no effect estimation or source-accuracy claim."""
import copy,math,re,unicodedata
from collections import defaultdict
from common import packed

def norm(v):
    return re.sub(r'\s+',' ',unicodedata.normalize('NFKC',str('' if v is None else v)).strip().casefold())

def unit_info(unit):
    u=norm(unit).replace('−','-').replace('–','-').replace('^','').replace(' ','').replace('·','').replace('⁻','-')
    if str(unit).strip().startswith('Mg') and u in ('mg/ha','mgha-1'):return 'Mg/ha',1
    groups=[('Mg/ha',1,{'t/ha','tha-1','tonne/ha','tonnes/ha'}),('Mg/ha',.001,{'kg/ha','kgha-1'}),('g/kg',1,{'g/kg','gkg-1'}),('g/kg',.001,{'mg/kg','mgkg-1'}),('mm',1,{'mm'}),('mm',10,{'cm'})]
    for canonical,factor,aliases in groups:
        if u in aliases:return canonical,factor
    return u,1

def identity(r,with_arm=True):
    keys=['experiment_id','pairing_unit_id','site_id','stratum_id','site_name_reported','stratum_label_reported','outcome_domain','outcome_metric','crop_name','measurement_year','season_label','timepoint_within_year','soil_depth_top_cm','soil_depth_bottom_cm','measurement_basis','is_marginal_mean']
    unresolved=(r.get('arm_observation_id'),) if r.get('pair_stratum_status')=='unresolved_multisite' else ()
    return tuple(norm(r.get(k)) for k in keys)+(unit_info(r.get('unit_reported',''))[0],)+unresolved+( (r.get('arm_id'),) if with_arm else () )

def finite(x):return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)

def numeric_located(r):
    if r.get('data_location_type')=='figure':return bool(r.get('visual_locator') and r.get('crop_sha256'))
    if not finite(r.get('mean_value')):return False
    raw=' '.join(p.get('quote','') for p in r.get('provenance',[]) if p.get('quote_match'))
    vals=re.findall(r'(?<![\w.])[-+−]?\d+(?:[,.]\d+)*(?:[eE][-+]?\d+)?',raw)
    for v in vals:
        try:
            f=float(v.replace(',','').replace('−','-'))
            if math.isclose(f,r['mean_value'],rel_tol=1e-8,abs_tol=1e-10):return True
        except ValueError:pass
    return False

def mean_issues(r):
    issues=[]
    if r.get('target_crop_eligible') is False:issues.append('non_target_crop_observation')
    if not finite(r.get('mean_value')) or r.get('mean_status')!='read':issues.append('mean_missing_or_unclear')
    elif r['mean_value']<=0:issues.append('nonpositive_mean_no_logRR')
    if r.get('is_change_score') is not False:issues.append('change_score_or_unknown_no_logRR')
    if r.get('is_baseline_zero') is True:issues.append('explicit_baseline_zero_no_logRR')
    if not r.get('source_evidence_located'):issues.append('source_quote_not_located')
    if not numeric_located(r):issues.append('value_not_bound_to_quote_or_plot')
    if not norm(r.get('unit_reported')) or norm(r.get('unit_reported')) in ('unknown','unclear','not reported'):issues.append('unit_unknown')
    if r.get('value_conflict'):issues.append('duplicate_source_value_conflict')
    if any(re.search(r'ambigu|misalign|shift|conflict|unreadable|unclear.*(unit|arm)|无法|冲突|错位|模糊',norm(x)) for x in r.get('quality_flags',[])):issues.append('unresolved_value_quality_flag')
    if r.get('data_location_type')=='figure':
        lo,hi=r.get('reading_interval_low'),r.get('reading_interval_high')
        if not all(finite(x) for x in [lo,hi,r.get('mean_value')]) or not lo<=r['mean_value']<=hi:issues.append('visual_reading_interval_invalid')
    return issues

def independent_n(r,arm,exp):
    value=r.get('independent_n');unit=r.get('n_unit')
    if value is None and arm.get('core_evidence_located',arm.get('source_evidence_located')):value,unit=arm.get('independent_n'),arm.get('n_unit')
    if not isinstance(value,int) or value<2:return None,'independent_n_missing_or_lt2'
    if unit not in ('plots','farmers','fields','paired_fields'):return None,'n_unit_not_independent'
    if exp.get('experimental_unit')=='subplot' and unit=='plots' and exp.get('n_scope')!='independent_units_per_arm':return None,'split_plot_n_scope_unresolved'
    if exp.get('n_scope') not in ('independent_units_per_arm','independent_pairs'):return None,'n_scope_not_confirmed'
    return value,None

def sd_value(r,n):
    if r.get('uncertainty_scope')=='model_marginal_mean_SEM':return None,'marginal_model_SEM_requires_variance_design_verification'
    value=r.get('uncertainty_value');typ=r.get('uncertainty_type')
    if not finite(value) or value<0 or r.get('error_status')!='read':return None,'dispersion_missing_or_unclear'
    if typ=='SD':return value*unit_info(r['unit_reported'])[1],None
    if typ=='SE':
        if not n:return None,'SE_requires_independent_n'
        return value*math.sqrt(n)*unit_info(r['unit_reported'])[1],None
    return None,'error_type_not_SD_or_SE'

def management_class(a,b,comparison):
    diffs=[];unknown=[]
    for k in sorted(set(a)|set(b)):
        x,y=a.get(k),b.get(k)
        if k=='irrigation_events':
            x=[{z:v for z,v in item.items() if z!='evidence'} for item in (x or [])];y=[{z:v for z,v in item.items() if z!='evidence'} for item in (y or [])]
        if x is None or y is None or x in ('','not_reported','unclear') or y in ('','not_reported','unclear') or x==[] or y==[]:unknown.append(k);continue
        if isinstance(x,list) and isinstance(y,list):equal=sorted(packed(v) for v in x)==sorted(packed(v) for v in y)
        elif isinstance(x,str) and isinstance(y,str):equal=norm(x)==norm(y)
        else:equal=x==y
        if not equal:diffs.append(k)
    if diffs:return 'joint_intervention',diffs,unknown
    if comparison.get('contrast_type')=='joint_intervention' or comparison.get('cointerventions_balanced') is False:return 'joint_intervention',diffs,unknown
    if comparison.get('cointerventions_balanced') is True and comparison.get('common_management_explicitly_reported') is True:return 'tillage_only',diffs,unknown
    return 'unclear',diffs,unknown

def deduplicate(rows):
    groups=defaultdict(list)
    for r in rows:groups[identity(r)].append(copy.deepcopy(r))
    kept=[];duplicates=[]
    for group in groups.values():
        if len(group)==1:kept.extend(group);continue
        # Distinct numeric or dispersion values remain conflicts. Missing error can be filled only by a retained exact source row.
        def precision(r):
            vals=re.findall(r'(?<![\w.])[-+−]?\d+(?:,\d{3})*(?:\.\d+)?', ' '.join(p.get('quote','') for p in r.get('provenance',[]) if p.get('quote_match')))
            resolution=[]
            for v in vals:
                try:
                    raw=v.replace(',','').replace('−','-')
                    if finite(r.get('mean_value')) and float(raw)==r['mean_value']:
                        digits=len(raw.split('.')[1]) if '.' in raw else 0
                        resolution.append(10**(-digits)*unit_info(r['unit_reported'])[1])
                except ValueError:pass
            return min(resolution) if resolution else 0
        def compatible(a,b):
            if not finite(a.get('mean_value')) or not finite(b.get('mean_value')):return a.get('mean_value')==b.get('mean_value')
            af,bf=unit_info(a['unit_reported'])[1],unit_info(b['unit_reported'])[1]
            if 'figure' in (a.get('data_location_type'),b.get('data_location_type')) and not math.isclose(a['mean_value']*af,b['mean_value']*bf,rel_tol=1e-10,abs_tol=1e-10):return False
            if abs(a['mean_value']*af-b['mean_value']*bf)>(precision(a)+precision(b))/2+1e-10:return False
            ae,be=a.get('uncertainty_value'),b.get('uncertainty_value')
            if finite(ae) and finite(be):return a.get('uncertainty_type')==b.get('uncertainty_type') and math.isclose(ae*af,be*bf,rel_tol=1e-8,abs_tol=1e-10)
            return True
        if not all(compatible(a,b) for i,a in enumerate(group) for b in group[i+1:]):
            for r in group:r['value_conflict']=True
            kept.extend(group)
        else:
            order={'table':0,'text':1,'figure':2};group.sort(key=lambda r:(not r.get('source_evidence_located',False),order.get(r.get('data_location_type'),9),precision(r) or float('inf')))
            winner=group[0];winner['duplicate_observation_ids']=[r['arm_observation_id'] for r in group[1:]];kept.append(winner);duplicates.extend(group[1:])
            winner['duplicate_resolution_rule']='compatible_printed_rounding_after_unit_conversion; prefer_table_high_precision; preserve_all_original_receipts'
    return kept,duplicates

def build_pairs(pid,inv,rows):
    arms={a['arm_id']:a for a in inv['treatment_arms']};exps={e['experiment_id']:e for e in inv['experiments']};byarm=defaultdict(list)
    for r in rows:byarm[r['arm_id']].append(r)
    pairs=[]
    for comp in inv['comparisons']:
        a=arms.get(comp['treatment_arm_id']);b=arms.get(comp['control_arm_id']);exp=exps.get(comp['experiment_id'],{})
        if not a or not b:continue
        def comparison_key(r):
            if inv['paper']['study_design_class']!='observational_survey' or not comp.get('core_evidence_located',comp.get('source_evidence_located')):return identity(r,False)
            # Only a single source-declared field/site per arm may be abstracted
            # into the named cross-field comparison. Multi-region surveys retain sites.
            armids=(a['arm_id'],b['arm_id']);sites={x:{(q.get('site_id',''),q.get('site_name_reported','')) for q in byarm[x]} for x in armids}
            registry={s['site_id']:s for s in inv.get('site_registry',[])}
            private=all(len(sites[x])==1 and all(set(registry.get(sid,{}).get('arm_ids',[]))=={x} for sid,name in sites[x]) for x in armids)
            if not private:return identity(r,False)
            view={**r,'site_id':'','site_name_reported':'','pairing_unit_id':comp['comparison_id']}
            return identity(view,False)
        right=defaultdict(list)
        for r in byarm[b['arm_id']]:right[comparison_key(r)].append(r)
        for t in byarm[a['arm_id']]:
            candidates=right.get(comparison_key(t),[])
            for c in candidates:
                errors=mean_issues(t)+mean_issues(c)
                if len(candidates)!=1 or sum(comparison_key(x)==comparison_key(t) for x in byarm[a['arm_id']])!=1:errors.append('ambiguous_duplicate_observation_pair')
                if t['experiment_id']!=comp['experiment_id'] or c['experiment_id']!=comp['experiment_id']:errors.append('experiment_reference_mismatch')
                if a.get('tillage_category') not in ('no_till','reduced_noninversion') or b.get('tillage_category')!='conventional_inversion':errors.append('tillage_contrast_not_confirmed')
                if not all(x.get('core_evidence_located',x.get('source_evidence_located')) for x in (a,b,comp,exp)):errors.append('design_or_treatment_source_not_located')
                tn,te=independent_n(t,a,exp);cn,ce=independent_n(c,b,exp);tsd,ts=sd_value(t,tn);csd,cs=sd_value(c,cn)
                weight=[x for x in [te,ce,ts,cs] if x]
                if comp.get('paired_design') is True or exp.get('design_type')=='paired_observational':weight.append('paired_covariance_unavailable')
                mc,diff,unknown=management_class(a['management'],b['management'],comp)
                factor=unit_info(t['unit_reported'])[1];cfactor=unit_info(c['unit_reported'])[1]
                pair={'pair_id':f'{pid}:pair:{len(pairs)+1}','paper_id':pid,'experiment_id':comp['experiment_id'],'comparison_id':comp['comparison_id'],'treatment_arm_id':a['arm_id'],'control_arm_id':b['arm_id'],'study_design_class':inv['paper']['study_design_class'],'treatment_observation_id':t['arm_observation_id'],'control_observation_id':c['arm_observation_id'],'outcome_domain':t['outcome_domain'],'outcome_metric':t['outcome_metric'],'crop':t['crop_name'],'year':t['measurement_year'],'season':t['season_label'],'timepoint':t['timepoint_within_year'],'soil_depth_top_cm':t['soil_depth_top_cm'],'soil_depth_bottom_cm':t['soil_depth_bottom_cm'],'measurement_basis':t['measurement_basis'],'is_marginal_mean':t['is_marginal_mean'],'unit_standard':unit_info(t['unit_reported'])[0],'treatment_mean_raw':t['mean_value'],'control_mean_raw':c['mean_value'],'treatment_unit_raw':t['unit_reported'],'control_unit_raw':c['unit_reported'],'treatment_mean_standard':t['mean_value']*factor if finite(t['mean_value']) else None,'control_mean_standard':c['mean_value']*cfactor if finite(c['mean_value']) else None,'treatment_n':tn,'control_n':cn,'treatment_sd_standard':tsd,'control_sd_standard':csd,'treatment_variance_standard':tsd**2 if tsd is not None else None,'control_variance_standard':csd**2 if csd is not None else None,'mean_tier_pass':not errors,'weighted_tier_pass':not errors and not weight,'mean_blockers':sorted(set(errors)),'weighted_blockers':sorted(set(errors+weight)),'contrast_class':mc,'management_differences':diff,'management_unknown_fields':unknown,'data_location_type':'figure' if 'figure' in (t.get('data_location_type'),c.get('data_location_type')) else 'table_or_text','treatment_source_type':t.get('data_location_type'),'control_source_type':c.get('data_location_type'),'treatment_provenance':t['provenance'],'control_provenance':c['provenance'],'source_pdf_sha256':t['source_pdf_sha256'],'is_change_score':t['is_change_score'] or c['is_change_score'],'is_baseline_zero':t['is_baseline_zero'] or c['is_baseline_zero'],'shared_control_id':comp['shared_control_id'],'experiment_family_id':exp.get('experiment_family_id'),'repeated_measurement':exp.get('repeated_measurement'),'dependency_handling_required':True,'source_accuracy_verified':False,'analysis_ready':False}
                pair.update(site_id=t.get('site_id',''),site_name_reported=t.get('site_name_reported',''),stratum_id=t.get('stratum_id',''),stratum_label_reported=t.get('stratum_label_reported',''),n_scope=exp.get('n_scope'),experimental_unit=exp.get('experimental_unit'),replicates_per_treatment=exp.get('replicates_per_treatment'),n_scope_rule='explicit_independent_units_per_arm' if exp.get('n_scope')=='independent_units_per_arm' else exp.get('n_scope'))
                pair.update(control_site_id=c.get('site_id',''),control_site_name_reported=c.get('site_name_reported',''),pairing_unit_id=comp['comparison_id'] if comparison_key(t)!=identity(t,False) else t.get('pairing_unit_id',''),equivalent_soil_mass_Mg_ha=t.get('equivalent_soil_mass_Mg_ha'),yield_basis=t.get('yield_basis'))
                pair.update(stratum_dimensions=t.get('stratum_dimensions',{}),table_figure_id=t.get('table_figure_id',''))
                pairs.append(pair)
    return pairs
