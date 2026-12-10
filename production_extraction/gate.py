"""Conservative Level-1 candidate gate; no effect estimation or source-accuracy claim."""
import copy,math,re,unicodedata
from collections import defaultdict
from common import packed

def norm(v):
    value=unicodedata.normalize('NFKC',str('' if v is None else v))
    value=value.translate(str.maketrans({c:'-' for c in '‐‑‒–—−﹘﹣'}))
    return re.sub(r'\s+',' ',value.strip().casefold())

def unit_info(unit):
    u=norm(unit).replace('−','-').replace('–','-').replace('^','').replace(' ','').replace('·','').replace('⁻','-')
    if str(unit).strip().startswith('Mg') and u in ('mg/ha','mgha-1'):return 'Mg/ha',1
    if u in ('kg/m2','kgm-2'):return 'Mg/ha',10
    if u in ('g/g','gg-1'):return 'g/kg',1000
    groups=[('Mg/ha',1,{'t/ha','tha-1','tonne/ha','tonnes/ha'}),('Mg/ha',.001,{'kg/ha','kgha-1'}),('g/kg',1,{'g/kg','gkg-1'}),('g/kg',.001,{'mg/kg','mgkg-1'}),('mm',1,{'mm'}),('mm',10,{'cm'})]
    for canonical,factor,aliases in groups:
        if u in aliases:return canonical,factor
    return u,1

def identity(r,with_arm=True):
    keys=['experiment_id','pairing_unit_id','site_id','stratum_id','site_name_reported','stratum_label_reported','outcome_domain','outcome_metric','crop_name','measurement_year','season_label','timepoint_within_year','soil_depth_top_cm','soil_depth_bottom_cm','measurement_basis','is_marginal_mean']
    unresolved=(r.get('arm_observation_id'),) if r.get('pair_stratum_status')=='unresolved_multisite' else ()
    return tuple(norm(r.get(k)) for k in keys)+(norm(r.get('source_panel_pairing_key')),unit_info(r.get('unit_reported',''))[0])+unresolved+( (r.get('arm_id'),) if with_arm else () )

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
    issues=list(r.get('inventory_mean_blockers',[]))
    if r.get('local_validation_errors'):issues.append('local_observation_validation_unresolved')
    top,bottom=r.get('soil_depth_top_cm'),r.get('soil_depth_bottom_cm')
    if (top is None)!=(bottom is None) or (top is not None and bottom is not None and (not finite(top) or not finite(bottom) or not 0<=top<bottom)):issues.append('invalid_local_observation_depth')
    if r.get('outcome_domain') in ('SOC','MBC') and r.get('is_change_score') is False and finite(r.get('mean_value')):
        from semantics import normalize_unit
        u=normalize_unit(r.get('unit_reported','')).replace(' aggregate','')
        limit={'g/g':1,'g/kg':1000,'mg/kg':1000000,'%':100}.get(u)
        if limit is not None and r['mean_value']>limit:
            issues.append('source_carbon_concentration_exceeds_mass_fraction_limit')
    if r.get('target_crop_eligible') is False:issues.append('non_target_crop_observation')
    if r.get('target_outcome_eligible') is False:issues.append('non_target_outcome_observation')
    if not finite(r.get('mean_value')) or r.get('mean_status')!='read':issues.append('mean_missing_or_unclear')
    elif r['mean_value']<=0:issues.append('nonpositive_mean_no_logRR')
    if r.get('is_change_score') is not False:issues.append('change_score_or_unknown_no_logRR')
    if r.get('is_baseline_zero') is True:issues.append('explicit_baseline_zero_no_logRR')
    if not r.get('core_evidence_located',r.get('source_evidence_located')):issues.append('source_quote_not_located')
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
        if r.get('uncertainty_n_scope')!='independent_units_per_arm':return None,'SE_sampling_scope_unresolved'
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

def printed_resolution(r,field):
    raw=' '.join(p.get('quote','') for p in r.get('provenance',[]) if p.get('quote_match'))+' '+str(r.get('value_raw',''))
    resolutions=[]
    for token in re.findall(r'(?<![\w.])[-+−]?\d+(?:,\d{3})*(?:\.\d+)?',raw):
        try:
            v=token.replace(',','').replace('−','-')
            if finite(r.get(field)) and float(v)==r[field]:resolutions.append(10**(-len(v.split('.')[1]) if '.' in v else 0)*unit_info(r['unit_reported'])[1])
        except ValueError:pass
    return min(resolutions) if resolutions else 0

def compatible_values(a,b):
    af,bf=unit_info(a['unit_reported'])[1],unit_info(b['unit_reported'])[1]
    for field in ('mean_value','uncertainty_value'):
        av,bv=a.get(field),b.get(field)
        if not finite(av) or not finite(bv):
            if field=='mean_value' and av!=bv:return False
            continue
        delta=abs(av*af-bv*bf)
        if 'figure' in (a.get('data_location_type'),b.get('data_location_type')):
            if delta>1e-10:return False
        elif delta>(printed_resolution(a,field)+printed_resolution(b,field))/2+1e-10:return False
        if field=='uncertainty_value' and a.get('uncertainty_type')!=b.get('uncertainty_type'):return False
    return True

def generic_time(value):return norm(value) in ('','average','mean','overall')

def compatible_time(a,b):
    if generic_time(a) or generic_time(b):return True
    months={name[:3]:str(i) for i,name in enumerate(('january','february','march','april','may','june','july','august','september','october','november','december'),1)}
    def tokens(v):
        return {('month_'+months[t[:3]]) if len(t)>=3 and t[:3] in months else t for t in re.findall(r'[a-z]+|\d+',norm(v))}
    aa,bb=tokens(a),tokens(b)
    return bool(aa and bb and (aa<=bb or bb<=aa))

def cross_source_context(text,table):
    strict=('experiment_id','arm_id','outcome_domain','outcome_metric','measurement_year','measurement_basis','is_marginal_mean')
    if any(norm(text.get(k))!=norm(table.get(k)) for k in strict):return False
    if unit_info(text.get('unit_reported',''))[0]!=unit_info(table.get('unit_reported',''))[0]:return False
    for k in ('site_id','site_name_reported','pairing_unit_id','season_label'):
        if text.get(k) and table.get(k) and norm(text[k])!=norm(table[k]):return False
    crop=lambda v:re.sub(r'\s+rotation\b','',norm(v))
    if text.get('crop_name') and table.get('crop_name') and crop(text['crop_name'])!=crop(table['crop_name']):return False
    if not compatible_time(text.get('timepoint_within_year'),table.get('timepoint_within_year')):return False
    # Missing depth is allowed only on the body side; caller verifies a unique
    # possible table counterpart, so equal-valued layers cannot be collapsed.
    for k in ('soil_depth_top_cm','soil_depth_bottom_cm'):
        if text.get(k) is not None:
            if not finite(text[k]) or not finite(table.get(k)) or not math.isclose(text[k],table[k],abs_tol=1e-10):return False
    def subgroup(r):
        dims={k:norm(v) for k,v in r.get('stratum_dimensions',{}).items() if k!='depth_cm'}
        label=norm(r.get('source_stratum_label_reported',r.get('stratum_label_reported','')))
        def free_context(value):
            value=re.sub(r'depth_cm\s*=\s*\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?|(?:depth\s*[=:]?\s*)?\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\s*cm\b','',value)
            parts=set()
            for part in re.split(r';|\|',value):
                part=part.strip(' ;,');part=re.sub(r'\s+',' ',part)
                if part in ('','soil layer','soil depth','layer'):continue
                # The exact metric basis and arm estimand are already strict
                # keys above; their explanatory repetition is not a subgroup.
                if part in ('equivalent soil mass','esm') and 'equivalent_soil_mass' in norm(r.get('measurement_basis','')):continue
                if part in ('fixed depth','equivalent soil depth') and 'fixed_depth' in norm(r.get('measurement_basis','')):continue
                if r.get('is_marginal_mean') and re.fullmatch(r'(?:management[ -]system\s+)?marginal(?: means?)?\s+over\s+[a-z _,/-]+',part):continue
                if re.fullmatch(r'(?:aggregate class\s+)?whole soil(?:\s+layer)?',part):part='whole_soil'
                parts.add(part)
            return parts
        words=free_context(label)
        for key in ('reported_stratum','reported_subgroup'):words|=free_context(dims.pop(key,''))
        # Keep the more explicit parenthetical form and remove only its exact
        # repeated base phrase, e.g. "system name" + "system name (label)".
        redundant={part for part in words if any(other!=part and other.split('(')[0].strip()==part for other in words if '(' in other)}
        return dims,words-redundant
    aa,al=subgroup(text);bb,bl=subgroup(table)
    # Body may omit an unambiguous depth, never an independent fraction/level.
    if al!=bl:return False
    for k in set(aa)|set(bb):
        if k in ('reported_stratum','reported_subgroup'):
            pat=r'depth_cm\s*=\s*\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*[-–]\s*\d+(?:\.\d+)?\s*cm\b'
            av=re.sub(pat,'',aa.get(k,'')).strip(' ;,')
            bv=re.sub(pat,'',bb.get(k,'')).strip(' ;,')
            if av!=bv:return False
        elif aa.get(k)!=bb.get(k):return False
    return True

def deduplicate(rows):
    groups=defaultdict(list);duplicates=[];kept=[]
    for original in rows:
        r=copy.deepcopy(original);groups[identity(r)].append(r)
    def merge(group,rule):
        order={'table':0,'text':1,'figure':2}
        group.sort(key=lambda r:(not r.get('core_evidence_located',r.get('source_evidence_located',False)),order.get(r.get('data_location_type'),9),printed_resolution(r,'mean_value') or float('inf')))
        winner=group[0];ids=list(winner.get('duplicate_observation_ids',[]))
        for r in group[1:]:ids.extend([r['arm_observation_id'],*r.get('duplicate_observation_ids',[])]);duplicates.append(r)
        winner['duplicate_observation_ids']=list(dict.fromkeys(ids));winner['duplicate_resolution_rule']=rule
        return winner
    for group in groups.values():
        if len(group)==1:kept+=group
        elif all(compatible_values(a,b) for i,a in enumerate(group) for b in group[i+1:]):kept.append(merge(group,'compatible_printed_rounding; prefer_table; raw_receipts_preserved'))
        else:
            for r in group:r['value_conflict']=True
            kept+=group
    # Cross-source only, one unambiguous compatible counterpart. Never equate
    # distinct actual dates or two table rows, even when their values coincide.
    remove=set()
    for table in kept:
        if table.get('data_location_type')!='table' or table.get('value_conflict'):continue
        matches=[r for r in kept if r.get('data_location_type')=='text' and not r.get('value_conflict') and r['arm_observation_id'] not in remove and cross_source_context(r,table) and compatible_values(table,r)]
        for r in matches:
            possible=[t for t in kept if t.get('data_location_type')=='table' and not t.get('value_conflict') and cross_source_context(r,t) and compatible_values(t,r)]
            if len(possible)!=1:continue
            table.setdefault('duplicate_observation_ids',[]).extend([r['arm_observation_id'],*r.get('duplicate_observation_ids',[])])
            table['duplicate_resolution_rule']='unique_cross_source_compatible_rounding_date_containment_or_generic_time_body_depth_omission_prefer_table'
            remove.add(r['arm_observation_id']);duplicates.append(r)
    return [r for r in kept if r['arm_observation_id'] not in remove],duplicates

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
                weight=[x for x in [te,ce,ts,cs] if x]+list(t.get('inventory_weighted_blockers',[]))+list(c.get('inventory_weighted_blockers',[]))
                if comp.get('paired_design') is True or exp.get('design_type')=='paired_observational':weight.append('paired_covariance_unavailable')
                mc,diff,unknown=management_class(a['management'],b['management'],comp)
                factor=unit_info(t['unit_reported'])[1];cfactor=unit_info(c['unit_reported'])[1]
                pair={'pair_id':f'{pid}:pair:{len(pairs)+1}','paper_id':pid,'experiment_id':comp['experiment_id'],'comparison_id':comp['comparison_id'],'treatment_arm_id':a['arm_id'],'control_arm_id':b['arm_id'],'study_design_class':inv['paper']['study_design_class'],'treatment_observation_id':t['arm_observation_id'],'control_observation_id':c['arm_observation_id'],'outcome_domain':t['outcome_domain'],'outcome_metric':t['outcome_metric'],'crop':t['crop_name'],'year':t['measurement_year'],'season':t['season_label'],'timepoint':t['timepoint_within_year'],'soil_depth_top_cm':t['soil_depth_top_cm'],'soil_depth_bottom_cm':t['soil_depth_bottom_cm'],'measurement_basis':t['measurement_basis'],'is_marginal_mean':t['is_marginal_mean'],'unit_standard':unit_info(t['unit_reported'])[0],'treatment_mean_raw':t['mean_value'],'control_mean_raw':c['mean_value'],'treatment_unit_raw':t['unit_reported'],'control_unit_raw':c['unit_reported'],'treatment_mean_standard':t['mean_value']*factor if finite(t['mean_value']) else None,'control_mean_standard':c['mean_value']*cfactor if finite(c['mean_value']) else None,'treatment_n':tn,'control_n':cn,'treatment_sd_standard':tsd,'control_sd_standard':csd,'treatment_variance_standard':tsd**2 if tsd is not None else None,'control_variance_standard':csd**2 if csd is not None else None,'mean_tier_pass':not errors,'weighted_tier_pass':not errors and not weight,'mean_blockers':sorted(set(errors)),'weighted_blockers':sorted(set(errors+weight)),'contrast_class':mc,'management_differences':diff,'management_unknown_fields':unknown,'data_location_type':'figure' if 'figure' in (t.get('data_location_type'),c.get('data_location_type')) else 'table_or_text','treatment_source_type':t.get('data_location_type'),'control_source_type':c.get('data_location_type'),'treatment_provenance':t['provenance'],'control_provenance':c['provenance'],'source_pdf_sha256':t['source_pdf_sha256'],'is_change_score':t['is_change_score'] or c['is_change_score'],'is_baseline_zero':t['is_baseline_zero'] or c['is_baseline_zero'],'shared_control_id':comp['shared_control_id'],'experiment_family_id':exp.get('experiment_family_id'),'repeated_measurement':exp.get('repeated_measurement'),'dependency_handling_required':True,'source_accuracy_verified':False,'analysis_ready':False}
                pair.update(site_id=t.get('site_id',''),site_name_reported=t.get('site_name_reported',''),stratum_id=t.get('stratum_id',''),stratum_label_reported=t.get('stratum_label_reported',''),n_scope=exp.get('n_scope'),experimental_unit=exp.get('experimental_unit'),replicates_per_treatment=exp.get('replicates_per_treatment'),n_scope_rule='explicit_independent_units_per_arm' if exp.get('n_scope')=='independent_units_per_arm' else exp.get('n_scope'))
                pair.update(control_site_id=c.get('site_id',''),control_site_name_reported=c.get('site_name_reported',''),pairing_unit_id=comp['comparison_id'] if comparison_key(t)!=identity(t,False) else t.get('pairing_unit_id',''),equivalent_soil_mass_Mg_ha=t.get('equivalent_soil_mass_Mg_ha'),yield_basis=t.get('yield_basis'))
                pair.update(stratum_dimensions=t.get('stratum_dimensions',{}),table_figure_id=t.get('table_figure_id',''))
                pair.update(source_panel_id=t.get('source_panel_id',''),source_panel_pairing_key=t.get('source_panel_pairing_key',''))
                pairs.append(pair)
    return pairs
