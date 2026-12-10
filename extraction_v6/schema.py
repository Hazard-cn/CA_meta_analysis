"""Strict schemas extending the isolated five-table contracts, never v5.11."""
import copy
import jsonschema
from .legacy import contracts as c
from .legacy.metadata_schema import ARM_FIELDS, COMPARISON_FIELDS, COORD_FIELDS, SOC_FIELDS

def obj(fields):
    return c.obj(fields)

def extend(schema, fields):
    result = copy.deepcopy(schema)
    result['properties'].update(fields)
    result['required'] = list(result['properties'])
    return result

POOL = c.enum('bulk_soil', 'aggregate_fraction', 'particle_size_fraction', 'labile_fraction', 'chemically_bound', 'other_fraction', 'not_applicable', 'unclear')
TIME = c.enum('seasonal_aggregate', 'single_season_measurement', 'repeated_measures', 'date', 'multi_year_mean', 'unclear')
METRICS_BY_DOMAIN = {
 'Yield':('grain_dry','grain_moisture_std','grain_yield','unclear'),
 'SOC':('soc_concentration','soc_stock','soc_stock_change','soc_sequestration_rate','soc_relative_index','bulk_density','unclear'),
 'MBC':('fumigation_extraction','SIR','other','unclear'),
 'SWC':('volumetric','gravimetric','profile_storage_mm','WFPS','signed_water_depletion','unclear'),
 'CE/SCE/CO2':('flux_rate','cumulative_season','unclear'),
 'Cost':('total_cost','unclear'),
 'WUE':('WUE_ET','WP_irrigation','WP_irrigation_rain','WUE_biomass','transpiration_efficiency_grain','precipitation_use_efficiency_grain','unclear'),
 'NUE':('PFP_N','AE_N','RE_N','IE_N','unclear'),
 'Runoff':('runoff_depth','runoff_coefficient','unclear')}
GRID = obj({
 'cell_id': c.S, 'arm_id': c.S, 'experiment_id': c.S, 'site_id': c.S,
 'outcome_domain': c.OUTCOMES, 'outcome_metric': c.enum(*sorted({v for values in METRICS_BY_DOMAIN.values() for v in values})), 'metric_id':c.S,
 'supporting_variable':c.enum('','bulk_density'),
 'carbon_pool': POOL, 'carbon_pool_label': c.S, 'measurement_basis': c.S,
 'measurement_year': c.S, 'season_label': c.S, 'timepoint_scope': TIME,
 'timepoint_within_year': c.S, 'crop_name': c.S, 'crop_phase': c.S,
 'crop_scope': c.enum('target', 'non_target', 'rotation_fallow', 'unclear'),
 'soil_depth_top_cm': c.N, 'soil_depth_bottom_cm': c.N,
 'is_marginal_mean': c.B, 'row_context': c.S, 'column_context': c.S,
 'source_row_index': c.I, 'source_column_index': c.I,
 'unit_reported': c.S, 'uncertainty_type': c.OBS['properties']['uncertainty_type'],
 'aggregation_level': c.enum('cell', 'marginal', 'multi_year_mean', 'pooled', 'unclear')})
SOURCE = obj({
 'source_id': c.S, 'physical_page': {'type':'integer','minimum':1},
 'page_regions':c.arr(obj({'physical_page':{'type':'integer','minimum':1},
    'bbox_normalized':{'type':['array','null'],'items':{'type':'number','minimum':0,'maximum':1},'minItems':4,'maxItems':4},
    'source_complete':{'type':'boolean'}})),
 'kind': c.enum('table','figure','text'), 'table_figure_id': c.S, 'panel_id': c.S,
 'include': {'type':'boolean'}, 'rule_code': c.S, 'reason': c.S,
 'aggregation_level': c.S, 'uncertainty_type': c.S,
 'expected_cell_count': {'type':'integer','minimum':0}, 'grid': c.arr(GRID)})
SITE = obj({'site_id':c.S,'site_name':c.S,'experiment_id':c.S,'metadata':obj(COORD_FIELDS),'provenance':c.PROV})
SOC_METADATA = obj({**SOC_FIELDS,'carbon_pool':POOL})
METRIC = obj({'metric_id':c.S,'outcome_metric':c.S,'outcome_domain':c.OUTCOMES,'carbon_pool_label':c.S,'metadata':SOC_METADATA,'provenance':c.PROV})
INV = extend(c.INVENTORY, {
 'experiments': c.arr(extend(c.EXPERIMENT, {'metadata': obj(COORD_FIELDS), 'independent_n_quote': c.S})),
 'treatment_arms': c.arr(extend(c.ARM, {'metadata': obj(ARM_FIELDS), 'factor_levels':c.S,
   'reference_plot': {'type':'boolean'}, 'independent_n_quote': c.S})),
 'comparisons': c.arr(extend(c.COMPARISON, {'metadata': obj(COMPARISON_FIELDS)})),
 'site_registry':c.arr(SITE),'metric_registry':c.arr(METRIC),
 'source_registry': c.arr(SOURCE), 'sampling_times': c.arr(c.S)})
INV['properties'].pop('assets',None)
INV['required']=[k for k in INV['required'] if k!='assets']
# P1 transmits factored dimensions, never the expanded per-cell GRID records.
# GRID and INV remain the deterministic, frozen downstream contracts.
AXIS_FIELDS = {
 'arms':('arm_id','row_context','source_row_index','source_column_index'),
 'periods':('measurement_year','season_label','timepoint_scope','timepoint_within_year'),
 'depths':('soil_depth_top_cm','soil_depth_bottom_cm'),
 'crops':('crop_name','crop_phase','crop_scope'),
 'pools':('metric_id','carbon_pool','carbon_pool_label','column_context'),
}
FIXED_FIELDS=tuple(k for k in GRID['properties'] if k!='cell_id' and not any(k in v for v in AXIS_FIELDS.values()))
GRID_BLOCK=obj({
 'block_id':c.S,
 'fixed':obj({k:GRID['properties'][k] for k in FIXED_FIELDS}),
 **{axis:c.arr(obj({'dimension_id':c.S,**{k:GRID['properties'][k] for k in fields}})) for axis,fields in AXIS_FIELDS.items()},
 'exclusions':c.arr(obj({**{axis:c.arr(c.S) for axis in AXIS_FIELDS},'reason':c.S})),
 'expected_cell_count':{'type':'integer','minimum':0},
})
COMPACT_SOURCE=copy.deepcopy(SOURCE)
COMPACT_SOURCE['properties'].pop('grid')
COMPACT_SOURCE=extend(COMPACT_SOURCE,{'grid_blocks':c.arr(GRID_BLOCK)})
COMPACT_INV=extend(INV,{'source_registry':c.arr(COMPACT_SOURCE)})
VALUE = obj({
 'cell_id': c.S, 'value_raw': c.S, 'mean_value': c.N,
 'uncertainty_type': c.OBS['properties']['uncertainty_type'], 'uncertainty_value': c.N,
 'unit_reported': c.S, 'independent_n': c.I,
 'n_unit': c.ARM['properties']['n_unit'],
 'uncertainty_n_scope': c.OBS['properties']['uncertainty_n_scope'],
 'uncertainty_n_quote': c.S,
 'status': c.enum('read','not_reported','not_extractable','not_applicable','ambiguous'),
 'missing_reason': c.S, 'physical_page': {'type':'integer','minimum':1},
 'location': c.S, 'quote': c.S, 'visual_locator': c.S,
 'reading_interval_low': c.N, 'reading_interval_high': c.N,
 'is_change_score': c.B, 'is_baseline_zero': c.B})
EXTRACT = obj({'cells':c.arr(VALUE)})
BLIND = obj({
 'sources': c.arr(obj({'physical_page':{'type':'integer'},'physical_pages':c.arr({'type':'integer','minimum':1}),'kind':c.S,'table_figure_id':c.S,'panel_id':c.S,'outcomes':c.arr(c.S),'arm_labels':c.arr(c.S),'expected_cell_count':{'type':'integer'}})),
 'arms': c.arr(obj({'arm_label_reported':c.S,'independent_n':c.I,'n_unit':c.S,'quote':c.S,'metadata':obj(ARM_FIELDS)})),
 'sites':c.arr(SITE),'metrics':c.arr(METRIC)})

def validate(value, schema):
    jsonschema.Draft202012Validator(schema).validate(value)

def api_schema(schema):
    """Make implicit legacy enum types explicit for provider strict JSON schemas."""
    if isinstance(schema,list): return [api_schema(v) for v in schema]
    if not isinstance(schema,dict): return schema
    result={k:api_schema(v) for k,v in schema.items()}
    if 'enum' in result and 'type' not in result:
        kinds=[]
        for value in result['enum']:
            kind='null' if value is None else 'boolean' if isinstance(value,bool) else 'number' if isinstance(value,(int,float)) else 'string'
            if kind not in kinds:kinds.append(kind)
        result['type']=kinds[0] if len(kinds)==1 else kinds
    return result

def validate_inventory(inv):
    validate(inv, INV)
    exps = {r['experiment_id'] for r in inv['experiments']}
    arms = {r['arm_id']:r for r in inv['treatment_arms']}
    metrics = {r['metric_id']:r for r in inv['metric_registry']}
    sites = {r['site_id']:r for r in inv['site_registry']}
    if len(exps)!=len(inv['experiments']) or len(arms)!=len(inv['treatment_arms']):
        raise ValueError('Duplicate design ID')
    for arm in arms.values():
        if arm['experiment_id'] not in exps: raise ValueError('Unknown arm experiment')
    for comp in inv['comparisons']:
        if any(comp[k] not in arms for k in ('treatment_arm_id','control_arm_id')): raise ValueError('Unknown comparison arm')
    sources, cells = set(), set()
    for source in inv['source_registry']:
        if source['source_id'] in sources: raise ValueError('Duplicate source ID')
        sources.add(source['source_id'])
        pages=[p['physical_page'] for p in source['page_regions']]
        if not pages or pages!=sorted(set(pages)) or pages[0]!=source['physical_page']:
            raise ValueError('Invalid source page span')
        if source['expected_cell_count'] != len(source['grid']): raise ValueError('Frozen grid count mismatch')
        for cell in source['grid']:
            if cell['cell_id'] in cells: raise ValueError('Duplicate cell ID')
            cells.add(cell['cell_id'])
            if cell['arm_id'] not in arms or arms[cell['arm_id']]['experiment_id'] != cell['experiment_id']:
                raise ValueError('Grid arm/experiment mismatch')
            if cell['outcome_metric'] not in METRICS_BY_DOMAIN[cell['outcome_domain']]:
                raise ValueError('Metric/domain controlled vocabulary mismatch')
            metric=metrics.get(cell['metric_id'])
            if not metric or any(metric[k]!=cell[k] for k in ('outcome_domain','outcome_metric','carbon_pool_label')):
                raise ValueError('Grid metric registry mismatch')
            if metric['metadata']['carbon_pool']!=cell['carbon_pool']:
                raise ValueError('Grid carbon pool registry mismatch')
            if cell['site_id'] and (cell['site_id'] not in sites or sites[cell['site_id']]['experiment_id']!=cell['experiment_id']):
                raise ValueError('Grid site registry mismatch')
