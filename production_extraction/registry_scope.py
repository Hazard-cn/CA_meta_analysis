"""Depth coverage and averaging-factor semantics from declared source evidence."""
import copy,re,unicodedata
from table_context import prepare_table,current_study_row_indices
from inventory_policy import issue

SCOPE_PROMPT='''METRIC DEPTH CONTRACT: metric_registry identity is outcome_domain + outcome_metric/denominator + measurement_basis (ESM versus fixed depth, etc.) + reported unit. Depth is an OBSERVATION coordinate, not normally part of metric_id, outcome_metric or measurement_basis. Prefer depth_scope=depth_independent and depth_intervals_cm=[] so one quantity/basis/unit covers every local layer. If the source truly requires separate depth registrations, use depth_scope=explicit_depths, list each applicable top_cm/bottom_cm interval, and cover EVERY target result-table depth x basis combination. Never borrow a 0-30 cm registry entry for a 0-20 cm row. Actual row/point depth remains mandatory and never inherits a total profile depth.
MARGINAL ESTIMAND CONTRACT: fixed_factor_dimensions names the factor(s) whose levels DEFINE this arm. marginal_over_factors names ONLY OTHER factors averaged out, never the arm's own defining dimension. A tillage marginal holds tillage fixed and may average over fertilizer; a management-system marginal holds management_system fixed and may average over tillage/fertilizer. Never list management_system as averaged when the arm is one named system. Use stable semantic factor names, not treatment codes. Single-level treatment groups with no other averaged factor are factorial_cell, marginal_over_factors=[], single_level_no_averaging=true; do not pretend they are marginal means. Natural references are natural_reference with no averaged factors. If a true marginal's averaging scope is unknown, state the limitation rather than inventing a factor. estimand_description and arm provenance must explain the actual source-supported scope.'''

def clean(text):
    return re.sub(r'\s+',' ',unicodedata.normalize('NFKC',str(text or '')).translate(str.maketrans({'–':'-','—':'-','−':'-'}))).strip()

def factor(value):
    s=re.sub(r'[^a-z0-9]+','_',clean(value).casefold()).strip('_')
    aliases={'tillage_system':'tillage','tillage_treatment':'tillage','tillage_method':'tillage','tillage_practice':'tillage',
      'fertilizer':'fertilization','fertiliser':'fertilization','fertilizer_level':'fertilization','fertilization_level':'fertilization','fertiliser_level':'fertilization',
      'cropping_system':'management_system','crop_system':'management_system','land_use_system':'management_system',
      'irrigation_method':'irrigation','irrigation_regime':'irrigation','residue_management':'residue','crop_residue':'residue'}
    return aliases.get(s,s)

def validate_marginal_semantics(inv,strict=True):
    normalized={}
    for arm in inv.get('treatment_arms',[]):
        own={factor(x) for x in arm.get('fixed_factor_dimensions',[]) if factor(x)}
        over={factor(x) for x in arm.get('marginal_over_factors',[]) if factor(x)}
        if own&over:issue(inv,strict,'marginal_averages_defining_factor','Marginal averages its own defining factor: '+arm['arm_id']+' '+','.join(sorted(own&over)),'arm',arm['arm_id'],'mean')
        kind=arm.get('arm_estimand_type')
        if kind in ('natural_reference','factorial_cell') and over:issue(inv,strict,'nonmarginal_averaging_scope','Non-marginal arm cannot average factors: '+arm['arm_id'],'arm',arm['arm_id'],'mean')
        if kind=='marginal_mean' and not over:
            if arm.get('single_level_no_averaging') is True and arm.get('provenance'):
                arm['arm_estimand_type_model_reported']=kind
                arm['arm_estimand_type']='factorial_cell'
                arm['estimand_normalization_rule']='source_declared_single_level_without_averaging'
            else:issue(inv,strict,'marginal_averaging_scope_missing','Marginal averaging scope missing: '+arm['arm_id'],'arm',arm['arm_id'],'mean')
        if arm.get('single_level_no_averaging') is True and over:issue(inv,strict,'single_level_averaging_scope','Single-level non-averaged arm has averaging factors: '+arm['arm_id'],'arm',arm['arm_id'],'mean')
        arm.setdefault('marginal_over_factors_model_reported',copy.deepcopy(arm.get('marginal_over_factors',[])))
        arm['marginal_over_factors']=sorted(over)
        normalized[arm['arm_id']]=arm
    for asset in inv.get('assets',[]):
        for group in asset.get('reported_arm_groups',[]):
            arm=normalized.get(group.get('arm_id'))
            if not arm:continue
            old={factor(x) for x in group.get('marginal_over_factors',[])}
            if old!=set(arm['marginal_over_factors']):continue
            group.setdefault('marginal_over_factors_model_reported',copy.deepcopy(group.get('marginal_over_factors',[])))
            group['marginal_over_factors']=arm['marginal_over_factors'][:]
            if arm.get('estimand_normalization_rule') and group.get('arm_estimand_type')=='marginal_mean':
                group['arm_estimand_type_model_reported']='marginal_mean';group['arm_estimand_type']=arm['arm_estimand_type']

DEPTH=re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*(cm|mm|m)\b',re.I)
def depths(text):
    result=set()
    for m in DEPTH.finditer(clean(text)):
        scale={'cm':1,'mm':.1,'m':100}[m[3].lower()]
        pair=(round(float(m[1])*scale,8),round(float(m[2])*scale,8))
        if pair[1]>pair[0]:result.add(pair)
    return result

def basis(text):
    s=clean(text)
    s=re.sub(r'\b(?:not\s+(?:an?\s+)?|non[- ]|without\s+)(?:ESM|equivalent\s+soil\s+mass)\b','',s,flags=re.I)
    mass=bool(re.search(r'\bESM\b|equivalent[ _-]+soil[ _-]+mass|\bEq\.?\s*Mass\b',s,re.I))
    fixed=bool(re.search(r'fixed[ _-]+depth|equivalent[ _-]+soil[ _-]+depth|\bEq\.?\s*Depth\b|\bESD\b',s,re.I))
    return 'equivalent_soil_mass' if mass and not fixed else 'fixed_depth' if fixed and not mass else None

def validate_metric_depth_coverage(inv,bundle,strict=True):
    """Validate only source-explicit stock depth/basis combinations, never guess.

    Quantity/basis/unit identity stays independent of row coordinates. Legacy
    depth-bound declarations are checked as explicit coverage, not broadened.
    """
    from semantics import normalize_unit
    metrics=[]
    for metric in inv.get('metric_registry',[]):
        scope=metric.get('depth_scope')
        declared={(x['top_cm'],x['bottom_cm']) for x in metric.get('depth_intervals_cm',[]) if x.get('top_cm') is not None and x.get('bottom_cm') is not None}
        named=depths(metric.get('outcome_metric','')+' '+metric.get('measurement_basis',''))
        if scope=='depth_independent' and (declared or named):issue(inv,strict,'method_depth_context_requires_local_coordinates','Depth-independent metric contains fixed depth; keep coordinates in observations: '+metric['metric_id'],'metric',metric['metric_id'],details={'mentioned_intervals_cm':sorted(named),'declared':sorted(declared),'observation_coordinates_authoritative':True})
        if scope=='explicit_depths' and not declared:issue(inv,strict,'explicit_registry_depth_coverage_missing','Explicit depth metric lacks depth coverage: '+metric['metric_id'],'metric',metric['metric_id'])
        if any(t<0 or b<=t for t,b in declared):issue(inv,strict,'invalid_registry_depth_interval','Invalid metric depth interval: '+metric['metric_id'],'metric',metric['metric_id'])
        if metric.get('outcome_domain')!='SOC' or normalize_unit(metric.get('unit_reported')) not in ('Mg/ha','kg/ha','kg/m2'):continue
        metrics.append((metric,basis(metric.get('measurement_basis','')),declared or named,scope=='depth_independent' or (not declared and not named)))
    originals={a['region_id']:a for a in bundle.get('assets',[])}
    for asset in inv.get('assets',[]):
        if asset.get('action')!='extract_table' or 'SOC' not in asset.get('target_outcomes',[]) or asset.get('region_id') not in originals:continue
        if not metrics:continue
        table=prepare_table(bundle,originals[asset['region_id']],asset)
        own=current_study_row_indices(table);coverage=[]
        for row in table['rows']:
            if row['role']!='data' or (own is not None and row['row_index'] not in own):continue
            local=' '.join(row['cells']+row.get('group_titles',[]))
            intervals=depths(local) or depths(table.get('caption',''))
            typ=basis(local) or basis(table.get('caption',''))
            # Column-header basis/depth combinations are independent contexts.
            contexts=[(intervals,typ)]
            for header in table.get('column_header_paths',[]):
                hd=depths(header);hb=basis(header)
                if hd or hb:contexts.append((hd or intervals,hb or typ))
            for ds,bt in contexts:
                if not ds or not bt:continue
                candidates=[m for m in metrics if m[1]==bt]
                for pair in sorted(ds):
                    if not any(independent or pair in covered for m,b,covered,independent in candidates):
                        issue(inv,strict,'metric_depth_coverage_incomplete','Metric registry missing source depth x basis: '+asset['region_id']+' '+str(pair)+' '+bt+'; use a depth-independent quantity or complete explicit depths','asset',asset['region_id'])
                        continue
                    coverage.append({'top_cm':pair[0],'bottom_cm':pair[1],'basis':bt})
        if coverage:asset['metric_depth_coverage_verified']=list({(x['top_cm'],x['bottom_cm'],x['basis']):x for x in coverage}.values())
