from flag_rules import exception_flag
"""Whole-body and whole-table direct extraction; split only after real failure."""
import copy,json,re,time,collections
from concurrent.futures import ThreadPoolExecutor,as_completed
from bs4 import BeautifulSoup
import jsonschema
from common import *
from contracts import INVENTORY,OBSERVATIONS,obj,arr,enum,S,SS,PROV,OUTCOMES,BASE as PROMPT,INVENTORY_PROMPT,TEXT_PROMPT
from semantics import validate_locations,normalize_row,normalize_unit,compact,arm_aliases,location_has_armcode
from provenance import bind_provenance,quote_match
from gate import numeric_located
from contracts import N,I
from table_context import prepare_table,render_packet,split_indices
from evidence_rules import error_definitions,sampling_year_candidates,completeness_warnings
from inventory_rules import repair_figure_routes,validate_result_groups,ensure_marginal_comparisons,bind_figure_region_coverage,descriptive_strata,preserve_current_study_table_rows
from json_instance import decode_instance
from inventory_rules import enforce_target_registry,enforce_independent_replication,outside_target_reason
from inventory_integrity import metric_coverage,management_table_join,complete_single_site_membership
from registry_scope import SCOPE_PROMPT,validate_marginal_semantics,validate_metric_depth_coverage
from inventory_policy import structural_check,semantic_check,warning,issue,attach_warnings,safe_normalize,FatalInventoryStructure
from schema_sanitize import sanitize
from region_text import repair_table_regions

SITE=obj({'site_id':S,'site_name':S,'arm_ids':SS,'provenance':PROV})
STRATUM=obj({'stratum_id':S,'stratum_label':S,'provenance':PROV})
METRIC=obj({'metric_id':S,'outcome_domain':OUTCOMES,'outcome_metric':S,'measurement_basis':S,'unit_reported':S,'material_scope':enum('whole_soil','aggregate_or_fraction','both_whole_and_fractions','other'),'component_labels_reported':SS,'depth_scope':enum('depth_independent','explicit_depths'),'depth_intervals_cm':arr(obj({'top_cm':N,'bottom_cm':N})),'provenance':PROV})
INV=copy.deepcopy(INVENTORY);INV['properties'].update(site_registry=arr(SITE),stratum_registry=arr(STRATUM),metric_registry=arr(METRIC));INV['required']=list(INV['properties'])
BASIS=obj({'basis_rule_id':S,'experiment_id':S,'site_id':S,'metric_ids':SS,'outcome_domain':OUTCOMES,'basis_type':enum('equivalent_soil_mass','fixed_depth','grain_moisture_adjusted','economic_price_equivalent','relative_change_percent','other'),'description':S,'moisture_percent_reported':N,'reference_soil_mass_Mg_ha':N,'reference_depth_top_cm':N,'reference_depth_bottom_cm':N,'provenance':PROV})
INV['properties']['measurement_basis_rules']=arr(BASIS);INV['required']=list(INV['properties'])
TEXT_PROMPT+='\nEquivalent soil mass (ESM) layers require the exact individual row mass in equivalent_soil_mass_Mg_ha and row_context. Never repeat an aggregate list of all masses as every row key. Distinguish raw grain yield from economic adjusted or equivalent yield in column_context and outcome_name_reported. Keep quoted printed precision and do not round reported numbers.'
def shape(s):
    if 'enum' in s:return '<one of '+ '|'.join(str(x) for x in s['enum'])+'>'
    if s['type']=='object':return {k:shape(v) for k,v in s['properties'].items()}
    if s['type']=='array':return [shape(s['items'])]
    return '<'+('|'.join(s['type']) if isinstance(s['type'],list) else s['type'])+'>'
class InvalidOutput(ValueError):pass
class OutputTruncated(InvalidOutput):pass
class TransportFailure(RuntimeError):pass
def call(client,pid,phase,prompt,payload,schema,check=None,request_options=None):
    system=prompt+'\nOutput a JSON DATA INSTANCE, never a schema. All shown keys required. Unknown strings="", unknown numbers/booleans=null, empty arrays=[]. Angle brackets describe fields; do not echo them.\n'+packed(shape(schema))
    r=ds_call(client,pid,phase,system,payload,request_options=request_options)
    if r['status']!='complete':
        reason=r.get('audit',{}).get('finish_reason')
        if reason in ('length','max_tokens','max_output_tokens'):raise OutputTruncated('Provider output truncated: '+reason)
        raise TransportFailure('Provider request failed; do not split source for a transport failure')
    try:
        d,syntax_repair=decode_instance(r['content'],schema,sanitize_input=True)
        if syntax_repair:
            location='sanitized_fields' if syntax_repair.get('rule')=='schema_driven_representation_cleanup' else 'syntax_repairs'
            save(OUT/'papers'/pid/location/(phase+'.json'),{**syntax_repair,'raw_content_sha256':hashtext(r['content']),'original_receipt_preserved':True})
        if check:check(d)
        return d
    except (ValueError,jsonschema.ValidationError) as e:raise InvalidOutput(str(e).split('\n')[0][:600])  # except-class: reraise
def compact_sources(b):return [{k:s[k] for k in ('source_id','physical_page','kind','text')} for s in b['sources'] if s['kind'] not in ('archived_v190_table','archived_v190_table_row')]
def inv_check(d,b):
    structural_check(d,b)
    for fn in (complete_single_site_membership,enforce_target_registry,enforce_independent_replication):semantic_check(d,fn)
    validate_management_periods(d,strict=False)
    for fn in (bind_figure_region_coverage,repair_figure_routes,preserve_current_study_table_rows):semantic_check(d,fn,b)
    validate_marginal_semantics(d,strict=False)
    validate_result_groups(d,b,strict=False)
    for fn in (ensure_marginal_comparisons,descriptive_strata,normalize_independent_design):semantic_check(d,fn)
    semantic_check(d,lambda d,b:metric_coverage(d,b,strict=False),b)
    semantic_check(d,lambda d,b:validate_metric_depth_coverage(d,b,strict=False),b)
    semantic_check(d,management_table_join,b)
    structural_check(d,b)
    arms={a['arm_id']:a for a in d['treatment_arms']};exps={e['experiment_id'] for e in d['experiments']};regions=[a['region_id'] for a in d['assets']]
    if len(arms)!=len(d['treatment_arms']) or any(a['experiment_id'] not in exps for a in arms.values()):raise ValueError('Arm/experiment registry mismatch')
    if set(regions)!={a['region_id'] for a in b['assets']}:warning(d,'asset_route_coverage_incomplete','Every source region should retain a route or coverage warning')
    for c in d['comparisons']:
        if c['treatment_arm_id'] not in arms or c['control_arm_id'] not in arms:raise ValueError('Undefined comparison arm')
    aliases=arm_aliases(d)
    for s in d['site_registry']:
        if location_has_armcode(s['site_name'],d):warning(d,'site_label_contains_treatment','Treatment labels are not geographic sites','site',s['site_id'],'mean')
        if any(a not in arms for a in s['arm_ids']):raise ValueError('Unknown site arm reference')
    for s in d['stratum_registry']:
        if location_has_armcode(s['stratum_label'],d):warning(d,'stratum_label_contains_treatment','Treatment labels are not independent strata','stratum',s['stratum_id'],'mean')
    for key,idkey in (('site_registry','site_id'),('stratum_registry','stratum_id'),('metric_registry','metric_id')):
        ids=[r[idkey] for r in d[key]]
        if len(ids)!=len(set(ids)) or '' in ids:raise ValueError('Registry IDs must be unique and nonempty')
    for a in d['assets']:
        if any(e not in exps for e in a['experiment_ids']):raise ValueError('Asset experiment not registered')
    for rule in d['measurement_basis_rules']:
        if rule['experiment_id'] and rule['experiment_id'] not in exps:raise ValueError('Basis rule experiment not registered')
        if any(m not in {r['metric_id'] for r in d['metric_registry']} for m in rule['metric_ids']):raise ValueError('Basis rule metric not registered')
        if not rule['provenance']:warning(d,'basis_rule_source_missing','Basis rule missing source evidence',details={'basis_rule_id':rule['basis_rule_id'],'metric_ids':rule['metric_ids']})
    for e in d['experiments']:
        for event in e['sampling_events']:
            bind_provenance(event,b)
            def supports_year(p):
                if not p.get('quote_match'):return False
                if str(event['year']) in p['quote']:return True
                ranges=re.findall(r'\b((?:19|20)\d{2})\s*(?:to|through|[-–−])\s*((?:19|20)\d{2})\b',p['quote'],re.I)
                return any(int(lo)<=event['year']<=int(hi) for lo,hi in ranges)
            if event['year'] and not any(supports_year(p) for p in event['provenance']):
                # A wrong page number can be rebound by the generic quote locator.
                # An unsupported event year stays unknown; it cannot poison all
                # independently source-grounded table observations in the paper.
                event['unsupported_model_year']=event['year'];event['year']=None
                d['source_limitations'].append('high_priority: unsupported year in '+event['event_id'])
                warning(d,'sampling_year_not_located','Unsupported registry sampling year retained as unknown','experiment',e['experiment_id'],details={'event_id':event['event_id']})
def table_route_gaps(inv, bundle):
    routes = {a['region_id']: a for a in inv.get('assets', [])}
    for source in bundle.get('assets', []):
        if source.get('kind') != 'table':
            continue
        route = routes.get(source['region_id'])
        if not route:
            yield source, 'missing'
        elif (route.get('kind') != 'table' or route.get('physical_page') != source['physical_page']
              or route.get('action') in ('unresolved', 'read_figure')):
            yield source, 'unresolved or inconsistent table route'


def recover_table_routes(client, pid, inv, bundle):
    """Recover only omitted tables, including omissions in a cached inventory."""
    missing = [a for a, reason in table_route_gaps(inv, bundle) if reason == 'missing']
    if not missing:
        return inv
    registry = {key: inv[key] for key in ('experiments', 'treatment_arms', 'metric_registry')}
    arm_experiments = {a['arm_id']: a['experiment_id'] for a in inv['treatment_arms']}
    prompt = PROMPT + """
Only classify the supplied omitted table. Return one asset with the exact original
region_id, physical_page and kind. Use the frozen registry IDs. Route target results
to extract_table, distinguish methods, duplicates and non-target tables with evidence.
If the registry cannot represent a result, return unresolved. No observation values."""
    for source in missing:
        rid = source['region_id']
        try:
            packet = render_packet(prepare_table(bundle, source))
            payload = {'registry': registry, 'sources': compact_sources(bundle),
                       'asset': {'region_id': rid, 'physical_page': source['physical_page'],
                                 'kind': 'table', 'expanded_table': packet}}
            route = call(client, pid, 'inventory_table_route_' + hashtext(rid)[:16],
                         prompt, payload, INV['properties']['assets']['items'],
                         request_options={'max_tokens': 16384})
            if (route['region_id'] != rid or route['kind'] != 'table'
                    or route['physical_page'] != source['physical_page']
                    or route['action'] in ('read_figure', 'unresolved')):
                raise InvalidOutput('Unresolved or mismatched table route')  # raise-class: input_integrity
            if route['action'] == 'extract_table':
                registered = {m['outcome_domain'] for m in inv['metric_registry']}
                if not route['target_outcomes'] or not set(route['target_outcomes']) <= registered:
                    raise InvalidOutput('Target table requires missing outcome registry entries')  # raise-class: input_integrity
            if any(arm_experiments.get(g['arm_id']) not in route['experiment_ids']
                   for g in route['reported_arm_groups']):
                raise InvalidOutput('Invalid experiment for table group')  # raise-class: input_integrity
            # Validate in isolation so a rejected response cannot mutate existing records.
            candidate = copy.deepcopy(inv)
            candidate['assets'].append(route)
            structural_check(candidate, bundle)
            candidate['inventory_warnings'] = []
            candidate['assets'] = [route]
            validate_result_groups(candidate, bundle, strict=False)
            preserve_current_study_table_rows(candidate, bundle)
            inv['assets'].append(route)
            for note in candidate['inventory_warnings']:
                if note not in inv.setdefault('inventory_warnings', []):
                    inv['inventory_warnings'].append(note)
        except (ValueError, KeyError, IndexError, TransportFailure) as exc:  # except-class: technical
            warning(inv, 'source_regions_without_route', str(exc), 'asset', rid)
    pending = {a['region_id'] for a, _ in table_route_gaps(inv, bundle)}
    inv['inventory_warnings'] = [
        note for note in inv.get('inventory_warnings', [])
        if note['code'] not in ('source_regions_without_route', 'asset_route_coverage_incomplete')
        or note.get('entity_id') in pending]
    structural_check(inv, bundle)
    return inv


def table_route_errors(inv, bundle):
    return [{'source': a['region_id'], 'stage': 'inventory_table_route', 'error': reason}
            for a, reason in table_route_gaps(inv, bundle)]


def cached_table_gaps(folder):
    bundle = folder/'source_bundle.json'
    inventory_path = folder/'inventory.json'
    if not inventory_path.exists():
        inventory_path = folder/'inventory_raw.json'
    return (bundle.exists() and inventory_path.exists()
            and bool(table_route_errors(read(inventory_path), read(bundle))))


def inventory(client,pid,b):
    assets=[]
    for a in b['assets']:
        x={k:a.get(k) for k in ('region_id','kind','physical_page','native_region_text','validation_warnings')}
        if a['kind']=='table':
            t=prepare_table(b,a);x['expanded_table']=render_packet(t)
        assets.append(x)
    payload={'read_only_screening_hints':b['stage1_read_only_hints'],'sources':compact_sources(b),'assets':assets,'sampling_date_localization_hints':sampling_year_candidates(b['sources'])}
    cache=read(OUT/'run_policy.json').get('cache_source_run')
    if cache:
        prior=Path(cache)/'papers'/pid
        if (prior/'inventory.json').exists() and read(prior/'source_bundle.json')['pdf_sha256']==b['pdf_sha256']:
            old=read(prior/'inventory.json')
            payload['prior_identity_names_only']={k:old[k] for k in ('site_registry','stratum_registry','metric_registry')}
            payload['prior_identity_names_only']['arms']=[{k:a[k] for k in ('arm_id','experiment_id','arm_label_reported','tillage_category')} for a in old['treatment_arms']]
            payload['identity_reuse_instruction']='Prefer these existing IDs and original labels for the SAME verified entity. Reassess all science/management from source. Add missing WUE metrics; this list is not a scope filter and contains no observation values.'
    prompt=INVENTORY_PROMPT+'''\nCreate source-grounded, paper-wide registries before extracting values. site_registry is geographic location or a documented matched site pair, shared by treatment and control. Never put a treatment code into site_name or stratum_label. Keep separate site IDs for real districts. stratum_registry is for soil/rotation/real subgroup strata, not treatment labels. Empty/unknown location may use empty site_id in observations; do not invent a place. metric_registry fixes exactly one canonical outcome_metric, measurement_basis and source unit per scientifically distinct outcome/basis. Do not split the same SOC concentration into soil concentration versus surface soil wording; keep stock, concentration, change, volumetric water, gravimetric water, WFPS, laboratory conditioning and equivalent yield scientifically distinct. Include source-reported marginal-mean treatment arms separately from full factorial cells. For paired fields give explicit common site membership for both arms. Classify panels from one printed figure with the same table_figure_id and full caption. Modelled lines do not replace observed experimental points.'''
    prompt+='''\nExtract a sampling_events timeline PER experiment/site, with exact dated methods evidence; distinguish sampling/harvest dates from experiment start/end. Each asset must carry its full caption, footnotes (including SE/SEM/SD/n), and only applicable experiment_ids. A table explicitly short-term cannot be assigned to long-term experiments. Read all multilevel headers and separate marginal arms for each factor (N marginal means are not tillage means). measurement_basis_rules are scoped to experiment_id/site_id AND metric_ids: record moisture correction, economic price equivalence, ESM stocks and explicit site exceptions to ESM. ESM applies to stocks, never automatically to aggregate concentrations. Reference profile mass is not the mass of each sublayer; keep its original depth separately. Never repeat a paper-wide ESM mass as per-layer mass. Moisture-adjusted grain yield is normal grain yield; economic-equivalent requires explicit price/economic/monetary/equivalence evidence. Sampling date does not mean trial start year. Evidence is required for every scope and exception. Do not include non-comparable pasture arms in crop comparisons, though retain reported rows for audit.'''
    prompt+='\nResidue placement MUST follow the actual action verbs in the Methods, not treatment abbreviations. SR, stubble retained, or residue retained does not mean retained_surface. When Methods explicitly state incorporated, mixed into soil, buried, ploughed under, or incorporation during chiselling to a stated depth, use incorporated; when explicitly left on the soil surface without incorporation, use retained_surface; if both occur, preserve mixed. Do not infer placement from SR, CT/NT, or retention alone. Quote the actual residue-handling action and depth in the arm provenance, separately from the retention label. 处理缩写含留茬或SR时，必须按方法段实际耕作处置动词区分retained_surface与incorporated，不得凭缩写猜测。'
    prompt+='''\nCompact inventory only: no observation values and no repeated prose. Use short identifiers and minimum exact quotations. For each target table identify all reported factorial cells AND marginal means. A tillage-by-management interaction cell must have its own combined arm (and within-management comparison), or its non-tillage factor must be an explicit observation interaction_factors stratum used in pairing. Never silently attach irrigation/cover/fertilizer cell means to a tillage-only main-effect arm without retaining that factor. Include non-tillage marginal arms for audit but do not invent tillage contrasts. Independent RCBD, split-plot and CRD plots with ordinary t-test/ANOVA/LSD are NOT paired designs. Set paired_design=false for those; true only for explicit same-unit before/after measurements or explicitly paired plots with paired t-test. Cumulative infiltration, total water entry, water intake and irrigation inputs are not SWC storage/content and are outside target outcomes. Preserve moisture-adjustment negation: not adjusted/unadjusted/without adjustment must never be a moisture-adjusted basis rule. Aggregate concentrations per g or kg aggregate use aggregate_mass; do not conflate with per g or kg whole soil. Preserve every reported organic fraction and its original micrometre or millimetre unit. Do not infer independent replication from soil pits or laboratory subsamples.'''
    prompt+='\n'+SCOPE_PROMPT
    prompt+='\nInventory semantic cautions are downstream scoped audit notes, not reasons to discard target sources. Keep local observation coordinates separate from method narratives. A measurement_basis explanation may mention an ESM correction layer without binding all measurements to that layer. Report the original visible group label; disambiguation belongs in experiment/site/year/panel context. Repeated labels in different experiments or year panels are legal. Unknown numeric/boolean fields must be null, never an empty string. Preserve every explicitly reported WUE denominator (including irrigation alone and irrigation plus rainfall); grain numerator alone never implies an evapotranspiration denominator.'
    prompt+='\nRecord actual tillage implementation chronology in each arm definition and exact Methods provenance. Planned later plowing must not be treated as already applied at baseline, pre-tillage sampling, or the start of an event while fields were still fallow. Preserve arm-specific sampling/implementation dates and order, not just assigned tillage labels.'
    inv = inventory_with_recovery(client,pid,b,prompt,payload)
    return recover_table_routes(client, pid, inv, b)

def inventory_stage(client,pid,phase,prompt,payload,schema,options):
    local=copy.deepcopy(payload);opts=copy.deepcopy(options)
    for attempt in range(2):
        try:return call(client,pid,phase+('_bounded_retry' if attempt else ''),prompt,local,schema,request_options=opts)
        except InvalidOutput as exc:  # except-class: reraise
            save(OUT/'papers'/pid/'inventory_recovery_attempts'/(phase+'_'+str(attempt)+'.json'),dict(error=str(exc),retry_available=attempt==0,raw_receipt_preserved=True))
            if attempt:raise
            local['prior_validation_error']=str(exc)
            local['retry_instruction']='Fix only structural/schema errors; numeric unknowns=null. Return compact data, preserve source evidence and IDs.'
            if isinstance(exc,OutputTruncated):opts={**opts,'thinking':{'type':'disabled'}}

def inventory_with_recovery(client,pid,b,prompt,payload):
    try:return call(client,pid,'inventory',prompt,payload,INV,lambda d:inv_check(d,b),{'reasoning_effort':'low','thinking':{'type':'enabled'}})
    except InvalidOutput as e:  # except-class: technical
        truncated=isinstance(e,OutputTruncated)
        save(OUT/'papers'/pid/'inventory_first_failure.json',{'error':str(e),'recovery':'two_disjoint_schema_stages','thinking_disabled_only_after_length':truncated,'same_configuration_resent':False})
        # Always reduce output scope after failure. The original full inventory
        # configuration is never resent, including when reasoning used the cap.
        first=('paper','experiments','treatment_arms','comparisons','admission_confirmed','admission_reason','source_limitations')
        first=tuple(k for k in first if k in INV['properties'])
        rest=tuple(k for k in INV['properties'] if k not in first)
        design_schema=obj({k:INV['properties'][k] for k in first})
        registry_schema=obj({**{k:INV['properties'][k] for k in rest},'additional_treatment_arms':INV['properties']['treatment_arms'],'additional_comparisons':INV['properties']['comparisons']})
        options={'thinking':{'type':'disabled' if truncated else 'enabled'},'reasoning_effort':'low','max_tokens':32768}
        design=inventory_stage(client,pid,'inventory_design_recovery',prompt+'\nSTEP 1: return only design, arms, comparisons and admission. No asset registries.',{**payload,'prior_validation_error':str(e)},design_schema,options)
        registries=inventory_stage(client,pid,'inventory_registry_recovery',prompt+'\nSTEP 2: return assets and registries. Reuse supplied experiment/arm IDs exactly. Inspect EVERY management row/column heading in target result tables. If any reported marginal/main-effect/natural-reference group lacks an arm, append its full source-grounded record in additional_treatment_arms, then bind reported_arm_groups to that new ID. Do not mutate existing arms, do not omit a group because step 1 missed it, and never attach a marginal to a factorial cell. additional_comparisons may add corresponding tillage marginal comparisons. Do not add non-target outcomes.',{**payload,'frozen_design_and_arms':design},registry_schema,{**options,'max_tokens':16384})
        added=registries.pop('additional_treatment_arms');comp=registries.pop('additional_comparisons')
        if {a['arm_id'] for a in added}&{a['arm_id'] for a in design['treatment_arms']}:raise InvalidOutput('Additional registry arms must have new IDs')
        design['treatment_arms']+=added;design['comparisons']+=comp
        d,cleaned=sanitize({**design,**registries},INV);jsonschema.validate(d,INV)
        if cleaned:save(OUT/'papers'/pid/'sanitized_fields/merged_inventory.json',{'sanitized_fields':cleaned})
        return validate_recovered_inventory(client,pid,b,prompt,payload,d,options)

def validate_recovered_inventory(client,pid,b,prompt,payload,d,options):
    try:inv_check(d,b);return d
    except ValueError as exc:  # except-class: technical
        # A disjoint recovery may expose missing marginal arms only after both
        # halves exist. One bounded, source-grounded patch repairs their links.
        # Never reissue the full long inventory or mutate source means.
        save(OUT/'papers'/pid/'inventory_recovery_validation_failure.json',dict(error=str(exc),inventory=d))
        asset=INV['properties']['assets']['items']['properties']
        patch_schema=obj({'additional_treatment_arms':INV['properties']['treatment_arms'],
            'additional_comparisons':INV['properties']['comparisons'],
            'asset_group_replacements':arr(obj({'region_id':S,'reported_arm_groups':asset['reported_arm_groups']})),
            'source_limitations':SS})
        patch=call(client,pid,'inventory_cross_registry_repair',prompt+'\nFINAL BOUNDED LINK REPAIR: the design and asset registries already exist. Return only the requested patch. For each source-reported marginal group missing from arms, add the complete marginal arm and correct asset_group_replacements for every affected target figure/table. Never map a marginal to a factorial arm. Do not classify methods/input tables as target mean tables. No observation values. Preserve original existing arm IDs and labels. All new records need exact source evidence.',
            {**payload,'merged_inventory_to_validate':d,'validation_error':str(exc)},patch_schema,
            request_options={**options,'max_tokens':16384})
        ids={a['arm_id'] for a in d['treatment_arms']}
        if any(a['arm_id'] in ids for a in patch['additional_treatment_arms']):raise InvalidOutput('Repair cannot overwrite existing arm identities')
        d['treatment_arms']+=patch['additional_treatment_arms'];d['comparisons']+=patch['additional_comparisons']
        assets={a['region_id']:a for a in d['assets']}
        for change in patch['asset_group_replacements']:
            if change['region_id'] not in assets:raise InvalidOutput('Repair cannot create unknown source region')
            assets[change['region_id']]['reported_arm_groups']=change['reported_arm_groups']
        d['source_limitations']+=patch['source_limitations']
        inv_check(d,b);return d

def normalize_independent_design(inv):
    if inv.get('paper',{}).get('study_design_class')!='field_experiment':return
    exps={e['experiment_id']:e for e in inv.get('experiments',[])}
    for c in inv.get('comparisons',[]):
        e=exps.get(c.get('experiment_id'),{})
        evidence=' '.join(p['quote'] for x in (e,c) for p in x.get('provenance',[]))
        explicit_pair=re.search(r'paired\s+(?:t[ -]?test|samples?|plots?|quadrats?)|same\s+(?:plot|field|unit|sample).{0,80}(?:before|after|pre|post)',evidence,re.I)
        independent=re.search(r'randomi[sz]ed complete block|\bRCBD\b|completely randomi[sz]ed|split[ -]?plot',evidence+' '+str(e.get('design_type','')).replace('_',' '),re.I)
        if independent and not explicit_pair:
            c.setdefault('paired_design_model_reported',c.get('paired_design'))
            c['paired_design']=False;c['paired_design_rule']='independent_randomized_plots_no_explicit_paired_measurement'

def validate_management_periods(inv,strict=True):
    for arm in inv['treatment_arms']:
        exp=next((e for e in inv['experiments'] if e['experiment_id']==arm['experiment_id']),{})
        years=[s['year'] for s in exp.get('sampling_events',[]) if s.get('year') and s.get('event_type') in ('sampling','harvest')]
        for legacy in arm.get('historical_management_legacy',[]):
            if legacy.get('start_year') and legacy.get('end_year') and legacy['start_year']>legacy['end_year']:issue(inv,strict,'legacy_management_dates_reversed','Legacy management dates reversed','arm',arm.get('arm_id',''),'mean')
            if years and legacy.get('end_year') and legacy['end_year']<min(years) and re.search(r'burn',legacy['action'],re.I) and arm['management']['residue_action']=='burned':issue(inv,strict,'current_historical_residue_conflict','Historical burning ceased before measurement, cannot be current residue_action; require actual current evidence','arm',arm.get('arm_id',''),'mean')
def observation_schema(inv):
    schema=copy.deepcopy(OBSERVATIONS);props=schema['properties']['observations']['items']['properties']
    props.pop('outcome_metric')
    props.update(metric_id=enum(*[r['metric_id'] for r in inv['metric_registry']]),site_id=enum('',*[r['site_id'] for r in inv['site_registry']]),stratum_id=enum('',*[r['stratum_id'] for r in inv['stratum_registry']]))
    props['equivalent_soil_mass_Mg_ha']=N
    props.update(basis_rule_id=enum('',*[r['basis_rule_id'] for r in inv.get('measurement_basis_rules',[])]),source_row_index=I,source_column_index=I,subgroup_context=S,interaction_factors=arr(obj({'factor':S,'level':S})))
    props['arm_id']=enum(*[r['arm_id'] for r in inv['treatment_arms']]);props['experiment_id']=enum(*[r['experiment_id'] for r in inv['experiments']]);schema['properties']['observations']['items']['required']=list(props)
    return schema
def validate_obs(d,inv,sources,table=None):
    arms={r['arm_id']:r for r in inv['treatment_arms']};metrics={r['metric_id']:r for r in inv['metric_registry']};sites={r['site_id']:r for r in inv['site_registry']}
    excluded=[{**r,'deterministic_exclusion_reason':outside_target_reason(r)} for r in d['observations'] if outside_target_reason(r)]
    if excluded:
        d.setdefault('excluded_non_target_observations',[]).extend(excluded)
        d['observations']=[r for r in d['observations'] if not outside_target_reason(r)]
    for r in d['observations']:
        if r['arm_id'] not in arms or r['experiment_id']!=arms[r['arm_id']]['experiment_id']:raise ValueError('Unknown/mismatched arm')
        if r['outcome_domain']!=metrics[r['metric_id']]['outcome_domain']:raise ValueError('Metric-domain mismatch')
        if r['site_id'] and sites[r['site_id']]['arm_ids'] and r['arm_id'] not in sites[r['site_id']]['arm_ids']:raise ValueError('Arm not assigned to this site')
        if table:validate_table_row(r,inv,table)
        factors=r.get('interaction_factors',[])
        if any(not f['factor'].strip() or not f['level'].strip() for f in factors):raise ValueError('Interaction factors need both name and actual cell level')
        if re.search(r'interaction|subtreatment|sub-treatment',r.get('subgroup_context',''),re.I) and not factors and arms[r['arm_id']].get('arm_estimand_type')!='factorial_cell':raise ValueError('Interaction cell requires composite arm or explicit factor stratum')
        if r['mean_value'] is not None:
            matched=[{**e,'quote_match':True} for e in r['provenance'] if any(quote_match(e['quote'],s['text'],'table' in s['kind'])[0] for s in sources)]
            if not numeric_located({**r,'provenance':matched,'data_location_type':'table'}):raise ValueError('Mean not quoted within current target source; no reference-only numbers')

def validate_obs_isolated(d,inv,sources,table=None):
    """After one bounded block retry retain clean rows and quarantine bad rows."""
    kept=[]
    for r in d['observations']:
        one={'observations':[r]}
        try:validate_obs(one,inv,sources,table)
        except ValueError as exc:  # except-class: row_flag
            r.setdefault('local_validation_errors',[]).append(str(exc))
            exception_flag(r,'H12',exc)
            r.setdefault('quality_flags',[]).append('ambiguous_local_observation_validation')
        kept+=one['observations']
        if one.get('excluded_non_target_observations'):d.setdefault('excluded_non_target_observations',[]).extend(one['excluded_non_target_observations'])
    d['observations']=kept

def validate_table_row(r,inv,t):
    ri=r.get('source_row_index');ci=r.get('source_column_index')
    row=next((x for x in t['rows'] if x['row_index']==ri and x['role']=='data'),None)
    if row is None or not isinstance(ci,int) or not 1<=ci<=t['width']:raise ValueError('Table observation needs valid original expanded row and 1-based column')
    cell=row['cells'][ci-1]
    if r['mean_value'] is not None and not numeric_located({'mean_value':r['mean_value'],'provenance':[{'quote':cell,'quote_match':True}],'data_location_type':'table'}):raise ValueError('Mean not present in addressed cell')
    if t.get('experiment_ids') and r['experiment_id'] not in t['experiment_ids']:raise ValueError('Experiment conflicts with full table caption scope')
    label=' '.join(row['cells'][:min(ci-1,2)])
    arm=next(a for a in inv['treatment_arms'] if a['arm_id']==r['arm_id'])
    interaction_table=re.search(r'interaction|sub[ -]?treatments?',t.get('caption','')+' '+' '.join(t.get('column_header_paths',[])),re.I)
    if interaction_table and not r.get('is_marginal_mean') and not r.get('interaction_factors'):
        actual=compact(label);defined=compact(arm['arm_label_reported'])
        if actual and actual!=defined:raise ValueError('Interaction row label not fully represented by combined arm; supply explicit interaction_factors')
    # Match source treatment tokens against the frozen registry, not acronym meaning.
    codes={v for a in inv['treatment_arms'] for v in re.findall(r'\b[A-Z]{2,6}\b',a['arm_label_reported'].replace('_',' ').replace('-',' '))}
    boundary=lambda v,text:re.search(r'(?<![A-Za-z0-9])'+re.escape(v)+r'(?![A-Za-z0-9])',text)
    given={v for v in codes if boundary(v,label)}
    if given and not all(boundary(v,arm['arm_label_reported']) for v in given):raise ValueError('Expanded row treatment label conflicts with arm_id: '+label)
    header=t['column_header_paths'][ci-1];years=re.findall(r'\b(?:19|20)\d{2}\b',header)
    if len(set(years))==1 and r['measurement_year']!=years[0]:raise ValueError('Observation year lost from multilevel column header: '+header)
    tails=[x for x in t['rows'] if x['row_index'] in row['group_tail_rows'] and x['role']=='dispersion']
    declared=error_definitions(' '.join([t['caption'],*t.get('context_notes',[])]+[x['cells'][0] for x in tails]))
    if r['uncertainty_value'] is not None and r['uncertainty_type']=='unknown' and declared:raise ValueError('Known error definition not inherited: '+str(declared))
    se=[x for x in tails if error_definitions(x['cells'][0])==['SE']]
    if len(se)==1 and re.search(r'\d',se[0]['cells'][ci-1]):
        if r['uncertainty_value'] is None or r['uncertainty_type']!='SE':raise ValueError('Grouped SEM summary must be bound to each relevant mean column')
        if not numeric_located({'mean_value':r['uncertainty_value'],'provenance':[{'quote':se[0]['cells'][ci-1],'quote_match':True}],'data_location_type':'table'}):raise ValueError('SEM comes from wrong group or column')
        if r.get('is_marginal_mean'):r['uncertainty_scope']='model_marginal_mean_SEM'
    r['row_context']=' | '.join(row['group_titles']+row['cells'][:ci-1])
    r['column_context']=header;r['declared_error_types']=declared
    r['model_table_figure_id']=r.get('table_figure_id','')
    r['table_figure_id']=t.get('table_figure_id','')
    r['printed_table_binding']=t.get('printed_table_binding')
    r['table_particle_size_map']=t.get('particle_size_map',[])
    r['source_cell_binding']={'row':ri,'column':ci,'origin':row['cell_origins'][ci-1],'printed_cell':cell,'dispersion_rows':[x['row_index'] for x in tails]}
def hydrate(row,inv,b,region,kind,index):
    row=copy.deepcopy(row);site=next((s for s in inv['site_registry'] if s['site_id']==row.get('site_id')),None);st=next((s for s in inv['stratum_registry'] if s['stratum_id']==row.get('stratum_id')),None)
    row.update(site_name_reported=site['site_name'] if site else '',stratum_label_reported=st['stratum_label'] if st else '')
    row=safe_normalize(row,inv);bind_provenance(row,b)
    from tillage_timing import annotate_tillage_timing
    annotate_tillage_timing(row,next((a for a in inv['treatment_arms'] if a['arm_id']==row['arm_id']),{}))
    if row.get('uncertainty_type')=='SE' and row.get('uncertainty_n_scope')=='independent_units_per_arm':
        evidence={'provenance':row.get('uncertainty_n_evidence',[])};bind_provenance(evidence,b)
        row['uncertainty_n_evidence']=evidence['provenance']
        if not evidence['source_evidence_located'] or not any(re.search(r'(?:SE|standard error).{0,100}(?:plot|replicat)|(?:plot|replicat).{0,100}(?:SE|standard error)',p['quote'],re.I|re.S) for p in evidence['provenance']):row['uncertainty_n_scope']='unresolved'
    row.update(arm_observation_id=f"{b['paper_id']}:{region}:{index}",paper_id=b['paper_id'],data_location_type=kind,source_region_id=region,extractor='deepseek-flash-high-v5',extraction_method='archived_text_extraction');return row
def values(client,pid,inv,b):
    schema=observation_schema(inv);folder=OUT/'papers'/pid
    context={'arms':inv['treatment_arms'],'experiments':inv['experiments'],'site_registry':inv['site_registry'],'stratum_registry':inv['stratum_registry'],'metric_registry':inv['metric_registry'],'measurement_basis_rules':inv.get('measurement_basis_rules',[]),'inventory_warnings':inv.get('inventory_warnings',[])}
    splits=[];errors=table_route_errors(inv, b)
    invalid_routes = {e['source'] for e in errors}
    plans=[('body','text',compact_sources(b),None,None)]
    for a in inv['assets']:
        if a['action']!='extract_table' or a['region_id'] in invalid_routes:continue
        asset=next(x for x in b['assets'] if x['region_id']==a['region_id'])
        try:t=prepare_table(b,asset,a)
        except (ValueError,KeyError,IndexError) as exc:  # except-class: technical
            err=dict(source=a['region_id'],stage='table_preprocessing',error=str(exc),continued_later_tables=True)
            errors.append(err);save(folder/'validation_failures'/(a['region_id']+'_preparation.json'),err);continue
        for row in t['rows']:
            sid=t['source_id']+'_expanded_r'+str(row['row_index']).zfill(3)
            if not any(x['source_id']==sid for x in b['sources']):
                b['sources'].append(dict(source_id=sid,physical_page=t['physical_page'],kind='archived_v190_table_row',parent_source_id=t['source_id'],text=' | '.join(row['group_titles']+row['cells']),span_expanded=True,cell_origins=row['cell_origins']))
        save(folder/'expanded_tables'/(a['region_id']+'.json'),t)
        selected=a.get('current_study_data_row_indices',[r['row_index'] for r in t['rows'] if r['role']=='data'])
        plans.append((a['region_id'],'table',[],t,selected))
    save(folder/'source_bundle.json',b)
    def extract(name,kind,sources,t=None,indices=None,depth=0):
        part=folder/'text_parts'/f'{name}.json'
        if part.exists():return read(part)['observations']
        if t is not None and not indices:
            save(part,dict(observations=[],coverage_note='No numeric data rows in this source table; definitions retained in inventory',unresolved_items=[]));return []
        packet=render_packet(t,indices) if t else None
        if t:
            ids={t['source_id']+'_expanded_r'+str(r['row_index']).zfill(3) for r in packet['data_rows']+packet['group_tail_rows']}
            sources=[x for x in b['sources'] if x['source_id'] in ids]
            # Captions/notes may explain error and scope, but cannot supply means.
        payload={**context,'target_source':{'region_id':name,'kind':kind},'target_sources':sources,'table_context':packet}
        prompt=TEXT_PROMPT+"""
Use registry IDs. measurement_basis is observation-specific; select basis_rule_id only within its experiment/site/metric scope. Keep source_row_index and source_column_index (1-based original expanded grid) for tables; null for body. Every table cell has physical inherited row labels, full multilevel headers, preceding group titles and grouped SEM tails. Inherit year, soil compartment and depth from ALL header levels. SEM is standard error of a mean, bind the SAME COLUMN in SAME GROUP to each applicable mean; LSD/SED are not SEM. Include caption/footnote error evidence in provenance. A given table's short/long-term label overrides similarity of arm names. Body is one whole block, only explicitly printed means. For tables only selected data_rows are means, group_tail_rows are metadata, not extra observations. Use provided expanded source_row_ids for evidence, quote exact cells/rows. Do not omit marginal means or known uncertainty. All target numeric cells must be covered. Preserve raw treatment code in row_context and independent aggregate/compartment/sieving/depth labels in subgroup_context. Moisture adjustment keeps grain_yield; relative percent increase is not absolute yield. Never copy profile ESM reference mass into a thinner layer."""
        prompt+='\nFor any interaction cell whose non-tillage management is not already fully encoded in its combined arm, put every non-tillage factor and that cell level in interaction_factors. Use identical factor/level spelling across tillage arms; never mix marginal with interaction means. Preserve organic fraction labels and micro/metre units in subgroup_context; use a short exact label, not an explanatory paragraph. For grain yield, copy explicit moisture-adjustment negation. Cumulative infiltration/water entry/intake is not soil water storage and must not be extracted as SWC. No paraphrased footnotes in provenance.'
        failure=None
        for attempt in range(2):
            try:
                checker=validate_obs_isolated if attempt else validate_obs
                d=call(client,pid,'values_'+name+('_validation_retry' if attempt else ''),prompt,payload,schema,lambda d:checker(d,inv,sources,t))
                if d.get('unresolved_items'):errors.append({'source':name,'priority':'high','unresolved_items':d['unresolved_items']})
                hydrated=[]
                for i,r in enumerate(d['observations']):
                    try:hydrated.append(hydrate(r,inv,b,name,kind,i))
                    except ValueError as exc:  # except-class: row_flag
                        if not attempt:raise
                        r=copy.deepcopy(r);r.update(arm_observation_id=f'{pid}:{name}:{i}',paper_id=pid,source_region_id=name,data_location_type=kind)
                        r.setdefault('local_validation_errors',[]).append(str(exc));r.setdefault('quality_flags',[]).append('ambiguous_local_observation_validation')
                        exception_flag(r,'H12',exc)
                        d.setdefault('quarantined_observations',[]).append(r)
                        hydrated.append(r)
                        errors.append({'source':name,'observation_id':r['arm_observation_id'],'row_validation_errors':r['local_validation_errors'],'continued_later_tables':True})
                d['observations']=hydrated
                for r in hydrated:
                    if r.get('local_validation_errors'):errors.append({'source':name,'observation_id':r['arm_observation_id'],'row_validation_errors':r['local_validation_errors'],'continued_later_tables':True})
                save(part,d);return d['observations']
            except BudgetStop:raise  # except-class: reraise
            except (InvalidOutput,ValueError) as e:  # except-class: technical
                failure=str(e);payload['prior_validation_error']=failure
                save(folder/'validation_failures'/(name+'_'+str(attempt)+'.json'),dict(error=failure,depth=depth,error_type=type(e).__name__,scope='single_source_including_hydrate',continue_later_tables=True))
                if 'truncat' in failure.lower():break
        if any(x in str(failure) for x in ('Arm not assigned to this site','Unknown/mismatched arm','Metric-domain mismatch')):
            errors.append({'source':name,'error':failure,'depth':depth,'no_recursive_split':'registry_identity_error_not_source_size'});return []
        if depth>=4:errors.append({'source':name,'error':failure,'depth':depth});return []
        if t:
            parts=split_indices(t,indices)
            if not parts:errors.append({'source':name,'error':failure,'depth':depth});return []
            splits.append(dict(source=name,reason=failure,depth=depth,physical_span_expansion=True,full_context_carried=True,split_after_real_failure=True))
            return extract(name+'_a',kind,[],t,parts[0],depth+1)+extract(name+'_b',kind,[],t,parts[1],depth+1)
        if len(sources)>1:
            mid=len(sources)//2;parts=[sources[:mid],sources[mid:]]
        elif sources and len(sources[0]['text'])>2500:
            value=sources[0]['text'];mid=len(value)//2;cut=value.rfind('\n',0,mid);cut=cut if cut>len(value)//3 else mid
            parts=[[{**sources[0],'text':value[:cut]}],[{**sources[0],'text':value[cut:]}]]
        else:errors.append({'source':name,'error':failure,'depth':depth});return []
        splits.append(dict(source=name,reason=failure,depth=depth,split_after_real_failure=True))
        return extract(name+'_a',kind,parts[0],depth=depth+1)+extract(name+'_b',kind,parts[1],depth=depth+1)
    for name,kind,sources,t,indices in plans:
        try:extract(name,kind,sources,t,indices)
        except BudgetStop as e:errors.append({'source':name,'error':str(e)});break  # except-class: technical
        except TransportFailure as e:errors.append({'source':name,'error':str(e),'continued_later_tables':True});continue  # except-class: technical
        except (InvalidOutput,ValueError) as e:  # except-class: technical
            failure={'source':name,'error':str(e),'error_type':type(e).__name__,'scope':'single_source','continued_later_tables':True}
            errors.append(failure);save(folder/'validation_failures'/(name+'_terminal.json'),failure)
    rows=[r for p in sorted((folder/'text_parts').glob('*.json')) for r in read(p)['observations']]
    errors+=completeness_warnings(inv,rows,b)
    save(folder/'text_observations.json',rows);save(folder/'split_audit.json',splits);return rows,errors,splits
def one(client,paper):
    pid=paper['paper_id'];folder=OUT/'papers'/pid;start=time.monotonic()
    if (folder/'text_done.json').exists() and not cached_table_gaps(folder):
        return read(folder/'text_done.json')
    b=read(folder/'source_bundle.json')
    try:
        repair_table_regions(b)
        raw_path = folder/'inventory_raw.json'
        cached = raw_path if raw_path.exists() else folder/'inventory.json'
        inv = recover_table_routes(client, pid, read(cached), b) if cached.exists() else inventory(client,pid,b)
        save(raw_path,inv)
        save(folder/'inventory_warnings.json',inv.get('inventory_warnings',[]))
        for group in ('experiments','treatment_arms','comparisons','assets','site_registry','stratum_registry','metric_registry','measurement_basis_rules'):
            for r in inv[group]:bind_provenance(r,b,{a['arm_id']:a for a in inv['treatment_arms']})
        bind_provenance(inv['paper'],b);save(folder/'inventory.json',inv)
        if inv['admission_confirmed'] and inv['treatment_arms'] and inv['metric_registry']:rows,errors,splits=values(client,pid,inv,b)
        else:rows=[];errors=table_route_errors(inv, b);splits=[];save(folder/'text_observations.json',[])
        result={'paper_id':pid,'status':'complete' if not errors else 'partial','observations':len(rows),'errors':errors,'actual_failure_splits':len(splits),'admission_confirmed':inv['admission_confirmed'],'admission_reason':inv['admission_reason'],'seconds':time.monotonic()-start,'original_figure_regions':sum(a['kind']=='figure' for a in b['assets']),'target_regions':sum(a['action']=='read_figure' for a in inv['assets'])}
    except Exception as e:result={'paper_id':pid,'status':'error','error':type(e).__name__+': '+str(e)[:600],'seconds':time.monotonic()-start}  # except-class: technical
    save(folder/'text_done.json',result);return result
