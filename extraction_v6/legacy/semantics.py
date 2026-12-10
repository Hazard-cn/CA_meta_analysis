"""Semantic keys with raw values retained; no paper-specific mappings."""
import copy,re,unicodedata
from .common import hashtext
from .evidence_rules import inherit_metadata,apply_subgroups,normalize_text
from .inventory_rules import outside_target_reason
def compact(s):return re.sub(r'[^\w]+|_', '',unicodedata.normalize('NFKC',str(s)).casefold())
def arm_aliases(inv):return {compact(a['arm_label_reported']) for a in inv['treatment_arms']}|{compact(a['arm_id']) for a in inv['treatment_arms']}
def location_has_armcode(value,inv):
    if not value:return False
    if compact(value) in arm_aliases(inv):return True
    for arm in inv['treatment_arms']:
        label=arm['arm_label_reported'].strip()
        if len(label)>=2 and label==label.upper() and re.fullmatch(r'[A-Z]{1,6}[0-9]*(?:[_-][A-Z0-9]+)*',label):
            if re.search(r'(?<!\w)'+re.escape(label)+r'(?!\w)',str(value),re.I):return True
    return False
def validate_locations(rows,inv):
    aliases=arm_aliases(inv)
    for r in rows:
        for k in ('site_name_reported','stratum_label_reported'):
            if location_has_armcode(r.get(k),inv):raise ValueError('Treatment code is forbidden in '+k+'; use geographic/site or real stratum registry')
def normalize_unit(value):
    s=unicodedata.normalize('NFKC',str(value or '')).replace('−','-').replace('–','-').replace('⁻','-').replace('μ','u').replace('µ','u')
    s=re.sub(r'\b(?:SOC|organic\s+carbon|carbon)\b','',s,flags=re.I)
    s=re.sub(r'((?:Mg|mg|kg|t|g))\s*(?:SOC|organic\s+carbon|C)\s*(?=(?:ha|kg|g)(?:\b|\s*[-^])|/)',r'\1 ',s,flags=re.I)
    clean=re.sub(r'[\s^{}$·\\]','',s)
    if clean.lower() in ('kgm-2','kg/m2','kgcm-2','kgc/m2'):return 'kg/m2'
    if clean in ('Mg/ha','Mgha-1','MgCha-1','MgC/ha'):return 'Mg/ha'
    if clean in ('mg/ha','mgha-1','mgCha-1','mgC/ha'):return 'mg/ha'
    z=clean.lower();z=z.replace('soil','').replace('dry','').replace('of','')
    z=z.replace('carbon','c')
    mapping={'gkg-1':'g/kg','gckg-1':'g/kg','g/kg':'g/kg','mgkg-1':'mg/kg','mgckg-1':'mg/kg','mg/kg':'mg/kg','ugg-1':'mg/kg','ugcg-1':'mg/kg','kgha-1':'kg/ha','kg/ha':'kg/ha','tha-1':'Mg/ha','t/ha':'Mg/ha','mgcha-1':'Mg/ha','mgha-1':'Mg/ha','mg/ha':'Mg/ha','%':'%','dwt%':'%','%dwt':'%','gg-1':'g/g','m3m-3':'m3/m3','cm3cm-3':'m3/m3','mm':'mm','cm':'cm'}
    mapping.update({'mgcg-1':'g/kg','mgc/g':'g/kg','mgg-1':'g/kg','mg/g':'g/kg'})
    if 'aggregate' in z:
        denominator=z.replace('aggregate','')
        if denominator in mapping:return mapping[denominator]+' aggregate'
    return mapping.get(z,value or '')

def arm_encoded_factor(arm,factor):
    """Compare parameter meanings and exact values, never treatment abbreviations."""
    name=compact(factor.get('factor',''));level=factor.get('level','')
    keys={'residuemanagement':'residue_action','residueaction':'residue_action','residueplacement':'residue_action','strawmanagement':'residue_action','nfertilizer':'n_fertilizer_kg_ha','nfertilizerrate':'n_fertilizer_kg_ha','nrate':'n_fertilizer_kg_ha','nitrogenrate':'n_fertilizer_kg_ha','nitrogenfertilizerrate':'n_fertilizer_kg_ha','irrigationregime':'irrigation_regime','irrigation':'irrigation_regime','warming':'warming_delta_c'}
    key=next((k for k in arm.get('management',{}) if compact(k)==name),keys.get(name))
    actual=arm.get('management',{}).get(key)
    if actual is None or actual in ('','unknown','unclear','not_reported'):return False
    if isinstance(actual,(int,float)) and not isinstance(actual,bool):
        # Only an explicitly same-unit numeric level is redundant. Do not strip
        # an independently varied rate named by a code or an incompatible unit.
        m=re.fullmatch(r'\s*([-+]?\d+(?:\.\d+)?)\s*(?:kg\s*(?:/ha|ha\s*[-−]?1))?\s*',str(level),re.I)
        return bool(m and float(m[1])==actual)
    return isinstance(actual,str) and compact(actual)==compact(level)

def strip_arm_background(row,inv):
    """Move own-arm descriptions to audit fields; keep real extra strata intact."""
    arm=next((a for a in inv.get('treatment_arms',[]) if a['arm_id']==row.get('arm_id')),None)
    if not arm:return row
    factors=row.get('interaction_factors',[])
    redundant=[f for f in factors if arm_encoded_factor(arm,f)]
    if redundant:
        row.setdefault('interaction_factors_reported',copy.deepcopy(factors))
        row['arm_encoded_interaction_factors']=copy.deepcopy(redundant)
        row['interaction_factors']=[f for f in factors if f not in redundant]
    raw=row.get('subgroup_context','');own=arm.get('arm_label_reported','').strip()
    parts=re.split(r';|\|',normalize_text(raw));kept=[];aux=[]
    exp=next((e for e in inv.get('experiments',[]) if e['experiment_id']==row.get('experiment_id')),{})
    year=re.fullmatch(r'(?:19|20)\d{2}',str(row.get('measurement_year','')))
    start=exp.get('start_year');duration=int(year[0])-start if year and isinstance(start,int) else None
    def duration_only(part):
        m=re.fullmatch(r'\s*(?:after\s+)?(\d+)\s*[- ]?(?:years?|yrs?)(?:\s+(?:treatment|trial|experiment|cultivation))?\s*',part,re.I)
        return bool(m and duration is not None and int(m[1]) in (duration,duration+1))
    for part in parts:
        if not part.strip():continue
        if duration_only(part):aux.append(part);continue
        # A complete own label may be explanatory. Other arm labels and actual
        # soil/site/particle/time dimensions are not discarded.
        token=r'(?<!\w)'+re.escape(own)+r'(?!\w)' if own else r'(?!)'
        if own and re.search(token,part,re.I):
            physical=bool(re.search(r'\bsite\b|\bstation\b|\bfield\s+(?:name|location)\b|\b(?:cm|mm|[µμu]m)\b|fraction|aggregate|rhizosphere|bulk soil|siev|slope|\b(?:19|20)\d{2}\b',part,re.I))
            other=any(a['arm_id']!=arm['arm_id'] and a.get('arm_label_reported') and re.search(r'(?<!\w)'+re.escape(a['arm_label_reported'])+r'(?!\w)',part,re.I) for a in inv['treatment_arms'])
            if not other and not physical:
                aux.append(part);continue
        kept.append(part.strip())
    if aux:
        row.setdefault('subgroup_context_reported_before_arm_cleanup',raw)
        row['arm_description_auxiliary']=list(dict.fromkeys(row.get('arm_description_auxiliary',[])+aux))
        row['subgroup_context']='; '.join(kept)
    if duration_only(str(row.get('timepoint_within_year',''))):
        row.setdefault('timepoint_background_reported',row['timepoint_within_year']);row['timepoint_within_year']='average'
    season=str(row.get('season_label','')).strip()
    months='january february march april may june july august september october november december'.split()
    season_words={'spring','summer','autumn','fall','winter'}
    quotes=' '.join(p.get('quote','') for record in [row,exp]+exp.get('sampling_events',[]) for p in record.get('provenance',[]))
    calendar_month=season.casefold() in months and re.search(r'\b'+re.escape(season)+r'\b',str(row.get('timepoint_within_year','')),re.I)
    unsupported_season=season.casefold() in season_words and not re.search(r'\b'+re.escape(season)+r'\b',quotes,re.I)
    if calendar_month or unsupported_season:
        row.setdefault('season_label_model_reported',season);row['season_label']=''
        row['season_label_rule']='calendar_month_already_in_timepoint' if calendar_month else 'calendar_season_not_supported_by_sampling_or_observation_evidence'
    # Same complete crop sequence in a soil observation is common context. A
    # single harvested crop or a different sequence must remain distinguishable.
    sequence=arm.get('management',{}).get('crop_sequence',[])
    crop=str(row.get('crop_name',''));tokens={compact(t) for t in re.split(r'[/,;|–—-]|\band\b',re.sub(r'\brotation\b','',crop,flags=re.I)) if compact(t)}
    if row.get('outcome_domain') in ('SOC','SWC','MBC') and len(sequence)>1 and tokens=={compact(t) for t in sequence}:
        row.setdefault('crop_name_reported',crop);row['crop_name']='/'.join(str(t).casefold() for t in sequence)
    return row

def normalize_local_background(row,inv):
    if len(inv.get('experiments',[]))!=1 or len(inv.get('site_registry',[]))!=1:return row
    raw=row.get('subgroup_context','')
    if not raw:return row
    row.setdefault('subgroup_context_reported',raw)
    parts=re.split(r';|\|',normalize_text(raw));kept=[]
    for part in parts:
        if re.search(r'rotation|crop sequence|Ferralsol|Dystrustept|Entisol|Vertisol|Alfisol|Mollisol|Cambisol|soil texture',part,re.I):continue
        if re.fullmatch(r'\s*(?:\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\s*cm(?:\s+soil\s+layer)?|fixed[ -]depth stock|air[ -]dried,?\s*\d+(?:\.\d+)?[ -]mm\s+sieved)\s*',part,re.I):continue
        if part.strip():kept.append(part.strip())
    row['subgroup_context']='; '.join(kept)
    return row
def metric_key(row):
    domain=row['outcome_domain'];unit=normalize_unit(row.get('unit_reported'));text=' '.join(str(row.get(k,'')) for k in ('outcome_metric','outcome_name_reported','measurement_basis')).casefold()
    if domain in ('SOC','MBC') and unit in ('g/kg aggregate','mg/kg aggregate','g/g aggregate'):return ('soil_organic_carbon_concentration' if domain=='SOC' else 'microbial_biomass_carbon_concentration'),'aggregate_mass'
    if domain=='SOC' and unit in ('Mg/ha','kg/ha','mg/ha','kg/m2'):return 'soil_organic_carbon_stock','soil_area'
    if domain=='SOC' and unit in ('g/kg','mg/kg','g/g','%'):return 'soil_organic_carbon_concentration','soil_mass'
    if domain=='MBC':return 'microbial_biomass_carbon_concentration','soil_mass'
    if domain=='WUE':
        # Numerator alone cannot establish the water denominator. Preserve
        # explicit irrigation and combined inputs before the generic ET path.
        if re.search(r'water[ _-]*productivity[ _-]*irrigation|irrigation[ _-]*(?:water[ _-]*)?productivity|(?:/|divided by|per)\s*\(?\s*(?:total\s+)?irrigation',text):
            combined=bool(re.search(r'rainfall|precipitation',text))
            return ('water_productivity_irrigation_plus_rainfall','grain / (irrigation + rainfall)') if combined else ('water_productivity_irrigation','grain / irrigation')
        if re.search(r'transpiration_efficiency|transpiration efficiency|\bTEg\b',text,re.I):return 'transpiration_efficiency_grain','grain / transpiration'
        if re.search(r'precipitation_use_efficiency|precipitation.use.efficiency|\bPUE\b|harvest.to.harvest',text,re.I):return 'precipitation_use_efficiency_grain',('grain / harvest-to-harvest water use' if re.search(r'harvest.to.harvest',text,re.I) else 'grain / precipitation')
        if re.search(r'biomass|\bWUEb\b|wue_et_biomass',text,re.I):return 'wue_et_biomass','biomass / evapotranspiration'
        if re.search(r'evapotranspiration|\bWUEg\b|wue_et_grain',text,re.I):return 'wue_et_grain','grain / evapotranspiration'
    if domain=='SWC':
        if re.search(r'plant[ _-]+available|\bpasw\b|water_above_permanent_wilting',text):return 'plant_available_soil_water_storage','water_above_permanent_wilting_point'
        if 'wfps' in text or 'filled pore' in text:return 'water_filled_pore_space','pore_volume'
        if unit in ('mm','cm'):return ('soil_water_storage_change' if row.get('is_change_score') else 'soil_water_storage'),'soil_profile_water'
        if unit=='m3/m3' or 'volumetric' in text:return 'volumetric_soil_water_content','soil_volume'
        if unit in ('%','g/g') and any(x in text for x in ('gravimetric','dwt','dry weight','moisture')):return 'gravimetric_soil_water_content','soil_mass'
    if domain=='Yield' and not any(x in text for x in ('equivalent','straw','biomass','price')):return 'grain_yield','harvest_area'
    return row.get('outcome_metric',''),row.get('measurement_basis','')

def normalize_background_stratum(row,inv):
    # Only one documented site/experiment and one common rotation/soil class.
    # True depth, compartment, particle class and multi-site strata stay intact.
    if len(inv.get('experiments',[]))!=1 or len(inv.get('site_registry',[]))!=1:return row
    def kind(label):
        if re.search(r'\d\s*(?:cm|mm)|rhizosphere|bulk soil|aggregate|slope|siev',label,re.I):return None
        if re.search(r'\b(?:Entisol|Vertisol|Alfisol|Mollisol|Cambisol|Xerofluvent)\b|soil texture',label,re.I):return 'site_soil_class'
        if re.search(r'rotation|crop sequence',label,re.I):return 'common_rotation'
        return None
    label=row.get('stratum_label_reported','');typ=kind(label)
    if not typ or sum(kind(s['stratum_label'])==typ for s in inv.get('stratum_registry',[]))!=1:return row
    if typ=='common_rotation':
        sequences={tuple(compact(x) for x in a['management'].get('crop_sequence',[])) for a in inv['treatment_arms']}
        if len(sequences)!=1 or not next(iter(sequences)):return row
    record=next((s for s in inv.get('stratum_registry',[]) if s['stratum_id']==row.get('stratum_id')),None)
    if not record or not record.get('source_evidence_located'):return row
    row.update(background_stratum_reported=label,background_stratum_id=row.get('stratum_id'),background_stratum_rule='single_documented_site_experiment_common_context',stratum_id='',stratum_label_reported='')
    return row
def normalize_row(row,inv,legacy=False):
    row=copy.deepcopy(row);fields=('site_id','site_name_reported','stratum_id','stratum_label_reported','outcome_metric','measurement_basis','unit_reported','season_label','timepoint_within_year');before={k:row.get(k) for k in fields}
    excluded=outside_target_reason(row)
    if excluded:
        row.update(target_outcome_eligible=False,non_target_exclusion_reason=excluded)
        row.setdefault('quality_flags',[]).append(excluded)
    exp=next((e for e in inv.get('experiments',[]) if e['experiment_id']==row.get('experiment_id')),{})
    if exp.get('n_scope')=='subsamples_only':
        row.setdefault('independent_n_model_reported',row.get('independent_n'))
        row.update(independent_n=None,n_unit='unknown',uncertainty_n_scope='subsamples_or_repeated')
    aliases=arm_aliases(inv);misused=[k for k in ('site_name_reported','stratum_label_reported') if row.get(k) and compact(row[k]) in aliases]
    if misused and not legacy:raise ValueError('Treatment code used as location')
    if misused:
        # A source-declared one-to-one field pair is an independent pairing key.
        # This does not infer a geographic name or merge multi-district survey rows.
        comps=[c for c in inv['comparisons'] if c.get('paired_design') and row['arm_id'] in (c['treatment_arm_id'],c['control_arm_id'])]
        if len(comps)!=1:raise ValueError('Legacy arm-as-site has no unique documented field pair')
        c=comps[0];row['pairing_unit_id']='pairctx_'+hashtext(c['comparison_id'])[:12]
        for k in ('site_name_reported','stratum_label_reported','site_id','stratum_id'):row[k]=''
        row['pair_context_basis']='unique_source_declared_field_pair; no geographic name inferred'
    # Registry IDs are the authoritative cross-chunk keys, not newly phrased names.
    if row.get('metric_id'):
        record=next((m for m in inv.get('metric_registry',[]) if m['metric_id']==row['metric_id']),None)
        if record:
            row['outcome_metric']=record['outcome_metric']
            row.setdefault('measurement_basis',record.get('measurement_basis',''))
    else:
        metric,basis=metric_key(row);row['outcome_metric']=metric
        row['measurement_basis']=row.get('measurement_basis') or basis
    row['unit_reported']=normalize_unit(row.get('unit_reported'))
    row['outcome_metric']=metric_key(row)[0]
    row=inherit_metadata(row,inv)
    if metric_key(row)[1]=='aggregate_mass':row['measurement_basis']='aggregate_mass'
    row=normalize_background_stratum(row,inv)
    row=normalize_local_background(row,inv)
    row=strip_arm_background(row,inv)
    if str(row.get('crop_name','')).lower() in ('not_reported','unknown','not reported'):row['crop_name']=''
    if row.get('outcome_domain')=='CE/SCE/CO2' and re.search(r'flux',str(row.get('outcome_metric','')),re.I) and re.search(r'(?:h|d|day)\s*[-−]\s*1|/(?:h|d|day)\b',str(row.get('unit_reported','')),re.I):
        row['measurement_basis_reported']=row.get('measurement_basis','')
        row['measurement_basis']='field_CO2_flux_per_ground_area_per_time'
    if row.get('outcome_domain')=='WUE':
        row['outcome_metric'],row['measurement_basis']=metric_key(row)
    context=' '.join(str(row.get(k,'') or '') for k in ('row_context','column_context','outcome_name_reported','measurement_basis'))
    descriptor=' '.join(str(row.get(k,'') or '') for k in ('column_context','outcome_name_reported'))
    basis_rule=row.get('basis_rule',{})
    if row.get('outcome_domain')=='SWC' and re.search(r'cumulative infiltration|total water entry|water intake|irrigation (?:input|inflow)|water (?:entry|input)',context,re.I):
        row.update(outcome_metric='non_target_water_input_or_infiltration',measurement_basis='cumulative_water_input',target_outcome_eligible=False)
        row.setdefault('quality_flags',[]).append('outside_target_scope_water_input_not_soil_storage')
    if row.get('outcome_domain')=='Yield':
        adjustment_evidence=context+' '+str(basis_rule.get('description',''))+' '+' '.join(p.get('quote','') for p in basis_rule.get('provenance',[]))
        moisture_negated=bool(re.search(r'not\s+(?:been\s+)?adjusted\s+(?:for|to)\s+moisture|unadjusted|without\s+(?:any\s+)?moisture\s+adjustment|no\s+moisture\s+adjustment',adjustment_evidence,re.I))
        relative=bool(re.search(r'relative.*yield|yield.*(?:increase|change|response).*%|yield increase',descriptor,re.I) and (row.get('unit_reported')=='%' or '%' in descriptor))
        moisture=not moisture_negated and (basis_rule.get('basis_type')=='grain_moisture_adjusted' or bool(re.search(r'moisture[ -]?adjusted|adjusted.{0,40}moisture|moisture.{0,40}adjusted',context,re.I)))
        economic=basis_rule.get('basis_type')=='economic_price_equivalent' or bool(re.search(r'price|economic|monetary|equivalent[ _-]*yield|yield[ _-]*equivalent',context,re.I))
        if relative:
            row.update(outcome_metric='relative_yield_change_percent',measurement_basis='relative_change_percent',yield_basis='relative_change_percent')
            row.setdefault('quality_flags',[]).append('ambiguous_non_absolute_yield_mean')
        elif economic:
            row.update(outcome_metric='economic_adjusted_grain_yield',measurement_basis='economic_price_equivalent',yield_basis='economic_adjusted')
        elif moisture:
            pct=basis_rule.get('moisture_percent_reported')
            if pct is None:
                m=re.search(r'(\d+(?:\.\d+)?)\s*%\s*(?:grain\s+)?moisture',context,re.I);pct=float(m[1]) if m else None
            row.update(outcome_metric='grain_yield',measurement_basis='grain_yield_at_'+str(pct)+'pct_moisture' if pct is not None else 'moisture_adjusted_grain_yield',yield_basis='raw_grain_moisture_adjusted',grain_moisture_percent=pct)
        elif moisture_negated:
            row.update(outcome_metric='grain_yield',measurement_basis='grain_yield_unadjusted_moisture',yield_basis='raw_grain_moisture_unadjusted',grain_moisture_percent=None)
        elif re.search(r'adjusted',descriptor,re.I):
            row.update(outcome_metric='grain_yield',yield_basis='adjustment_unspecified')
            row.setdefault('quality_flags',[]).append('ambiguous_yield_adjustment_basis')
        elif not re.search(r'silage|straw|biomass|forage',context,re.I):
            row.update(outcome_metric='grain_yield',measurement_basis=row.get('measurement_basis') or 'harvest_area',yield_basis='raw_grain')
    # A true per-row mass layer is distinct from a method's total profile reference.
    esm_text=re.sub(r'\b(?:not\s+(?:(?:an?|the)\s+)?|non[ -]?|without\s+(?:(?:an?|the)\s+)?)(?:ESM|equivalent soil mass)\b','',context,flags=re.I)
    if row.get('unit_reported') in ('Mg/ha','kg/ha') and re.search(r'equivalent soil mass|\bESM\b',esm_text,re.I) and basis_rule.get('basis_type')!='fixed_depth':
        matches=re.findall(r'(?:equivalent soil mass|\bESM\b|soil mass)\s*(?:=|:)?\s*([\d,]+(?:\.\d+)?)\s*(Mg|kg|t)\s*(?:/\s*ha|ha\s*[-−]?\s*1)',str(row.get('row_context','')),re.I)
        masses={float(v.replace(',',''))*(.001 if unit.lower()=='kg' else 1) for v,unit in matches}
        if isinstance(row.get('equivalent_soil_mass_Mg_ha'),(int,float)):masses.add(float(row['equivalent_soil_mass_Mg_ha']))
        ref=basis_rule.get('reference_soil_mass_Mg_ha')
        if ref in masses and (row.get('soil_depth_top_cm'),row.get('soil_depth_bottom_cm'))!=(basis_rule.get('reference_depth_top_cm'),basis_rule.get('reference_depth_bottom_cm')):masses.remove(ref)
        if len(masses)==1:
            mass=masses.pop();label=f'equivalent soil mass {mass:g} Mg/ha';row.update(equivalent_soil_mass_Mg_ha=mass,measurement_basis=label,stratum_label_reported=label)
        elif basis_rule.get('basis_type')=='equivalent_soil_mass':row['equivalent_soil_mass_Mg_ha']=None
        else:row.setdefault('quality_flags',[]).append('ambiguous_equivalent_soil_mass_layer')
    row=apply_subgroups(row)
    for k in ('season_label','timepoint_within_year','measurement_year'):
        if str(row.get(k,'')).lower() in ('unknown','not_reported','not reported','unclear','none'):row[k]=''
    if row['outcome_domain']=='SWC' and any(x in str(before.get('measurement_basis','')).lower() for x in ('incubation','laboratory')):
        row.setdefault('quality_flags',[]).append('ambiguous_field_water_basis_laboratory_condition')
    from tillage_timing import annotate_tillage_timing
    arm=next((a for a in inv.get('treatment_arms',[]) if a.get('arm_id')==row.get('arm_id')),{})
    row=annotate_tillage_timing(row,arm)
    row['semantic_original']=before;row['semantic_normalization_changes']={k:[before.get(k),row.get(k)] for k in fields if before.get(k)!=row.get(k)}
    return row
