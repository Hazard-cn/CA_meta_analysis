"""Semantic keys with raw values retained; no paper-specific mappings."""
import copy,re,unicodedata
from common import hashtext
from evidence_rules import inherit_metadata,apply_subgroups,normalize_text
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
    clean=re.sub(r'[\s^{}$·\\]','',s)
    if clean in ('Mg/ha','Mgha-1','MgCha-1','MgC/ha'):return 'Mg/ha'
    if clean in ('mg/ha','mgha-1','mgCha-1','mgC/ha'):return 'mg/ha'
    z=clean.lower();z=z.replace('soil','').replace('dry','').replace('of','')
    z=z.replace('carbon','c')
    mapping={'gkg-1':'g/kg','gckg-1':'g/kg','g/kg':'g/kg','mgkg-1':'mg/kg','mgckg-1':'mg/kg','mg/kg':'mg/kg','ugg-1':'mg/kg','ugcg-1':'mg/kg','kgha-1':'kg/ha','kg/ha':'kg/ha','tha-1':'Mg/ha','t/ha':'Mg/ha','mgcha-1':'Mg/ha','mgha-1':'Mg/ha','mg/ha':'Mg/ha','%':'%','dwt%':'%','%dwt':'%','gg-1':'g/g','m3m-3':'m3/m3','cm3cm-3':'m3/m3','mm':'mm','cm':'cm'}
    return mapping.get(z,value or '')
def metric_key(row):
    domain=row['outcome_domain'];unit=normalize_unit(row.get('unit_reported'));text=' '.join(str(row.get(k,'')) for k in ('outcome_metric','outcome_name_reported','measurement_basis')).casefold()
    if domain=='SOC' and unit in ('Mg/ha','kg/ha','mg/ha'):return 'soil_organic_carbon_stock','soil_area'
    if domain=='SOC' and unit in ('g/kg','mg/kg','%'):return 'soil_organic_carbon_concentration','soil_mass'
    if domain=='MBC':return 'microbial_biomass_carbon_concentration','soil_mass'
    if domain=='SWC':
        if 'wfps' in text or 'filled pore' in text:return 'water_filled_pore_space','pore_volume'
        if unit in ('mm','cm'):return ('soil_water_storage_change' if row.get('is_change_score') else 'soil_water_storage'),'soil_profile_water'
        if unit=='m3/m3' or 'volumetric' in text:return 'volumetric_soil_water_content','soil_volume'
        if unit in ('%','g/g') and any(x in text for x in ('gravimetric','dwt','dry weight','moisture')):return 'gravimetric_soil_water_content','soil_mass'
    if domain=='Yield' and not any(x in text for x in ('equivalent','straw','biomass','price')):return 'grain_yield','harvest_area'
    return row.get('outcome_metric',''),row.get('measurement_basis','')
def normalize_row(row,inv,legacy=False):
    row=copy.deepcopy(row);fields=('site_id','site_name_reported','stratum_id','stratum_label_reported','outcome_metric','measurement_basis','unit_reported','season_label','timepoint_within_year');before={k:row.get(k) for k in fields}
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
    else:row['outcome_metric'],row['measurement_basis']=metric_key(row)
    row['unit_reported']=normalize_unit(row.get('unit_reported'))
    row['outcome_metric']=metric_key(row)[0]
    row=inherit_metadata(row,inv)
    context=' '.join(str(row.get(k,'') or '') for k in ('row_context','column_context','outcome_name_reported','measurement_basis'))
    descriptor=' '.join(str(row.get(k,'') or '') for k in ('column_context','outcome_name_reported'))
    basis_rule=row.get('basis_rule',{})
    if row.get('outcome_domain')=='Yield':
        relative=bool(re.search(r'relative.*yield|yield.*(?:increase|change|response).*%|yield increase',descriptor,re.I) and (row.get('unit_reported')=='%' or '%' in descriptor))
        moisture=basis_rule.get('basis_type')=='grain_moisture_adjusted' or bool(re.search(r'moisture[ -]?adjusted|adjusted.{0,40}moisture|moisture.{0,40}adjusted',context,re.I))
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
        elif re.search(r'adjusted',descriptor,re.I):
            row.update(outcome_metric='grain_yield',yield_basis='adjustment_unspecified')
            row.setdefault('quality_flags',[]).append('ambiguous_yield_adjustment_basis')
        elif not re.search(r'silage|straw|biomass|forage',context,re.I):
            row.update(outcome_metric='grain_yield',measurement_basis=row.get('measurement_basis') or 'harvest_area',yield_basis='raw_grain')
    # A true per-row mass layer is distinct from a method's total profile reference.
    if re.search(r'equivalent soil mass|\bESM\b',context,re.I) and basis_rule.get('basis_type')!='fixed_depth':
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
    row['semantic_original']=before;row['semantic_normalization_changes']={k:[before.get(k),row.get(k)] for k in fields if before.get(k)!=row.get(k)}
    return row
