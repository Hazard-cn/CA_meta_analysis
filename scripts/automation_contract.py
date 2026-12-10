"""v2.8.2 deterministic repairs on reviewed evidence; no source truth inference."""
from pathlib import Path
import csv,json,hashlib,re
from collections import Counter
from decimal import Decimal

KEYS={'papers':'paper_id','experiments':'experiment_id','treatment_arms':'arm_id','comparisons':'comparison_id','arm_observations':'arm_observation_id'}
BASE_UNITS={'baseline_available_p_value':'mg P kg-1','baseline_available_k_value':'mg K kg-1','baseline_total_n':'g N kg-1'}

def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def csv_rows(path):
    with Path(path).open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def write_rows(path,rows):
    path=Path(path)
    with path.open(encoding='utf-8-sig',newline='') as f:header=next(csv.reader(f))
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=header,lineterminator='\n');w.writeheader();w.writerows(rows)
def safe_file(folder,name):
    if not isinstance(name,str) or not name or Path(name).is_absolute():raise ValueError('relative file path required')
    p=(Path(folder)/name).resolve()
    if not p.is_relative_to(Path(folder).resolve()) or not p.is_file():raise ValueError('missing or escaping evidence file')
    return p

def binding_ok(folder,r):
    if not isinstance(r,dict) or r.get('review_status')!='reviewed':return False
    if any(not str(r.get(k,'')).strip() for k in ['reviewer','source_quote','source_locator','source_pdf_page']):return False
    if not re.fullmatch(r'[1-9][0-9]*(?:;[1-9][0-9]*)*',str(r.get('source_pdf_page'))):return False
    try:
        p=safe_file(folder,r.get('evidence_image'))
        return digest(p)==r.get('evidence_image_sha256')
    except (OSError,ValueError):return False

def load_records(folder,name):
    p=Path(folder)/name
    if not p.exists():return []
    d=json.loads(p.read_text(encoding='utf-8-sig'))
    if not isinstance(d,dict) or d.get('version')!='1' or not isinstance(d.get('records'),list) or any(not isinstance(r,dict) for r in d['records']):raise ValueError(name+': invalid record contract')
    return d['records']

def authorized_update(folder,r,core):
    """Allow only empty fields with a source-reviewed, exact field binding."""
    from numeric_contract import decimal_value,normalize_unit,scaled_equal,validate_conversion_contract
    if not binding_ok(folder,r):return 'source binding not verified'
    field=r.get('field');value=str(r.get('normalized_value',''))
    if field not in core:return 'unknown target field'
    table='arm_observations' if field in {'n','outcome_metric'} else 'experiments'
    if field not in {'n','outcome_metric','baseline_ph','baseline_soc_value'}|set(BASE_UNITS) or r.get('table')!=table:return 'field/table outside automatic repair whitelist'
    # Even an already-current binding must satisfy its source and unit rule.
    already_current=core.get(field,'')==value and value!=''
    if (core.get(field,'')!='' and not already_current) or r.get('old_value')!='':return 'nonblank field cannot be overwritten automatically'
    def accepted():return 'already_current' if already_current else 'apply'
    if decimal_value(value) is None and field!='outcome_metric':return 'finite value required'
    if field=='outcome_metric':
        if (r.get('rule')=='reviewed_observed_depth' and value=='depth'
            and core.get('outcome_name_reported','').casefold()=='frost depth'
            and normalize_unit(core.get('unit_reported')) in {'mm','cm','m'}
            and r.get('measurement_role')=='measured_depth_not_sampling_layer'):
            return accepted()
        return 'unsupported measurement definition'
    if field=='n':
        number=decimal_value(value)
        if (r.get('n_basis')=='independent_experimental_units' and r.get('statistic_level')=='arm_mean'
                and number>0 and number==number.to_integral_value()
                and str(r.get('reported_value'))==value):return accepted()
        return 'n requires independent plot/experimental-unit source evidence'
    if field in {'baseline_ph','baseline_soc_value'}|set(BASE_UNITS):
        if r.get('timing')!='before_treatment' or not r.get('depth_basis'):return 'baseline timing/depth unresolved'
        if field=='baseline_ph':
            return accepted() if r.get('raw_unit')=='dimensionless' and 0<=decimal_value(value)<=14 and scaled_equal(r.get('raw_value'),1,value) else 'pH mismatch'
        if field=='baseline_soc_value':
            if (str(r.get('depth_top_cm',''))!=core.get('baseline_soc_depth_top_cm','')
                or str(r.get('depth_bottom_cm',''))!=core.get('baseline_soc_depth_bottom_cm','')):return 'SOC depth not pre-established'
            target=core.get('baseline_soc_unit')
        else:target=BASE_UNITS[field]
        if re.search(r'ha|m[−-]?2|m²',str(r.get('raw_unit','')),re.I):return 'area amount cannot be converted to concentration by this rule'
        a,b=normalize_unit(r.get('raw_unit')),normalize_unit(target)
        if a in {'%','percent'} and b in {'%','percent'}:issues={'errors':[],'blockers':[]};factor='1'
        else:factor=r.get('conversion_factor');issues=validate_conversion_contract(r.get('raw_unit'),target,factor)
        return accepted() if not issues['errors'] and not issues['blockers'] and scaled_equal(r.get('raw_value'),factor,value) else 'unproved unit conversion'
    return 'field outside automatic repair whitelist'

def apply_reviewed_updates(folder):
    folder=Path(folder)
    # A new independent revision and its frozen five-table baseline are mandatory.
    provenance=json.loads((folder/'revision_provenance.json').read_text(encoding='utf8'))
    if Path(provenance['source_directory']).resolve()==folder.resolve() or not (folder/'baseline').is_dir():raise ValueError('independent revision required')
    data={t:csv_rows(folder/(t+'.csv')) for t in KEYS}
    approvals=load_records(folder,'automatic_field_bindings.json');keys=Counter((r.get('table'),r.get('record_id'),r.get('field')) for r in approvals)
    plan=[];accepted=[]
    for r in approvals:
        key=(r.get('table'),r.get('record_id'),r.get('field'));matches=[x for x in data.get(key[0],[]) if x.get(KEYS.get(key[0],''))==key[1]]
        status='ambiguous or orphan field binding'
        if len(matches)==1 and keys[key]==1:status=authorized_update(folder,r,matches[0])
        plan.append(dict(table=key[0],record_id=key[1],field=key[2],status=status))
        if status=='apply':accepted.append((r,matches[0]))
    # Validate all before any edit; unresolved proposals stay visible and untouched.
    log=csv_rows(folder/'change_log.csv');changed=set()
    for r,core in accepted:
        f=r['field'];old=core[f];core[f]=str(r['normalized_value']);changed.add(r['table'])
        log.append(dict(source_version=provenance['source_version'],table=r['table'],record_id=r['record_id'],field=f,old_value=old,new_value=core[f],source_pdf_page=r['source_pdf_page'],table_figure_id=r.get('table_figure_id','source binding'),reason='v2.8.2 deterministic rule '+r.get('rule','reviewed_field_transfer')+'; '+r['source_locator']+'; source-reviewed binding retained in automatic_field_bindings.json',review_status='reviewed'))
    for t in changed:write_rows(folder/(t+'.csv'),data[t])
    if accepted:write_rows(folder/'change_log.csv',log)
    return {'applied_fields':len(accepted),'plan':plan,'source_accuracy_verified':False,'analysis_ready':False}

def background_crop_role(folder,position,point,core,errors):
    """An exact frozen-point binding separates site history from observation crop.
    No numerical geometry, source unit or reader qualification can be overridden.
    """
    try:records=load_records(folder,'figure_context_roles.json')
    except (OSError,ValueError) as exc:errors.append(str(exc));return False
    selected=[r for r in records if r.get('position_id')==position.get('position_id')]
    if not selected:return False
    if len(selected)!=1:errors.append('figure context role: duplicate position');return False
    r=selected[0]
    valid=(binding_ok(folder,r) and r.get('field')=='crop' and r.get('role')=='site_background_only'
           and r.get('arm_observation_id')==core.get('arm_observation_id')
           and r.get('point_id')==position.get('point_id') and r.get('bundle_dir')==position.get('bundle_dir')
           and r.get('frozen_value')==point.get('crop') and core.get('crop_name')==''
           and r.get('core_value')=='' and r.get('observation_crop_status')=='not_attributed')
    try:
        valid=valid and digest(safe_file(folder,position['bundle_dir']+'/generic_values.csv'))==r.get('frozen_values_sha256')
        background=r.get('background_evidence_image');valid=valid and digest(safe_file(folder,background))==r.get('background_evidence_sha256')
    except (OSError,ValueError,KeyError):valid=False
    if not valid:errors.append('figure context role: invalid exact source/frozen point binding')
    return valid

def screening_classification(folder,data):
    """Return only field-inapplicability for a documented excluded screening record."""
    try:records=load_records(folder,'screening_disposition.json')
    except (OSError,ValueError) as exc:return {'errors':[str(exc)],'excluded':False}
    if not records:return {'errors':[],'excluded':False}
    if len(records)!=1:return {'errors':['screening disposition must be unique'],'excluded':False}
    r=records[0]
    valid=(binding_ok(folder,r) and r.get('paper_id')==Path(folder).name and r.get('decision')=='excluded_observational'
           and len(data.get('papers',[]))==1 and len(data.get('experiments',[]))==1
           and not any(data.get(t) for t in ['arm_observations','treatment_arms','comparisons']))
    try:
        scope=safe_file(folder,'scope_manifest.json');decisions=safe_file(folder,'source_scope_decisions.json')
        valid=valid and digest(scope)==r.get('scope_manifest_sha256') and digest(decisions)==r.get('source_scope_decisions_sha256')
        valid=valid and json.loads(scope.read_text(encoding='utf8')).get('include_observational') is False
        decisions=json.loads(decisions.read_text(encoding='utf8')).get('decisions',[])
        linked=[d for d in decisions if d.get('source_id')==r.get('source_decision_id')]
        valid=valid and len(linked)==1 and linked[0].get('exclusion_basis')=='observational_excluded' and linked[0].get('review_status')=='reviewed'
        valid=valid and linked[0].get('source_quote')==r.get('source_quote') and linked[0].get('evidence_image')==r.get('evidence_image')
    except (OSError,ValueError):valid=False
    if not valid:return {'errors':['screening disposition: unsupported exclusion or changed source/scope binding'],'excluded':False}
    ex=data['experiments'][0];exempt=[f"{ex['experiment_id']}.{f}: required field is blank" for f in ('site_id','measurement_context') if not ex.get(f)]
    return {'errors':[],'excluded':True,'not_applicable_messages':exempt,'reason':'No intervention observations within the frozen scope; site/context placeholders are not fabricated.'}
