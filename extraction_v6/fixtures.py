"""Clearly synthetic responses on real evidence packets, for offline execution only."""
import copy
import json
from . import schema

def blank(s):
    if 'enum' in s:
        for default in (None,'unclear','unknown','not_reported','not_applicable',''):
            if default in s['enum']: return default
        return s['enum'][0]
    typ=s.get('type')
    if isinstance(typ,list):
        if 'null' in typ:return None
        typ=typ[0]
    if typ=='object':return {k:blank(v) for k,v in s['properties'].items()}
    if typ=='array':return []
    if typ=='string':return ''
    if typ=='boolean':return False
    if typ=='integer':return s.get('minimum',0)
    if typ=='number':return 0
    return None

def inventory(packet):
    inv=blank(schema.INV)
    inv['paper'].update(title='MOCK DESIGN ON REAL PACKET '+packet['paper_id'],study_design_class='field_experiment')
    exp=blank(schema.INV['properties']['experiments']['items'])
    exp.update(experiment_id='mock_exp',experiment_family_id='mock_family',site_name='MOCK SITE',country='unclear',
        n_scope='independent_units_per_arm',replicates_per_treatment=3,experimental_unit='plot',independent_n_quote='MOCK n=3',
        design_type='randomized_complete_block',repeated_measurement=True)
    inv['experiments']=[exp]
    for ident,label,category in (('a','MOCK NT','NT'),('b','MOCK CT','CT')):
        arm=blank(schema.INV['properties']['treatment_arms']['items'])
        arm.update(arm_id=ident,experiment_id='mock_exp',arm_label_reported=label,independent_n=3,n_unit='plots',
            arm_estimand_type='factorial_cell',reference_plot=False,independent_n_quote='MOCK n=3',
            single_level_no_averaging=True)
        arm['metadata'].update(tillage_category=category,residue_management='retained_surface',
            rotation_temporal='no',cover_crop_present='no',intercrop_present='no')
        inv['treatment_arms'].append(arm)
    comparison=blank(schema.INV['properties']['comparisons']['items'])
    comparison.update(comparison_id='mock_comp',experiment_id='mock_exp',treatment_arm_id='a',control_arm_id='b',contrast_type='tillage_only')
    comparison['metadata']['cointerventions_balanced']='yes'
    inv['comparisons']=[comparison]
    site=blank(schema.SITE);site.update(site_id='mock_site',site_name='MOCK SITE',experiment_id='mock_exp')
    inv['site_registry']=[site]
    for ident,domain,metric_name,pool in (('yield','Yield','grain_dry','not_applicable'),('soc','SOC','soc_concentration','bulk_soil')):
        metric=blank(schema.METRIC);metric.update(metric_id=ident,outcome_domain=domain,outcome_metric=metric_name)
        metric['metadata']['carbon_pool']=pool
        inv['metric_registry'].append(metric)
    for index,kind in enumerate(('table','figure')):
        source=blank(schema.SOURCE)
        source.update(source_id='mock_'+kind,
            physical_page=1,page_regions=[{'physical_page':1,'bbox_normalized':None,'source_complete':False}],kind=kind,
            table_figure_id=('Table' if kind=='table' else 'Figure')+' MOCK',include=True,
            rule_code='MOCK_INCLUDED',reason='Synthetic execution fixture, no scientific extraction',
            aggregation_level='cell',uncertainty_type='SD',expected_cell_count=2)
        for ident in ('a','b'):
            cell=blank(schema.GRID)
            cell.update(cell_id=kind+'_'+ident,arm_id=ident,experiment_id='mock_exp',site_id='mock_site',
                outcome_domain='Yield' if kind=='table' else 'SOC',outcome_metric='grain_dry' if kind=='table' else 'soc_concentration',
                metric_id='yield' if kind=='table' else 'soc',supporting_variable='',carbon_pool='not_applicable' if kind=='table' else 'bulk_soil',
                carbon_pool_label='',measurement_basis='dry grain' if kind=='table' else 'soil mass',measurement_year='2000',
                season_label='annual',timepoint_scope='seasonal_aggregate',timepoint_within_year='average',crop_name='wheat',crop_phase='harvest',
                crop_scope='target',is_marginal_mean=False,row_context='MOCK '+ident,column_context='MOCK mean',
                source_row_index=1,source_column_index=1 if ident=='a' else 2,unit_reported='Mg/ha' if kind=='table' else 'g/kg',
                uncertainty_type='SD',aggregation_level='cell')
            source['grid'].append(cell)
        inv['source_registry'].append(source)
    inv['admission_confirmed']=True;inv['admission_reason']='MOCK';inv['source_limitations']=['Mock design and responses; original PDF only supplies packet plumbing.']
    return inv

def blind_inventory(inv):
    labels={a['arm_id']:a['arm_label_reported'] for a in inv['treatment_arms']}
    return {'sources':[{'physical_page':s['physical_page'],'kind':s['kind'],'table_figure_id':s['table_figure_id'],
            'physical_pages':[r['physical_page'] for r in s['page_regions']],
            'panel_id':s['panel_id'],'outcomes':sorted({g['outcome_metric'] for g in s['grid']}),
            'arm_labels':sorted({labels[g['arm_id']] for g in s['grid']}),'expected_cell_count':s['expected_cell_count']} for s in inv['source_registry']],
            'arms':[{'arm_label_reported':a['arm_label_reported'],'independent_n':a['independent_n'],'n_unit':a['n_unit'],
                      'quote':a['independent_n_quote'],'metadata':a['metadata']} for a in inv['treatment_arms']],
            'sites':inv['site_registry'],'metrics':inv['metric_registry']}

def value(grid,source):
    cell=blank(schema.VALUE)
    mean=6.0 if grid['arm_id']=='a' else 5.0
    cell.update(cell_id=grid['cell_id'],value_raw=str(mean),mean_value=mean,uncertainty_type='SD',uncertainty_value=.5,
        unit_reported=grid['unit_reported'],independent_n=3,n_unit='plots',uncertainty_n_scope='independent_units_per_arm',
        uncertainty_n_quote='MOCK independent replicated plots',status='read',missing_reason='',physical_page=source['physical_page'],
        location='MOCK row/column '+grid['cell_id'],quote='MOCK value '+str(mean)+' SD 0.5',
        visual_locator='MOCK panel A '+grid['arm_id'] if source['kind']=='figure' else '',
        reading_interval_low=mean-.2 if source['kind']=='figure' else None,reading_interval_high=mean+.2 if source['kind']=='figure' else None,
        is_change_score=False,is_baseline_zero=False)
    return cell

def responder(packet):
    inv=inventory(packet)
    def answer(phase,messages):
        if phase=='inventory': return copy.deepcopy(inv)
        if phase=='inventory_blind':
            result=blind_inventory(inv)
            result['arms'][0]['metadata']['residue_management']='unclear'
            return result
        if phase=='inventory_reconcile':
            result=copy.deepcopy(inv);result['treatment_arms'][0]['metadata']['residue_management']='unclear';return result
        payload=json.loads(messages[0]['content'][0]['text'])
        cells=[value(g,payload['source']) for g in payload['grid']]
        if phase.startswith('extract_') and payload['source']['kind']=='table': cells[0]['mean_value']=7.0
        return {'cells':cells}
    return answer
