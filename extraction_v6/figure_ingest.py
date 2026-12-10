"""Hash-verified ingestion of three archived figure schemas; no digitization."""
import copy,re
from pathlib import Path
from collections import Counter
from itertools import permutations
from .util import read,sha256,digest
from .checks import number
from .outcomes import canonical_outcome
from .canonical import parse_depth,normalize_row
from .ocr_interpreter import resolve_arm,screening_inventory
from .replay_ingest import default_row
from .rescope_article import norm,label_states,label_key

WEATHER=re.compile(r'\brainfall\b|\bprecipitation\b|air temperature|meteorolog|weather|solar radiation|relative humidity|wind speed',re.I)
MODEL=re.compile(r'\bfitted\b|\bmodelled\b|\bmodeled\b|\bsimulated\b|\bregression curve\b|\bmodel prediction\b',re.I)

def panel_residual(label):
    value=norm(label)
    value=re.sub(r'^\s*\([a-z]\)\s*[:;,.-]?\s*|\s*\([a-z]\)\s*$','',value)
    value=re.sub(r'\b(?:no[- ]?till(?:age)?|zero[- ]?till(?:age)?|conventional tillage|reduced tillage|minimum tillage|nt|zt|ct|rt|mt)\b','',value)
    return re.sub(r'\s+',' ',value).strip(' ()[]:;,.-')

def scalar_text(value):
    if isinstance(value,str):return value
    if isinstance(value,list) and len(value)==1 and isinstance(value[0],str):return value[0]
    return ''

def figure_key(value):
    key = norm(value).replace(' ', '')
    for prefix in ('figure', 'fig.', 'fig', 'f'):
        if key.startswith(prefix) and key[len(prefix):].isdigit():
            return key[len(prefix):]
    return key


def figure_arm_index(inv, key):
    """Keep all collisions. Local printed labels only apply to their own figure."""
    figures = [a for a in inv.get('assets', []) if a.get('kind') == 'figure'
               and key and figure_key(a.get('table_figure_id')) == figure_key(key)]
    experiments = {eid for a in figures for eid in a.get('experiment_ids', [])}
    arms = {arm['arm_id']: arm for arm in inv.get('treatment_arms', [])
            if not experiments or arm['experiment_id'] in experiments}
    index = {}
    for arm_id, arm in arms.items():
        for label in (arm.get('arm_label_reported'), *arm.get('label_aliases', [])):
            if label:
                index.setdefault(norm(label), set()).add(arm_id)
    groups = {}
    for asset in figures:
        for group in asset.get('reported_arm_groups', []):
            arm = arms.get(group.get('arm_id'))
            if not arm or not group.get('reported_label'):
                continue
            if asset.get('experiment_ids') and arm['experiment_id'] not in asset['experiment_ids']:
                continue
            if group.get('arm_estimand_type') != arm.get('arm_estimand_type'):
                continue
            groups.setdefault(label_key(group['reported_label']), set()).add(arm['arm_id'])
    return arms, index, groups, experiments


def point_arm(inv, lookup, label, panel_label, point, outcome):
    """Match whole identifiers. Never select the first arm sharing a prefix."""
    arms, index, groups, experiments = lookup
    category = scalar_text(point.get('category'))
    treatment = scalar_text(point.get('treatment_label')) or scalar_text(point.get('treatment'))
    direct = index.get(norm(treatment), set()) if treatment else set()
    category_ids = index.get(norm(category), set()) if category else set()
    legend_ids = index.get(norm(label), set())
    # A factorial code may span the legend, panel and horizontal axis.
    pieces = list(dict.fromkeys(norm(s) for s in (label, panel_label, category, treatment) if s))
    required = {norm(s) for s in (label, category, treatment) if s and norm(s) in index}
    if treatment and not direct:
        required.add(norm(treatment))
    for size in range(min(3, len(pieces)), 1, -1):
        hits = set()
        for parts in permutations(pieces, size):
            matched = set()
            for sep in ('-', ' ', ', '):
                matched.update(index.get(sep.join(parts), ()))
            if groups:
                matched.update(groups.get(label_key(' '.join(parts)), ()))
            if matched and any(index.get(item) != matched for item in required.difference(parts)):
                return None, 'ambiguous'
            hits.update(matched)
        if hits:
            if len(hits) != 1 or (direct and direct != hits):
                return None, 'ambiguous'
            return arms[next(iter(hits))], 'combined_labels'

    context = ' '.join(str(point.get(k) or '') for k in ('crop_system','crop','site')) + ' ' + panel_label
    scoped = {'treatment_arms': list(arms.values())} if experiments else inv
    arm = resolve_arm(label, scoped, context)
    if arm is None:
        arm = resolve_arm(panel_label + ' ' + label, scoped)
    if treatment and not direct and norm(treatment) != norm(label):
        # An archived free-form description can accompany a separately printed
        # legend code. Require that exact code in both the figure and registry.
        if (point.get('treatment_label') or not arm or len(legend_ids) != 1
                or groups.get(label_key(label)) != legend_ids or ' ' not in norm(treatment)):
            return None, 'unresolved_treatment'
        description = label_states(treatment)
        printed = label_states(label)
        if any(v and printed[k] and v != printed[k] for k, v in description.items()):
            return None, 'ambiguous'
    if len(legend_ids) > 1 and not arm:
        return None, 'ambiguous'
    if direct and category_ids and direct.isdisjoint(category_ids):
        return None, 'ambiguous'
    # Repeated labels may be disambiguated by a site or cropping-system panel.
    if arm and any(ids and arm['arm_id'] not in ids for ids in (direct, category_ids)):
        return None, 'ambiguous'
    if arm:
        return arm, 'legend'
    if len(direct) == 1:
        return arms[next(iter(direct))], 'point_treatment'
    # A category can be the treatment when the series names the outcome or year.
    if len(category_ids) == 1 and norm(label) in (norm(outcome), norm(point.get('year'))):
        return arms[next(iter(category_ids))], 'axis_category'
    return None, 'unresolved'

def iter_points(data):
    prefix='/data' if isinstance(data.get('data'),dict) else '';body=data.get('data',data)
    for pi,panel in enumerate(body.get('panels',[])):
        for si,series in enumerate(panel.get('series',[])):
            for qi,point in enumerate(series.get('points',[])):
                yield panel,series,point,f'{prefix}/panels/{pi}/series/{si}/points/{qi}'

def ingest(paper,bundle,inventory,tier='explicit_mean'):
    inv=copy.deepcopy(inventory) if inventory else screening_inventory(paper,bundle);rows=[];logs=[]
    if tier=='none':return inv,rows,{'status':'disabled','figures':[],'counts':{}}
    indexed=paper['identity']['figures'];counts=Counter()
    for entry in indexed:
        for f in entry['figures']:
            path=Path(f['source_result_path']);actual=sha256(path)
            if actual!=f['sha256']:raise ValueError('Figure result SHA256 mismatch: '+str(path))
            data=read(path);log={'path':str(path),'sha256':actual,'verified_against_index':True,'source_branch':entry['source_branch'],
                                 'category':entry.get('category'),'figure_key':f['figure_key'],'points':[]};logs.append(log)
            lookup = figure_arm_index(inv, f['figure_key'])
            sibling_states={}
            for p,_,_,_ in iter_points(data):
                label=scalar_text(p.get('panel_label',''));state=label_states(label)['tillage']
                if state:sibling_states.setdefault(panel_residual(label),set()).add(state)
            for panel,series,point,locator in iter_points(data):
                label=scalar_text(series.get('label',series.get('legend_label_as_printed','')))
                outcome=scalar_text(panel.get('outcome',panel.get('outcome_variable_as_printed','')))
                unit=scalar_text(point.get('unit') or panel.get('unit',panel.get('y_unit_as_printed')) or series.get('unit'))
                if ';' in outcome and scalar_text(series.get('unit')):
                    components = [norm(s) for s in outcome.split(';') if norm(s)]
                    matching = [s for s in components if (' ' + s + ' ') in (' ' + norm(label) + ' ')]
                    if scalar_text(series.get('outcome')):
                        outcome = scalar_text(series['outcome'])
                    elif len(matching) == 1:
                        outcome = label
                    else:
                        outcome = '' if not WEATHER.search(outcome) else outcome
                    unit = scalar_text(point.get('unit') or series.get('unit'))
                statistic=norm(point.get('statistic',series.get('statistic','')))
                value=point.get('value',point.get('y_value'))
                error=point.get('error_type',series.get('error_type'))
                semantic=' '.join(str(x or '') for x in (outcome,label,series.get('treatment_note'),point.get('value_method'),point.get('y_value_method')))
                status='admitted'
                if WEATHER.search(outcome) and not re.search('use efficiency|productivity',outcome,re.I):status='WEATHER_CONTEXT_ONLY'
                elif MODEL.search(semantic):status='FITTED_OR_MODELLED_CURVE'
                elif statistic!='mean':status='legacy_central' if not statistic else 'mean_unconfirmed'
                if status in ('legacy_central','mean_unconfirmed') and tier=='legacy_central':status='admitted_opt_in_unconfirmed'
                if status.startswith('admitted') and (not label or not unit or not outcome or error is None):status='incomplete_binding'
                unreadable=not number(value)
                if status.startswith('admitted') and unreadable:status='unreadable'
                point_log={'locator':locator,'status':status,'series_label':label,'outcome':outcome,'statistic':statistic};log['points'].append(point_log);counts[status]+=1
                if status not in ('admitted','admitted_opt_in_unconfirmed','unreadable','incomplete_binding'):continue
                panel_label=scalar_text(panel.get('panel_label',''))
                arm, method = point_arm(inv, lookup, label, panel_label, point, outcome)
                point_log['arm_binding'] = method
                if arm:
                    point_log['arm_id'] = arm['arm_id']
                if status == 'incomplete_binding':
                    continue
                if arm is None and method == 'unresolved' and inv.get('design_unverified') and not lookup[3]:
                    state=label_states(label)['tillage']
                    if state:
                        arm={'arm_id':'figure_arm:'+digest(label)[:18],'experiment_id':inv['experiments'][0]['experiment_id'],
                             'arm_label_reported':label,'metadata':{'tillage_category':state,'residue_management':'unclear','rotation_temporal':'unclear'},
                             'arm_estimand_type':'factorial_cell','reference_plot':False,'independent_n':None,'n_unit':'unclear','design_unverified':True}
                        if not any(a['arm_id']==arm['arm_id'] for a in inv['treatment_arms']):inv['treatment_arms'].append(arm)
                if arm is None:
                    point_log['status']='unresolved_arm';counts[status]-=1;counts['unresolved_arm']+=1;continue
                mapped=canonical_outcome(outcome,point.get('measurement_basis',''))
                rid=paper['paper_id']+':figure:'+digest([actual,locator])[:24]
                row=default_row({'arm_observation_id':rid,'cell_id':rid,'arm_id':arm['arm_id'],'experiment_id':arm['experiment_id'],
                    **mapped,'mean_value':value if number(value) else None,'unit_reported':str(unit),
                    'uncertainty_type':error if error in ('SD','SE','SEM') else 'not_reported' if error in ('not_reported','none_shown','none') else 'unclear',
                    'uncertainty_value':point.get('error_value') if number(point.get('error_value')) and error in ('SD','SE','SEM') else None},paper['paper_id'])
                depth=parse_depth(point.get('depth',''));row.update(depth)
                tp=point.get('timepoint') or point.get('date') or ''
                year=str(point.get('year') or '')
                if not year:
                    years=set(re.findall(r'\b(?:19|20)\d{2}\b',str(tp)))
                    if len(years)==1:year=next(iter(years))
                exp=next(e for e in inv['experiments'] if e['experiment_id']==arm['experiment_id'])
                crop=point.get('crop') or ''
                if not crop and len(exp.get('crop_sequence',[]))==1:crop=exp['crop_sequence'][0]
                flags=['R12']
                if status=='admitted_opt_in_unconfirmed':flags+=['R17'];row['target_outcome_eligible']=False;row['scope_exclusion_rule']='UNCONFIRMED_MEAN_OPT_IN_REVIEW'
                if unreadable:flags+=['H02'];row['target_outcome_eligible']=False;row['scope_exclusion_rule']='UNREADABLE_FIGURE_POINT'
                row.update(input_mode='figure_'+tier,extraction_method='archived_digitized_figure',source_pdf_sha256=paper['pdf_sha256'],
                    source_artifact=str(path),source_artifact_sha256=actual,source_point_locator=locator,source_point_raw=copy.deepcopy(point),
                    source_series_raw={k:v for k,v in series.items() if k!='points'},source_panel_raw={k:v for k,v in panel.items() if k!='series'},
                    value_raw=value,visual_locator=str(path)+'#'+locator,cell_binding_checked=True,core_evidence_located=True,source_evidence_located=True,
                    data_location_type='figure',table_figure_id=data.get('figure_key',f['figure_key']),source_id=f['figure_key'],source_panel_id=panel_label,
                    source_panel_pairing_key=panel_label,figure_statistic=statistic,figure_tier=tier,flag_codes=flags,
                    measurement_year=year,timepoint_within_year=str(tp),timepoint_scope='date' if tp else 'seasonal_aggregate',
                    crop_name=crop,season_label=str(point.get('season') or ''),site_id=str(point.get('site') or ''),
                    mean_status='read' if number(value) else 'unreadable',n_as_stated=point.get('n_as_stated'),
                    provenance=[{'source_id':f['figure_key'],'source_pdf_sha256':paper['pdf_sha256'],'source_artifact':str(path),'artifact_sha256':actual,
                                 'json_pointer':locator,'quote':'','location':locator,'quote_match':False}],
                    design_unverified=bool(inv.get('design_unverified')))
                residual=panel_residual(panel_label)
                tillage_panel=bool(label_states(panel_label)['tillage'] and not label_states(label)['tillage'])
                if tillage_panel and len(sibling_states.get(residual,set()))>=2:row['single_tillage_sibling_panel']=True
                # Preserve additional explicitly reported strata; no cross-factor joins.
                row['stratum_dimensions']={k:point[k] for k in ('crop_system','n_rate','irrigation','amendment','residue','aggregate_size_mm') if point.get(k) is not None}
                if 'crop_system' in row['stratum_dimensions']:row['stratum_dimensions']['cropping_system']=row['stratum_dimensions'].pop('crop_system')
                if tillage_panel and residual:row['stratum_dimensions']['figure_panel_residual']=residual
                if panel_label and not row.get('single_tillage_sibling_panel'):row['stratum_dimensions']['figure_panel']=panel_label
                normalize_row(row,arm);rows.append(row)
    return inv,rows,{'status':'available' if indexed else 'not_indexed','figures':logs,'counts':dict(counts),'emitted_rows':len(rows)}
