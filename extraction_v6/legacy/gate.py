"""Conservative Level-1 candidate gate; no effect estimation or source-accuracy claim."""
import copy,math,re,unicodedata
from collections import defaultdict
from .common import packed
from .flag_rules import REGISTRY, FLAGS, emit, validate_codes, apply_quality_lookup, exception_flag, config_error, row_validation_flag
from .derived_fields import annotate_aggregation, contrast_route, is_tillage_reduction, arm_inputs, components_changed

def norm(v):
    value=unicodedata.normalize('NFKC',str('' if v is None else v))
    value=value.translate(str.maketrans({c:'-' for c in '‐‑‒–—−﹘﹣'}))
    return re.sub(r'\s+',' ',value.strip().casefold())

def unit_info(unit):
    u=norm(unit).replace('−','-').replace('–','-').replace('^','').replace(' ','').replace('·','').replace('⁻','-')
    if u in ('g/cm3','gcm-3') or str(unit).strip().startswith('Mg') and u in ('mg/m3','mgm-3'):return 'Mg/m3',1
    if u in ('kg/m3','kgm-3'):return 'Mg/m3',.001
    if str(unit).strip().startswith('Mg') and u in ('mg/ha','mgha-1'):return 'Mg/ha',1
    if u in ('kg/m2','kgm-2'):return 'Mg/ha',10
    if u in ('g/g','gg-1'):return 'g/kg',1000
    groups=[('Mg/ha',1,{'t/ha','tha-1','tonne/ha','tonnes/ha'}),('Mg/ha',.001,{'kg/ha','kgha-1'}),('g/kg',1,{'g/kg','gkg-1'}),('g/kg',.001,{'mg/kg','mgkg-1'}),('mm',1,{'mm'}),('mm',10,{'cm'})]
    for canonical,factor,aliases in groups:
        if u in aliases:return canonical,factor
    return u,1

def identity(r,with_arm=True):
    from ..canonical import canonical_key
    return canonical_key(r,with_arm)


def finite(x):return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)

def numeric_located(r):
    if r.get('image_only_evidence'):return bool(r.get('visual_locator') and r.get('crop_sha256'))
    if r.get('data_location_type')=='figure':return bool(r.get('visual_locator') and r.get('crop_sha256'))
    if not finite(r.get('mean_value')):return False
    raw=' '.join(p.get('quote','') for p in r.get('provenance',[]) if p.get('quote_match'))
    vals=re.findall(r'(?<![\w.])[-+−]?\d+(?:[,.]\d+)*(?:[eE][-+]?\d+)?',raw)
    for v in vals:
        try:
            f=float(v.replace(',','').replace('−','-'))
            if math.isclose(f,r['mean_value'],rel_tol=1e-8,abs_tol=1e-10):return True
        except ValueError as exc:exception_flag(r,'R04',exc)  # except-class: row_flag
    return False

def compute_tiers(codes, registry=None):
    registry = REGISTRY if registry is None else registry
    flags = {f['code']: f for f in registry['flags']}
    unknown = set(codes) - flags.keys()
    if unknown:config_error('Unregistered flag codes: '+str(sorted(unknown)))
    blocks = {flags[code]['blocks'] for code in codes}
    result = {}
    for name, rule in registry['tiers'].items():
        result[name] = (not rule['requires'] or result[rule['requires']]) and not (
            blocks.intersection(rule['blocked_by']) or set(codes).intersection(rule['blocked_by_codes']))
    return result


def mean_issues(r):
    row_validation_flag(r)
    # v6 P3 has already checked units, magnitudes and source cells. Its final
    # findings must survive these additional inherited checks.
    apply_quality_lookup(r)
    codes=set(r.get('flag_codes',[]))
    if r.get('pre_intervention_tillage_timing') is True or r.get('intervention_applied_before_sampling') is False:codes.add('H07')
    top,bottom=r.get('soil_depth_top_cm'),r.get('soil_depth_bottom_cm')
    if (top is None)!=(bottom is None) or (top is not None and bottom is not None and (not finite(top) or not finite(bottom) or top>=bottom)):codes.add('H09')
    if (not finite(r.get('mean_value')) or r.get('mean_status')!='read') and not r.get('repeated_measurements'):codes.add('H02')
    elif finite(r.get('mean_value')) and r['mean_value']<=0:codes.add('H03')
    if r.get('is_baseline_zero') is True:codes.add('H03')
    if r.get('is_change_score') is True:codes.add('H08')
    if r.get('native_text_available') is True and not r.get('numeric_token_verified',numeric_located(r)):codes.add('H01')
    elif r.get('native_text_available') is None and not numeric_located(r) and r.get('data_location_type')!='figure':codes.add('R02')
    if r.get('data_location_type')=='figure':
        lo,hi=r.get('reading_interval_low'),r.get('reading_interval_high')
        if not (r.get('visual_locator') or r.get('source_point_locator')):codes.add('H01')
    if r.get('value_conflict'):codes.add('H05')
    from .semantics import normalize_unit
    unit=normalize_unit(r.get('unit_reported','')).replace(' aggregate','')
    if r.get('outcome_domain') in ('SOC','MBC') and finite(r.get('mean_value')):
        limit={'g/g':1,'g/kg':1000,'mg/kg':1000000,'%':100}.get(unit)
        if limit is not None and r['mean_value']>limit:codes.add('H04')
    if r.get('outcome_domain')=='SWC' and unit=='m3/m3' and finite(r.get('mean_value')) and r['mean_value']>1:codes.add('H04')
    if r.get('supporting_variable')=='bulk_density':
        standard,factor=unit_info(r.get('unit_reported'))
        r.update(unit_standard=standard,unit_conversion_factor=factor if standard=='Mg/m3' else None)
        r['mean_standard']=r['mean_value']*factor if standard=='Mg/m3' and finite(r.get('mean_value')) else None
        if standard!='Mg/m3':codes.add('R04')
        elif finite(r.get('mean_value')):
            if not .6<=r['mean_standard']<=2:codes.add('R04')
            if r['mean_standard']>2.65:codes.add('H04')
    if not norm(r.get('unit_reported')) or norm(r.get('unit_reported')) in ('unknown','unclear','not reported'):codes.add('R04')
    if 'H01' not in codes and not r.get('core_evidence_located',r.get('source_evidence_located')):codes.add('R02')
    if r.get('data_location_type')=='figure':codes.add('R12')
    if r.get('duplicate_observation_ids'):codes.add('I02')
    for code in codes:emit(r,code)
    return validate_codes(codes)


def independent_n(r,arm,exp):
    # SE conversion scope is independent of the reported experimental n.
    subset_quote=None
    value,unit=r.get('independent_n'),r.get('n_unit');arm_value=arm.get('independent_n')
    independent=exp.get('n_scope') in ('independent_units_per_arm','independent_pairs')
    if not independent:return None,'W03' if exp.get('n_scope') in ('subsamples_only','subsamples_or_repeated','total_units_only') else 'R06'
    if value is not None and arm_value is not None and value!=arm_value:
        evidence=' '.join(str(r.get(k) or '') for k in ('independent_n_quote','uncertainty_n_quote','n_subset_evidence'))
        evidence+=' '.join(str(p.get('quote','')) for p in r.get('provenance',[]))
        # A saved soil-sampling event can bind an explicitly reported smaller n
        # to the same year. It cannot supply a missing raw observation count.
        if r.get('outcome_domain') in ('SOC','MBC','SWC'):
            for event in exp.get('sampling_events',[]):
                if event.get('event_type')=='sampling' and str(event.get('year'))==str(r.get('measurement_year')):
                    evidence+=' '.join(str(p.get('quote','')) for p in event.get('provenance',[]))
        words={1:'one',2:'two',3:'three',4:'four',5:'five',6:'six',7:'seven',8:'eight',9:'nine',10:'ten'}
        sample_token='(?:'+re.escape(str(value))+'|'+words.get(value,re.escape(str(value)))+')'
        total_token='(?:'+re.escape(str(arm_value))+'|'+words.get(arm_value,re.escape(str(arm_value)))+')'
        subset_evidence=bool(re.search(sample_token+r'\s+(?:out\s+)?of\s+(?:the\s+)?'+total_token,evidence,re.I)) or bool(r.get('n_subset_evidence'))
        subset=type(value) is int and type(arm_value) is int and 1<=value<arm_value and subset_evidence
        if subset and unit in ('plots','blocks','fields'):
            r['n_resolution_rule']='R06_subset_sampled_blocks';r['n_conflict']=False
            subset_quote=evidence
        else:
            r['n_conflict_detail']={'observation_n':value,'arm_n':arm_value,'observation_unit':unit,'arm_unit':arm.get('n_unit'),'evidence':evidence}
            r['n_conflict']=True;return None,'W03'
    origin='observation'
    if value is None:value,unit=arm_value,arm.get('n_unit');origin='arm'
    if value is None:
        if exp.get('experimental_unit') not in ('plot','block','field','paired_field'):return None,'W03'
        if 'split' in str(exp.get('design_type','')).lower() and not exp.get('tillage_randomized_at_experimental_unit'):return None,'W03'
        value=exp.get('replicates_per_treatment');unit={'plot':'plots','block':'blocks','field':'fields','paired_field':'paired_fields'}[exp['experimental_unit']];origin='experiment_replicates'
    if value is None:return None,'R06'
    if type(value) is not int or value<1:return None,'W03'
    if unit not in ('plots','blocks','farmers','farms','fields','paired_fields'):return None,'W03'
    if exp.get('experimental_unit') in ('well','cylinder','subsample'):return None,'W03'
    evidence=[x.get('independent_n_quote') or x.get('uncertainty_n_quote') for x in (r,arm,exp)]
    if subset_quote:evidence.append(subset_quote);r['independent_n_evidence_quote']=subset_quote
    if exp.get('replicates_per_treatment')==value:
        words={1:'one',2:'two',3:'three',4:'four',5:'five',6:'six',7:'seven',8:'eight',9:'nine',10:'ten'}
        count=r'(?:'+str(value)+'|'+words.get(value,str(value))+r')'
        evidence += [p.get('quote') for p in exp.get('provenance',[]) if re.search(count+r'\s+(?:field\s+)?(?:replicat|repetition|block|plot)|replicated\s+'+count+r'\s+times',p.get('quote',''),re.I)]
    if exp.get('n_scope')=='independent_pairs' and exp.get('independent_field_pairs')==value:
        evidence += [p.get('quote') for p in exp.get('provenance',[])]
    if not any(evidence):return None,'R06'
    r['independent_n_origin']=origin;r['resolved_independent_n']=value
    return value,None


def sd_value(r,n):
    from ..checks import dispersion, standardized
    _,code=dispersion(r,n)
    return standardized(r,r,validated_n=n)['sd_standard'],code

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
        except ValueError as exc:exception_flag(r,'R04',exc)  # except-class: row_flag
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
    for r in rows:
        arm=arms.get(r.get('arm_id'),{})
        r['arm_label_reported']=arm.get('arm_label_reported')
        annotate_aggregation(r,arm)
        mean_issues(r)
        if not arm:emit(r,'H11','Observation arm_id does not exist')
        if arm and r.get('experiment_id')!=arm.get('experiment_id'):emit(r,'H06','Observation and arm experiments differ')
        n,code=independent_n(r,arm,exps.get(r.get('experiment_id'),{}))
        if code:emit(r,code)
        _,code=sd_value(r,n)
        if code:emit(r,code)
        if r.get('target_crop_eligible') is False or r.get('target_outcome_eligible') is False:continue
        byarm[r.get('arm_id')].append(r)
    pairs=[]
    from ..comparisons import generate_comparisons
    generated,_=generate_comparisons(inv) if not inv.get('comparisons_generated') else (inv['comparisons'],[])
    for comp in generated:
        a=arms.get(comp.get('treatment_arm_id'),{});b=arms.get(comp.get('control_arm_id'),{});exp=exps.get(comp.get('experiment_id'),{})
        def comparison_key(r):
            from ..canonical import broad_projection
            r=broad_projection(r,comp)
            if inv['paper'].get('study_design_class')!='observational_survey' or not comp.get('core_evidence_located',comp.get('source_evidence_located')):return identity(r,False)
            armids=(comp.get('treatment_arm_id'),comp.get('control_arm_id'));sites={x:{(q.get('site_id',''),q.get('site_name_reported','')) for q in byarm[x]} for x in armids}
            registry={site['site_id']:site for site in inv.get('site_registry',[])}
            private=all(len(sites[x])==1 and all(set(registry.get(sid,{}).get('arm_ids',[]))=={x} for sid,name in sites[x]) for x in armids)
            if not private:return identity(r,False)
            return identity({**r,'site_id':'','site_name_reported':'','pairing_unit_id':comp['comparison_id']},False)
        right=defaultdict(list)
        for r in byarm[comp.get('control_arm_id')]:right[comparison_key(r)].append(r)
        if not a or not b:emit(comp,'H06','Comparison arm_id does not exist')
        for t in byarm[comp.get('treatment_arm_id')]:
            candidates=right.get(comparison_key(t),[])
            for c in candidates:
                inherited=set(t.get('flag_codes',[]))|set(c.get('flag_codes',[]))|set(comp.get('flag_codes',[]))
                codes=set()
                if len(candidates)!=1 or sum(comparison_key(x)==comparison_key(t) for x in byarm[comp.get('treatment_arm_id')])!=1:continue
                if any(x.get('experiment_id')!=comp.get('experiment_id') for x in (t,c,a,b)) or t.get('arm_id')==c.get('arm_id') or not a or not b:codes.add('H06')
                if not is_tillage_reduction(arm_inputs(a)['tillage_category'],arm_inputs(b)['tillage_category']):codes.add('R01')
                if 'H01' not in codes and not all(x.get('core_evidence_located',x.get('source_evidence_located')) for x in (a,b,comp,exp)):codes.add('R02')
                tn,te=independent_n(t,a,exp);cn,ce=independent_n(c,b,exp);tsd,ts=sd_value(t,tn);csd,cs=sd_value(c,cn)
                inherited.update(x for x in (te,ce,ts,cs) if x)
                diff,unknown=components_changed(a,b,comp)
                balance=(comp.get('metadata') or {}).get('cointerventions_balanced')
                mc='joint_intervention' if diff or balance in ('no','partly') else 'tillage_only' if balance=='yes' else 'unclear'
                route,route_inputs=contrast_route(a,b,comp)
                agg=t['aggregation_level'] if t['aggregation_level']==c['aggregation_level'] else 'unclear'
                if route=='unclear' or agg=='unclear':codes.add('R17')
                if agg in ('marginal','multi_year_mean','pooled'):inherited.add('R03')
                if balance!='yes':codes.add('R08')
                factor=unit_info(t.get('unit_reported',''))[1];cfactor=unit_info(c.get('unit_reported',''))[1]
                pair={'pair_id':f'{pid}:pair:{len(pairs)+1}','paper_id':pid,'experiment_id':comp.get('experiment_id'),'comparison_id':comp['comparison_id'],
                      'treatment_arm_label':a.get('arm_label_reported'),'control_arm_label':b.get('arm_label_reported'),
                      'treatment_arm_id':comp.get('treatment_arm_id'),'control_arm_id':comp.get('control_arm_id'),'study_design_class':inv['paper'].get('study_design_class'),
                      'treatment_observation_id':t['arm_observation_id'],'control_observation_id':c['arm_observation_id'],
                      'outcome_domain':t.get('outcome_domain'),'outcome_metric':t.get('outcome_metric'),'crop':t.get('crop_name'),'year':t.get('measurement_year'),
                      'season':t.get('season_label'),'timepoint':t.get('timepoint_within_year'),'soil_depth_top_cm':t.get('soil_depth_top_cm'),'soil_depth_bottom_cm':t.get('soil_depth_bottom_cm'),
                      'measurement_basis':t.get('measurement_basis'),'is_marginal_mean':t.get('is_marginal_mean'),'unit_standard':unit_info(t.get('unit_reported',''))[0],
                      'treatment_mean_raw':t.get('mean_value'),'control_mean_raw':c.get('mean_value'),'treatment_unit_raw':t.get('unit_reported'),'control_unit_raw':c.get('unit_reported'),
                      'treatment_mean_standard':t['mean_value']*factor if finite(t.get('mean_value')) else None,'control_mean_standard':c['mean_value']*cfactor if finite(c.get('mean_value')) else None,
                      'treatment_n':tn,'control_n':cn,'treatment_sd_standard':tsd,'control_sd_standard':csd,
                      'treatment_variance_standard':tsd**2 if tsd is not None else None,'control_variance_standard':csd**2 if csd is not None else None,
                      'flag_codes':validate_codes(codes|inherited),'own_flag_codes':validate_codes(codes),'contrast_route':route,'contrast_route_inputs':route_inputs,'aggregation_level':agg,
                      'aggregation_inputs':{'treatment':t['aggregation_inputs'],'control':c['aggregation_inputs']},
                      'contrast_class':mc,'management_differences':diff,'management_unknown_fields':unknown,'components_changed':diff,'components_unknown':unknown,
                      'data_location_type':'figure' if 'figure' in (t.get('data_location_type'),c.get('data_location_type')) else 'table_or_text',
                      'treatment_source_type':t.get('data_location_type'),'control_source_type':c.get('data_location_type'),
                      'treatment_provenance':t.get('provenance',[]),'control_provenance':c.get('provenance',[]),'source_pdf_sha256':t.get('source_pdf_sha256'),
                      'is_change_score':t.get('is_change_score') or c.get('is_change_score'),'is_baseline_zero':t.get('is_baseline_zero') or c.get('is_baseline_zero'),
                      'shared_control_id':comp.get('shared_control_id'),'experiment_family_id':exp.get('experiment_family_id'),'repeated_measurement':exp.get('repeated_measurement'),
                      'dependency_handling_required':True,'source_accuracy_verified':False,'analysis_ready':False,
                      'n_scope':exp.get('n_scope'),'experimental_unit':exp.get('experimental_unit'),'replicates_per_treatment':exp.get('replicates_per_treatment')}
                pair['flag_reasons'] = {}
                for side,row in (('treatment',t),('control',c)):
                    pair[side+'_source_cell']={k:row.get(k) for k in ('table_figure_id','source_row_index','source_column_index','source_region_id',
                                                                   'source_panel_id','source_panel_pairing_key','timepoint_within_year',
                                                                   'stratum_id','stratum_label_reported','stratum_dimensions','x_label',
                                                                   'row_context','column_context','visual_locator')}
                for row in (t,c,comp):
                    for code,reasons in row.get('flag_reasons',{}).items():
                        for reason in reasons:emit(pair,code,reason)
                if route=='unclear':emit(pair,'R17','metadata_missing' if route_inputs['metadata_missing'] else 'contrast_route: unknown '+','.join(route_inputs['unknown_inputs']))
                if agg=='unclear':emit(pair,'R17','aggregation_level: missing, invalid or discordant structured inputs')
                for key in ('site_id','site_name_reported','stratum_id','stratum_label_reported','pairing_unit_id','equivalent_soil_mass_Mg_ha','yield_basis','stratum_dimensions','table_figure_id','source_panel_id','source_panel_pairing_key'):
                    pair[key]=t.get(key)
                pair.update(compute_tiers(pair['flag_codes']))
                pair['mean_blockers']=[code for code in pair['flag_codes'] if FLAGS[code]['blocks']=='effect']
                pairs.append(pair)
    return pairs
