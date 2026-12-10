"""Shared scientific identity mapping. Specific identities precede lexical hints.

No paper IDs or values enter this mapping. Ambiguous names remain unresolved.
"""
import re
import unicodedata


def norm(value):
    return re.sub(r'\s+',' ',unicodedata.normalize('NFKC',str(value)).casefold().replace('_',' ')).strip()


EFFICIENCY = {
    'WP_irrigation_rain': r'\bwp irrigation rain\b|irrigation\s*\+\s*rain',
    'WP_irrigation': r'\bwp irrigation\b(?! rain)|irrigation water productivity',
    'WUE_biomass': r'\bwue biomass\b|biomass.*(?:efficiency|transpiration)',
    'precipitation_use_efficiency_grain': r'precipitation use efficiency|\bpue\b',
    'transpiration_efficiency_grain': r'transpiration efficiency grain|grain\s*/\s*transpiration',
    'WUE_ET': r'\bwue et(?: grain)?\b|evapotranspiration',
    'PFP_N': r'\bpfp n\b|partial factor productivity',
    'AE_N': r'\bae n\b|agronomic efficiency',
    'RE_N': r'\bre n\b|recovery efficiency',
    'IE_N': r'\bie n\b|internal efficiency',
}

# Case-sensitive soil-fraction notation is resolved before normalization:
# M (macroaggregate), m (free microaggregate), mM (occluded microaggregate).
FRACTION_SYMBOLS={
 'cPOM_M':'coarse pom within macroaggregates','iPOM_m':'intra pom within free microaggregates',
 'iPOM_mM':'intra pom within occluded microaggregates','LF_m':'light fraction within free microaggregates',
 'LF_mM':'light fraction within occluded microaggregates','s + c_M':'silt clay within macroaggregates',
 's + c_m':'silt clay within free microaggregates','s + c_mM':'silt clay within occluded microaggregates',
}


def canonical_outcome(name, basis='', domain='', pool='', label=''):
    text=norm(name);definition=text+' '+norm(basis)
    efficiency='';status='resolved';reason='specific outcome identity'
    # Explicit identities only. Broad 'water', 'fraction', 'associated' or
    # 'yield' hints must never outrank runoff or an efficiency definition.
    if re.search(r'\brunoff\b',text):
        actual='Runoff';metric='runoff_coefficient' if 'coefficient' in text else 'runoff_depth'
    elif re.search(r'\b(?:wue|pue|swue|wp irrigation|pfp n|ae n|re n|ie n|nue)\b|(?:water|precipitation|nitrogen) use efficiency|transpiration efficiency|factor productivity|agronomic efficiency|recovery efficiency|internal efficiency',text) or name in EFFICIENCY:
        actual='NUE' if re.search(r'nitrogen|\bnue\b|\b(?:pfp n|ae n|re n|ie n)\b',text) else 'WUE'
        found=[key for key,pat in EFFICIENCY.items() if re.search(pat,definition)]
        efficiency=name if name in EFFICIENCY else found[0] if len(found)==1 else 'unresolved:'+definition.strip()
        if efficiency.startswith('unresolved:'):status='unresolved';reason='efficiency denominator or numerator not uniquely specified'
        metric=efficiency
    elif re.search(r'\bmbc\b|microbial biomass',text):
        actual='MBC';metric='mbc_stock' if 'stock' in text else 'mbc_concentration'
        if re.search(r'\bc[34][ -]mbc',text):metric=text.replace(' concentration','')
    elif re.search(r'\bnee\b|net ecosystem exchange',text):actual='ecosystem_exchange';metric='nee_cumulative' if re.search(r'sum|cumulative',text) else 'nee_rate'
    elif re.search(r'\breco\b|ecosystem respiration',text):actual='ecosystem_respiration';metric='reco_cumulative' if re.search(r'sum|cumulative',text) else 'reco_rate'
    elif re.search(r'\bgpp\b|gross primary productivity',text):actual='GPP';metric='gpp_cumulative' if re.search(r'sum|cumulative',text) else 'gpp_rate'
    elif 'organic matter' in text:actual='SOM';metric='som_concentration'
    elif re.search(r'\btotal carbon\b',text):actual='total_carbon';metric='total_carbon_stock' if 'stock' in text else 'total_carbon_concentration'
    elif 'bulk density' in text:actual='SOC';metric='bulk_density'
    elif re.search(r'\bco2\b',text):actual='CE/SCE/CO2';metric='cumulative_season' if 'cumulative' in text else 'flux_rate'
    elif re.search(r'\b(?:soc|toc|oc)\b|organic (?:carbon|c)\b|\bsoil c\b|\bc (?:content|stock|stocks)\b|(?:associated|fraction).*\b(?:c|carbon)\b|\bc-(?:clay|coarse silt|fine silt|sand|lf)\b|\bpom-c\b|\bflf\+olfc\b|\btotal carbon\b',text):
        actual='SOC'
        if re.search(r'/soc|proportion|relative index',text):metric='soc_relative_index'
        elif re.search(r'(?:sequestration|accumulation|change).*rate|sequestration / accumulation',text):metric='soc_sequestration_rate'
        elif re.search(r'change|difference|increase',text):metric='soc_stock_change'
        elif 'stock' in text:metric='soc_stock'
        elif 'volumetric' in definition:metric='soc_volumetric_concentration'
        else:metric='soc_concentration'
    elif re.search(r'\b(?:swc|vwc|wfps)\b|soil water|soil moisture|water content|profile storage|profile water|water storage|^volumetric$|^gravimetric$',text):
        actual='SWC'
        if 'wfps' in text:metric='WFPS'
        elif 'depletion' in text or 'storage change' in text:metric='signed_water_depletion'
        elif re.search(r'storage|profile water.*\bmm\b',text):metric='profile_storage_mm'
        elif re.search(r'volumetric|\bvwc\b|m3 m-3|m3/m3',definition):metric='volumetric'
        elif 'gravimetric' in definition:metric='gravimetric'
        else:metric='unclear'
    elif 'yield' in text or text in ('grain dry','grain moisture std'):
        actual='Yield';metric='grain_yield'
    elif 'cost' in text:actual='Cost';metric='total_cost'
    elif name in {'MBC':('fumigation_extraction','SIR','other','unclear'),
                  'CE/SCE/CO2':('flux_rate','cumulative_season','unclear'),
                  'Cost':('total_cost','unclear'),'SWC':('WFPS','signed_water_depletion','unclear'),
                  'SOC':('bulk_density','unclear')}.get(domain,()):
        actual=domain;metric=name
    else:actual='unresolved';metric='unresolved:'+text;status='unresolved';reason='name alone does not identify the scientific outcome'
    if domain and actual!=domain:
        status='conflict';reason='declared domain contradicts specific outcome identity'
    if actual=='SOC':
        if not pool:
            if 'bound' in definition or text in ('ca-oc','fe/al-oc'):pool='chemically_bound'
            elif re.search(r'light|\blf\b|\bflf\b|\bolf\b|\bmahf\b|heavy|density fraction|flf\+olfc',definition):pool='other_fraction'
            elif re.search(r'particle|particulate|\bpom\b|\bcpom\b|\bipom\b|sand|silt|clay|s \+ c',definition):pool='particle_size_fraction'
            elif 'aggregate' in definition:pool='aggregate_fraction'
            elif re.search(r'non[- ]labile',definition):pool='other_fraction'
            elif 'labile' in definition:pool='labile_fraction'
            elif 'fraction' in definition or re.search(r'\bc[34][ -]soc',text):pool='other_fraction'
            else:pool='bulk_soil'
        if not label and pool!='bulk_soil':
            label=re.sub(r'^soc\s*(?:fraction\s*)?(?:stock|concentration)?\s*:?\s*','',text)
            label=re.sub(r'[- ]associated\s+c\s+concentration$|\s+soc\s+concentration$|\s+c\s+concentration$','',label)
            label=re.sub(r'\s+fraction$','',label)
            short={'c-clay':'clay','c-coarse silt':'coarse silt','c-fine silt':'fine silt','c-sand':'sand','ca-oc':'ca-bound','fe/al-oc':'fe/al-bound','c-lf':'light-fraction'}
            label=short.get(label,label)
            symbol=next((v for k,v in FRACTION_SYMBOLS.items() if str(name).endswith(' in '+k)),None)
            if symbol:label=symbol
            label=re.sub(r'^(very labile|non[- ]labile|labile)\s+(?:soc|oc)\s+stock.*$',r'\1',label)
            label=re.sub(r'^(macro|micro)aggregates total soc stock.*$',r'\1aggregate',label)
            label=re.sub(r'^silt \+ clay total soc stock.*$','silt + clay',label)
            label=re.sub(r'^(c[34]-soc) concentration$',r'\1',label)
            if label=='free plus occluded light fraction carbon stock':label='flf plus olf'
    if metric=='unclear' and status!='conflict':status='unresolved';reason='measurement definition not specified by name or basis'
    if actual!='SOC':pool='';label=''
    outcome={'Yield':'grain yield','WUE':'water use efficiency','NUE':'nitrogen use efficiency',
             'Runoff':metric.replace('_',' '),'MBC':'microbial biomass c stock' if metric=='mbc_stock' else 'microbial biomass carbon',
             'SWC':'soil water storage' if metric=='profile_storage_mm' else 'soil water depletion' if metric=='signed_water_depletion' else 'soil water content',
             'CE/SCE/CO2':'CO2 cumulative' if metric=='cumulative_season' else 'CO2 flux rate','Cost':'total cost'}.get(actual,metric)
    if actual=='MBC' and metric.startswith(('c3','c4')):outcome=metric
    if actual=='SWC' and metric in ('volumetric','gravimetric') and metric not in norm(basis):basis=(basis+' '+metric).strip()
    label=FRACTION_SYMBOLS.get(label,label)
    return {'outcome_domain':actual,'outcome_metric':metric,'outcome':outcome,'efficiency_definition':efficiency,
            'carbon_pool':pool,'carbon_pool_label':norm(label).replace('-',' '),'measurement_basis':basis,
            'mapping_status':status,'mapping_reason':reason}
