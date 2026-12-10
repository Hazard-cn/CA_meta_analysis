"""Deterministic compact P1 grid expansion and offline capacity profiles."""
import copy
import itertools
import json
import math
from . import schema

OUTPUT_CEILING=32768
REASONING_ALLOWANCE=4096


def expand_inventory(compact):
    schema.validate(compact,schema.COMPACT_INV)
    inv=copy.deepcopy(compact)
    block_ids=set()
    for source in inv['source_registry']:
        grid=[]
        for block in source.pop('grid_blocks'):
            bid=block['block_id']
            if not bid or bid in block_ids:raise ValueError('Duplicate or empty global block ID')
            block_ids.add(bid)
            for axis in schema.AXIS_FIELDS:
                ids=[r['dimension_id'] for r in block[axis]]
                if not ids or len(set(ids))!=len(ids):raise ValueError('Empty or duplicate compact dimension')
                for exclusion in block['exclusions']:
                    if not exclusion['reason'] or set(exclusion[axis])-set(ids):raise ValueError('Invalid exclusion selector or missing reason')
            count=0;used=set()
            for values in itertools.product(*(block[axis] for axis in schema.AXIS_FIELDS)):
                dimensions=dict(zip(schema.AXIS_FIELDS,values))
                matched=[i for i,e in enumerate(block['exclusions']) if all(not e[a] or dimensions[a]['dimension_id'] in e[a] for a in dimensions)]
                if matched:used.update(matched);continue
                cell=copy.deepcopy(block['fixed'])
                for axis,fields in schema.AXIS_FIELDS.items():cell.update({k:dimensions[axis][k] for k in fields})
                # Singleton dimension IDs may be empty; identifiers remain
                # globally checked against collisions by validate_inventory.
                ids=[bid]+[dimensions[a]['dimension_id'] for a in schema.AXIS_FIELDS if a!='arms']+[dimensions['arms']['dimension_id']]
                cell['cell_id']='_'.join(x for x in ids if x)
                grid.append(cell);count+=1
            if used!=set(range(len(block['exclusions']))):raise ValueError('Exclusion selects no cell')
            if count!=block['expected_cell_count']:raise ValueError('Compact block count mismatch')
        source['grid']=grid
        if len(grid)!=source['expected_cell_count']:raise ValueError('Compact source count mismatch')
        if source['include'] and not grid:raise ValueError('Included compact source has no cells')
    schema.validate_inventory(inv)
    return inv


def compact_inventory(inv):
    """Test-fixture adapter only. Production model responses must be compact.

    Existing offline fixtures encode cell IDs ending in their arm ID. Group
    their equal fixed dimensions and retain explicit non-Cartesian exclusions.
    """
    result=copy.deepcopy(inv)
    for source in result['source_registry']:
        groups={};blocks=[]
        for cell in source.pop('grid'):
            suffix='_'+cell['arm_id']
            if not cell['cell_id'].endswith(suffix):raise ValueError('Fixture cell ID must end in arm ID')
            prefix=cell['cell_id'][:-len(suffix)]
            fixed={k:cell[k] for k in schema.FIXED_FIELDS}
            key=(prefix,json.dumps(fixed,sort_keys=True))
            groups.setdefault(key,[]).append(cell)
        for (prefix,_),cells in groups.items():
            block={'block_id':prefix,'fixed':{k:cells[0][k] for k in schema.FIXED_FIELDS},'exclusions':[], 'expected_cell_count':len(cells)}
            for axis,fields in schema.AXIS_FIELDS.items():
                entries=[]
                for cell in cells:
                    entry={k:cell[k] for k in fields}
                    if entry not in entries:entries.append(entry)
                block[axis]=[{'dimension_id':e['arm_id'] if axis=='arms' else '' if len(entries)==1 else axis+str(i+1),**e} for i,e in enumerate(entries)]
            if math.prod(len(block[a]) for a in schema.AXIS_FIELDS)!=len(cells):raise ValueError('Use explicit compact fixture for sparse grids')
            blocks.append(block)
        source['grid_blocks']=blocks
    return result


def size_profile(estimated_cells,pages):
    """Complete synthetic design, long labels and all required schema fields.

    At least the prepared cell allowance, 8 arms, 6 years, 3 depths, 2 crops,
    3 pools, with multiple sources. It is a capacity scenario, not a census.
    bytes/3 is conservative relative to the previous bytes/4 proxy, but is
    not an exact Terra token count. Add a separate reasoning allowance.
    """
    from .fixtures import inventory,blank,blind_inventory
    inv=inventory({'paper_id':'CAPACITY_SCENARIO'})
    base=inv['treatment_arms'][0]
    inv['treatment_arms']=[]
    for i in range(8):
        arm=copy.deepcopy(base);arm.update(arm_id=f'a{i+1}',arm_label_reported=f'Conservation treatment {i+1}: retained crop residues with factorial fertilizer management',
            independent_n_quote='Four independently randomized field plots per treatment within each replicated block, as stated in Methods.',
            factor_levels='Tillage intensity x residue retention x fertilizer management; preserve reported factorial levels.')
        inv['treatment_arms'].append(arm)
    inv['comparisons']=[]
    for i in range(1,8):
        comp=blank(schema.INV['properties']['comparisons']['items'])
        comp.update(comparison_id=f'contrast{i}',experiment_id='mock_exp',treatment_arm_id=f'a{i+1}',control_arm_id='a1',contrast_type='tillage_only')
        inv['comparisons'].append(comp)
    inv['metric_registry']=[]
    for i,label in enumerate(('coarse sand-associated organic carbon','fine silt-associated organic carbon','clay-associated organic carbon')):
        metric=blank(schema.METRIC);metric.update(metric_id=f'm{i}',outcome_domain='SOC',outcome_metric='soc_concentration',carbon_pool_label=label)
        metric['metadata']['carbon_pool']='particle_size_fraction';inv['metric_registry'].append(metric)
    source=compact_inventory(inventory({'paper_id':'CAPACITY_SCENARIO'}))['source_registry'][0]
    block=source['grid_blocks'][0]
    block['fixed'].update(outcome_domain='SOC',outcome_metric='soc_concentration',measurement_basis='Dry soil mass, particle-size fraction concentration; separate from bulk soil stock',unit_reported='g C/kg')
    block['arms']=[{'dimension_id':a['arm_id'],'arm_id':a['arm_id'],'row_context':a['arm_label_reported'],'source_row_index':i+1,'source_column_index':1} for i,a in enumerate(inv['treatment_arms'])]
    block['periods']=[{**block['periods'][0],'dimension_id':f'y{i}','measurement_year':str(2010+i),'season_label':'Main crop growing season following harvest'} for i in range(6)]
    block['depths']=[{'dimension_id':f'd{i}','soil_depth_top_cm':i*10,'soil_depth_bottom_cm':(i+1)*10} for i in range(3)]
    block['crops']=[{**block['crops'][0],'dimension_id':name,'crop_name':name} for name in ('maize','wheat')]
    block['pools']=[{'dimension_id':f'p{i}','metric_id':m['metric_id'],'carbon_pool':'particle_size_fraction','carbon_pool_label':m['carbon_pool_label'],
                     'column_context':m['carbon_pool_label']+' (g C per kg dry soil)'} for i,m in enumerate(inv['metric_registry'])]
    # Realistic source count allowance: at least one table/figure/text block
    # per page, not a cell-for-cell serialization of the dense grid.
    n_sources=max(3,pages)
    product=math.prod(len(block[a]) for a in schema.AXIS_FIELDS)
    inv['source_registry']=[]
    for i in range(n_sources):
        s=copy.deepcopy(source);b=s['grid_blocks'][0]
        # Retain all high-cardinality dimensions in the stress scenario.
        # Every dimension is meaningful, all cells are expanded and validated.
        b['block_id']=f'source{i+1}';b['expected_cell_count']=product
        b['exclusions']=[{a:[] for a in schema.AXIS_FIELDS}|{'arms':['a8'],'periods':['y5'],'reason':'The eighth treatment was not sampled in the final season.'}]
        excluded=product//8//6;b['expected_cell_count']-=excluded
        if i:
            b['periods']=b['periods'][:2]
            for axis in ('depths','crops','pools'):b[axis]=b[axis][:1]
            b['exclusions']=[];b['expected_cell_count']=16
        s.update(source_id=f'source{i+1}',physical_page=min(i+1,pages),table_figure_id=f'Table {i+1}: carbon pools by experimental treatment and year',
                 page_regions=[{'physical_page':min(i+1,pages),'bbox_normalized':[.08,.14,.92,.85],'source_complete':True}],
                 expected_cell_count=b['expected_cell_count'],reason='Reported factorial outcomes; missing final-season treatment explicitly excluded.')
        inv['source_registry'].append(s)
    schema.validate(inv,schema.COMPACT_INV)
    expanded=expand_inventory(inv)
    encoded=json.dumps(inv,ensure_ascii=False,separators=(',',':')).encode('utf8')
    tokens=math.ceil(len(encoded)/3);required=tokens+REASONING_ALLOWANCE
    blind=blind_inventory(expanded);schema.validate(blind,schema.BLIND)
    blind_bytes=len(json.dumps(blind,ensure_ascii=False,separators=(',',':')).encode('utf8'))
    blind_tokens=math.ceil(blind_bytes/3)+REASONING_ALLOWANCE
    return {'inventory':inv,'serialized_bytes':len(encoded),'serialized_tokens_proxy':tokens,'reasoning_allowance_tokens':REASONING_ALLOWANCE,
            'required_output_tokens_proxy':required,'output_ceiling':OUTPUT_CEILING,'margin_tokens':OUTPUT_CEILING-required,
            'blind_serialized_bytes':blind_bytes,'blind_required_output_tokens_proxy':blind_tokens,'blind_margin_tokens':OUTPUT_CEILING-blind_tokens,
            'output_saturation_risk':max(required,blind_tokens)>=OUTPUT_CEILING,'expanded_cells':sum(s['expected_cell_count'] for s in expanded['source_registry']),
            'prepared_estimated_cells':estimated_cells,'source_count':n_sources,'token_proxy':'ceil(UTF-8 bytes / 3), plus 4096 reasoning tokens'}
