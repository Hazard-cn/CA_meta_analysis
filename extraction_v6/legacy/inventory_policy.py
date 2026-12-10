from .flag_rules import exception_flag
"""Structural inventory failures and scoped semantic warnings are separate."""
import copy,json

class FatalInventoryStructure(ValueError):pass

def warning(inv,code,message,entity_type='inventory',entity_id='',level='audit',field='',details=None):
    item=dict(code=code,message=message,entity_type=entity_type,entity_id=entity_id,downstream_level=level,field=field,details=details or {})
    notes=inv.setdefault('inventory_warnings',[])
    if item not in notes:notes.append(item)
    return item

def issue(inv,strict,code,message,entity_type='inventory',entity_id='',level='audit',**kw):
    if strict:raise ValueError(message)
    return warning(inv,code,message,entity_type,entity_id,level,**kw)

def semantic_check(inv,fn,*args):
    """Unexpected semantic exceptions are audited, not allowed to discard a paper.

    Structural checks run before and after this layer. Data/shape errors are not
    swallowed here; individual preparers isolate their own malformed assets.
    """
    try:return fn(inv,*args)
    except FatalInventoryStructure:raise  # except-class: reraise
    except ValueError as exc:warning(inv,'semantic_validator_warning',str(exc),details={'validator':fn.__name__})  # except-class: technical

def structural_check(inv,bundle):
    groups={'experiments':'experiment_id','treatment_arms':'arm_id','metric_registry':'metric_id','comparisons':'comparison_id','site_registry':'site_id','stratum_registry':'stratum_id','assets':'region_id'}
    indices={}
    for group,key in groups.items():
        if not isinstance(inv.get(group),list):raise FatalInventoryStructure('Required inventory list missing: '+group)
        vals=[r.get(key) for r in inv[group]]
        if any(not isinstance(v,str) or not v.strip() for v in vals) or len(vals)!=len(set(vals)):
            raise FatalInventoryStructure('Empty or duplicate primary key: '+group+'.'+key)
        indices[group]={r[key]:r for r in inv[group]}
    def fk(value,target,where,optional=False):
        if optional and not value:return
        if value not in indices[target]:raise FatalInventoryStructure('Missing foreign key '+where+': '+str(value))
    for a in inv['treatment_arms']:fk(a['experiment_id'],'experiments','arm.experiment_id')
    for c in inv['comparisons']:
        fk(c['experiment_id'],'experiments','comparison.experiment_id')
        for k in ('treatment_arm_id','control_arm_id'):fk(c[k],'treatment_arms','comparison.'+k)
    for s in inv['site_registry']:
        for aid in s['arm_ids']:fk(aid,'treatment_arms','site.arm_ids')
    regions={a['region_id'] for a in bundle.get('assets',[])}
    for a in inv['assets']:
        if a['region_id'] not in regions:raise FatalInventoryStructure('Unknown source region: '+a['region_id'])
        for eid in a['experiment_ids']:fk(eid,'experiments','asset.experiment_ids')
        for g in a.get('reported_arm_groups',[]):fk(g['arm_id'],'treatment_arms','asset.group.arm_id')
    for r in inv.get('measurement_basis_rules',[]):
        fk(r['experiment_id'],'experiments','basis.experiment_id',True)
        fk(r['site_id'],'site_registry','basis.site_id',True)
        for mid in r['metric_ids']:fk(mid,'metric_registry','basis.metric_ids')
    missing=regions-set(indices['assets'])
    if missing:warning(inv,'source_regions_without_route','Some original regions have no inventory route',details={'region_ids':sorted(missing)})
    targets=bool(inv['metric_registry'])
    sources=bool(bundle.get('sources'))
    eligible=any(a['action'] in ('extract_table','read_figure') for a in inv['assets'])
    if targets and not (sources or eligible):raise FatalInventoryStructure('Target outcomes present without a legal extractable source')

def applicable_warnings(row,inv):
    ids={'arm':row.get('arm_id'),'experiment':row.get('experiment_id'),'metric':row.get('metric_id'),'site':row.get('site_id'),'stratum':row.get('stratum_id'),'asset':row.get('source_region_id')}
    result=[]
    for w in inv.get('inventory_warnings',[]):
        kind=w['entity_type'];ident=w['entity_id']
        if kind in ids and ident and ids[kind]==ident:result.append(copy.deepcopy(w))
    return result

def attach_warnings(row,inv):
    row['inventory_warnings']=applicable_warnings(row,inv)
    # Legacy validator diagnostics are retained as notes, never tier inputs.
    row.pop('inventory_mean_blockers',None)
    row.pop('inventory_weighted_blockers',None)
    return row

def safe_normalize(row,inv):
    """Keep one invalid observation for audit without destroying clean siblings."""
    from .semantics import normalize_row,validate_locations
    original=copy.deepcopy(row)
    try:row=normalize_row(row,inv);validate_locations([row],inv)
    except ValueError as exc:  # except-class: row_flag
        row=original;row.setdefault('local_validation_errors',[]).append(str(exc))
        exception_flag(row,'H12',exc)
        row.setdefault('quality_flags',[]).append('ambiguous_local_observation_validation')
    return attach_warnings(row,inv)
