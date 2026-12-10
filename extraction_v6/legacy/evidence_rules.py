"""Scoped source inheritance. Metadata may never migrate between experiments."""
import re,copy,hashlib,unicodedata

def normalize_text(value):return re.sub(r'\s+',' ',unicodedata.normalize('NFKC',str(value or '')).replace('−','-').replace('–','-').replace('—','-')).strip()
def error_definitions(text):
    text=normalize_text(text);out=[]
    if re.search(r'standard\s+errors?|\bS\.?E\.?M\.?\b|\bS\.?E\.?\b',text,re.I):out.append('SE')
    if re.search(r'standard\s+deviations?|\bS\.?D\.?\b',text,re.I):out.append('SD')
    return out

def sampling_year_candidates(sources):
    result=[]
    for s in sources:
        if 'table' in s['kind']:continue
        text=s['text']
        for m in re.finditer(r'[^.\n]{0,180}\b(?:sampl(?:ed|ing|es?\s+(?:were|was)\s+(?:taken|collected))|soil\s+(?:was|were)\s+collected)[^.\n]{0,220}',text,re.I):
            years=re.findall(r'\b(?:19|20)\d{2}\b',m.group())
            if years:result.append(dict(source_id=s['source_id'],physical_page=s['physical_page'],quote=m.group().strip(),years=sorted(set(years))))
    return result

def applicable_rules(row,inventory):
    return [r for r in inventory.get('measurement_basis_rules',[]) if r.get('outcome_domain')==row.get('outcome_domain') and (not r.get('metric_ids') or row.get('metric_id') in r['metric_ids']) and (not r.get('experiment_id') or r['experiment_id']==row.get('experiment_id')) and (not r.get('site_id') or r['site_id']==row.get('site_id'))]

def inherit_metadata(row,inv):
    row=copy.deepcopy(row)
    if row.get('year_inheritance_evidence'):
        row['measurement_year']=row.get('model_reported_measurement_year','')
    exp=next((e for e in inv.get('experiments',[]) if e['experiment_id']==row.get('experiment_id')),None)
    events=(exp or {}).get('sampling_events',[])
    events=[e for e in events if not e.get('site_id') or e['site_id']==row.get('site_id')]
    event_type='harvest' if row.get('outcome_domain')=='Yield' else 'sampling'
    def event_applies(e):
        if e.get('outcome_domains') and row.get('outcome_domain') not in e['outcome_domains']:return False
        text=' '.join(p['quote'] for p in e.get('provenance',[]))
        gas=bool(re.search(r'gas\s+sampl|flux\s+measure|gas\s+chamber',text,re.I))
        soil=bool(re.search(r'soil\s+sampl|soil.{0,25}cores',text,re.I))
        if gas and not soil and row.get('outcome_domain')!='CE/SCE/CO2':return False
        return True
    eligible=[e for e in events if e.get('year') and e.get('event_type')==event_type and event_applies(e)]
    years={str(e['year']) for e in eligible}
    for e in eligible:
        ranges=re.findall(r'\b((?:19|20)\d{2})\s*(?:to|through|[-–−])\s*(?:[A-Za-z]+\s+)?((?:19|20)\d{2})\b',' '.join([e.get('date_reported','')]+[p['quote'] for p in e.get('provenance',[])]),re.I)
        for lo,hi in ranges:years.update((lo,hi))
    if not row.get('measurement_year') and len(years)==1:
        row['model_reported_measurement_year']=row.get('measurement_year','');row['measurement_year']=next(iter(years));row['year_inheritance_evidence']=[p for e in eligible for p in e.get('provenance',[])]
    rules=applicable_rules(row,inv)
    selected=[r for r in rules if r['basis_rule_id']==row.get('basis_rule_id')]
    if not selected:
        specificity=lambda r:bool(r.get('experiment_id'))+bool(r.get('site_id'))
        if rules:
            best=max(map(specificity,rules));selected=[r for r in rules if specificity(r)==best]
    if len(selected)==1:
        rule=selected[0];row['basis_rule_id']=rule['basis_rule_id'];row['basis_rule']=rule
        basis=rule['basis_type']
        if basis=='fixed_depth':
            stock='stock' in str(row.get('outcome_metric','')).lower() or str(row.get('unit_reported','')) in ('Mg/ha','kg/ha','t/ha')
            row['measurement_basis']='fixed_depth_stock' if stock else 'soil_mass' if row['outcome_domain'] in ('SOC','MBC') else 'fixed_depth'
        elif basis=='equivalent_soil_mass':row['measurement_basis']='equivalent_soil_mass_corrected_stock'
        elif basis=='grain_moisture_adjusted':row['measurement_basis']='grain_yield_at_'+str(rule.get('moisture_percent_reported'))+'pct_moisture'
        elif basis in ('economic_price_equivalent','relative_change_percent'):row['measurement_basis']=basis
        row['basis_inheritance_evidence']=rule.get('provenance',[])
        if basis=='equivalent_soil_mass':
            row['reference_profile_soil_mass_Mg_ha']=rule.get('reference_soil_mass_Mg_ha')
            row['reference_profile_depth_top_cm']=rule.get('reference_depth_top_cm');row['reference_profile_depth_bottom_cm']=rule.get('reference_depth_bottom_cm')
            if row.get('equivalent_soil_mass_Mg_ha') is not None and row.get('equivalent_soil_mass_Mg_ha')==rule.get('reference_soil_mass_Mg_ha') and (row.get('soil_depth_top_cm'),row.get('soil_depth_bottom_cm'))!=(rule.get('reference_depth_top_cm'),rule.get('reference_depth_bottom_cm')):
                row['rejected_profile_mass_as_layer_mass']=row['equivalent_soil_mass_Mg_ha'];row['equivalent_soil_mass_Mg_ha']=None
    return row

def subgroup_dimensions(row):
    text=normalize_text(' '.join(str(row.get(k,'') or '') for k in ('x_label','column_context','panel_locator','row_context','stratum_label_reported','subgroup_context','measurement_basis','outcome_metric')))
    axis=normalize_text(row.get('x_label') or row.get('column_context') or '')
    dims={}
    # A narrow axis class is independent of the management/rotation name.
    pattern=r'(?<![\d.])(?:[<>≤≥]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?)\s*(?:(?:[μµu]m|mm)\b)?'
    match=re.search(pattern,axis)
    if match and not re.search(r'\bcm\b',axis,re.I) and (re.search(r'aggregate|particle|fraction|size|[μµu]m|mm|siev',text,re.I) or re.fullmatch(pattern,axis)):
        unit=re.search(r'\b([μµu]m|mm)\b',match.group(),re.I)
        if not unit:
            units=set(re.findall(r'(?<!\w)([μµu]m|mm)(?!\w)',text,re.I))
            unit_value=next(iter(units)) if len(units)==1 else 'reported_unit_unknown'
        else:unit_value=unit[1]
        unit_value='um' if unit_value in ('μm','µm','um') else unit_value
        value=re.sub(r'[μµu]m|mm','',match.group()).strip();value=re.sub(r'\s+','',value)
        value=re.sub(r'\d+(?:\.\d+)?',lambda m:format(float(m.group()),'g'),value)
        dims['aggregate_size_'+unit_value]=value
        # Preserve the reported fraction prefix (including inside/outside POM)
        # without a lookup table of paper-specific codes.
        prefix=axis[:match.start()].strip(' ():/')
        if prefix and re.search(r'[A-Za-z]',prefix):dims['fraction_label_reported']=prefix
    if re.search(r'\bdry[ -]?(?:siev|aggregate)',text,re.I):dims['sieving_method']='dry'
    if re.search(r'\bwet[ -]?(?:siev|aggregate)',text,re.I):
        if 'sieving_method' not in dims:dims['sieving_method']='wet'
        else:dims['sieving_method']='ambiguous_dry_and_wet'
    if row.get('sieving_method') in ('dry','wet'):dims['sieving_method']=row['sieving_method']
    compartment_text=normalize_text(row.get('subgroup_context') or text)
    pooled=bool(re.search(r'rhizosphere',compartment_text,re.I) and re.search(r'\bbulk\b',compartment_text,re.I) and re.search(r'marginal|pooled|overall|across',compartment_text,re.I))
    if pooled:dims['soil_compartment']='pooled_rhizosphere_and_bulk'
    elif re.search(r'non[ -]?rhizosphere|\bbulk(?:\s+soil)?\b',text,re.I):dims['soil_compartment']='bulk'
    elif re.search(r'\brhizosphere\b',text,re.I):dims['soil_compartment']='rhizosphere'
    for label in ('upper slope','middle slope','lower slope','summit','backslope','footslope'):
        if label in text.lower():dims['slope_position']=label
    depth=re.search(r'(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*cm\b',axis,re.I)
    if depth:dims['depth_cm']=format(float(depth[1]),'g')+'-'+format(float(depth[2]),'g')
    return dims

def apply_subgroups(row):
    dims=subgroup_dimensions(row)
    inherited=table_particle_dimensions(row)
    for key,value in inherited.items():
        if key in dims and dims[key]!=value:
            row.setdefault('quality_flags',[]).append('conflicting_table_particle_size_definition')
        else:dims[key]=value
    if not dims and not row.get('subgroup_context') and not row.get('interaction_factors'):return row
    original=row.get('source_stratum_label_reported',row.get('stratum_label_reported',''))
    # The registry stratum and local cell subgroup are separate evidence. Never
    # erase either when an additional axis (e.g. depth) was successfully parsed.
    if original:dims['reported_stratum']=normalize_text(original)
    subgroup=normalize_text(row.get('subgroup_context',''))
    if subgroup and not re.fullmatch(r'(?:unknown|not applicable|not_reported|none)',subgroup,re.I):dims['reported_subgroup']=subgroup
    for factor in row.get('interaction_factors',[]):
        name=normalize_text(factor['factor']).casefold();level=normalize_text(factor['level']).casefold()
        if name and level:dims['interaction_'+name]=level
    if dims:
        row.setdefault('source_stratum_id',row.get('stratum_id',''));row.setdefault('source_stratum_label_reported',row.get('stratum_label_reported',''))
        row['stratum_dimensions']=dims;label='; '.join(k+'='+dims[k] for k in sorted(dims))
        row['stratum_label_reported']=label;row['stratum_id']='stratum_'+hashlib.sha256(label.encode()).hexdigest()[:12]
        if 'ambiguous_dry_and_wet' in dims.values():row.setdefault('quality_flags',[]).append('ambiguous_sieving_method')
        if 'depth_cm' in dims:
            top,bottom=map(float,dims['depth_cm'].split('-'));row.update(soil_depth_top_cm=top,soil_depth_bottom_cm=bottom)
    return row


def table_particle_dimensions(row):
    """Match whole local component labels; preserve both size and raw unit."""
    context=normalize_text(' '.join(str(row.get(k,'') or '') for k in ('row_context','subgroup_context','source_stratum_label_reported','stratum_label_reported','x_label')))
    found=[]
    for definition in row.get('table_particle_size_map',[]):
        if any(re.search(r'(?<![\w])'+re.escape(normalize_text(alias))+r'(?![\w])',context,re.I) for alias in definition['aliases']):
            found.append(definition)
    distinct={(d['size_range_reported'],d['unit_reported']) for d in found}
    if len(distinct)>1:
        row.setdefault('quality_flags',[]).append('ambiguous_local_component_particle_size');return {}
    if not found:return {}
    definition=found[0];unit=definition['unit_reported']
    row['particle_size_inheritance_evidence']=found
    return {'aggregate_size_'+('um' if unit in ('µm','μm','um') else 'mm'):definition['size_range_reported'],'particle_size_original_unit':unit}

def completeness_warnings(inv,rows,bundle):
    warnings=[];candidates=sampling_year_candidates(bundle['sources'])
    if rows and candidates and not any(r.get('measurement_year') for r in rows):warnings.append(dict(priority='high',code='explicit_sampling_year_missing_from_all_observations',evidence=candidates))
    for r in rows:
        if r.get('uncertainty_value') is not None and r.get('uncertainty_type')=='unknown' and r.get('declared_error_types'):
            warnings.append(dict(priority='high',code='declared_uncertainty_not_inherited',observation_id=r.get('arm_observation_id'),definitions=r['declared_error_types']))
    return warnings

def planning_identity_warnings(row,job,arms):
    result=[]
    for note in job.get('planning_unresolved',[]):
        if not re.search(r'assign.{0,100}(?:position|guess)|legend.{0,70}(?:mismatch|unclear)|rather than matching|cannot.{0,40}(?:assign|match)',note,re.I):continue
        mentioned=[a['arm_id'] for a in arms.values() if len(a['arm_label_reported'])>=2 and re.search(r'(?<!\w)'+re.escape(a['arm_label_reported'])+r'(?!\w)',note)]
        if mentioned and row['arm_id'] not in mentioned:continue
        methods=[x for x in ('dry','wet') if re.search(r'\b'+x+r'\b',note,re.I)]
        if len(methods)==1 and row.get('sieving_method') and row['sieving_method']!=methods[0]:continue
        result.append(note)
    return result
