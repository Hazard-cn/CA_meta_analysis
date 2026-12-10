"""v2.8.1 source-bound repair extensions. No core schema changes or inferred values.

These declarations preserve evidence and pending decisions; validation is not
independent source review and never authorizes meta-analysis.
"""
import csv
import json
import re
from collections import Counter

NONMEAN_TYPES = {'plotted_coordinate', 'range', 'quantile', 'threshold', 'absolute_difference', 'curve_point', 'interquartile_range', 'probability', 'exceedance_quantile'}
BASE_UNITS = {'baseline_available_p_value': 'mg P kg-1', 'baseline_available_k_value': 'mg K kg-1',
              'baseline_total_n': 'g N kg-1', 'baseline_ph': 'dimensionless'}
BASE_FIELDS = set(BASE_UNITS) | {'baseline_soc_value'}

def read_contract(folder, name, errors):
    path = folder / name
    if not path.exists():
        return []
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(value, dict) or value.get('version') != '1' or not isinstance(value.get('records'), list):
            raise ValueError('expected version 1 and records array')
        if any(not isinstance(r, dict) for r in value['records']):
            raise ValueError('records must be objects')
        return value['records']
    except (OSError, UnicodeError, ValueError) as exc:
        errors.append(f'{name}: {exc}')
        return []

def unknown_uncertainty_bridge(core, position):
    """Unknown statistical type stays blank in v1.7 and unclear in evidence."""
    return (position.get('uncertainty_capture') == 'unavailable'
            and position.get('uncertainty_type') == 'unclear'
            and not str(core.get('uncertainty_type', '')).strip()
            and not any(str(core.get(k, '')).strip() for k in ('uncertainty_value', 'sd_derived'))
            and not str(position.get('uncertainty_value_reported', '')).strip())

def relation_unit_evidence(folder, relation, ref, row, errors, check_file):
    entries = read_contract(folder, 'result_relation_unit_evidence.json', errors)
    matched = [e for e in entries if e.get('record_id') == relation.get('relation_id')]
    if not matched:
        return []
    for e in matched:
        for key, expected in {'table': 'source_result_relations', 'field': 'value_scale_factor',
                'reference_result_id': ref.get('result_id'), 'result_id': row.get('result_id'),
                'from_unit': ref.get('unit_reported'), 'to_unit': row.get('unit_reported')}.items():
            if e.get(key) != expected:
                errors.append(f"relation unit {relation.get('relation_id')}: wrong {key} binding")
                return []
        for field in ('source_quote', 'reference_source_locator', 'reference_evidence_image'):
            if not str(e.get(field, '')).strip():
                errors.append(f"relation unit {relation.get('relation_id')}: missing {field}")
                return []
        for field in ('evidence_image', 'reference_evidence_image'):
            if not check_file(e.get(field, ''), f'relation unit {field}'):
                return []
        if e.get('evidence_image') != row.get('evidence_image') or e.get('reference_evidence_image') != ref.get('evidence_image'):
            errors.append('relation unit: source images must bind both ledger endpoints')
            return []
    return matched

def validate_nonmean(folder, row, errors, blockers, check_file):
    from numeric_contract import decimal_value, normalize_unit
    label = f"nonmean {row.get('result_id')}"
    if row.get('result_type') not in NONMEAN_TYPES or row.get('arm_observation_id') or row.get('reference_result_id') or row.get('relation_id'):
        errors.append(f'{label}: nonmean must have a supported type and no core/duplicate link')
        if row.get('result_type') not in NONMEAN_TYPES: return
    entries = read_contract(folder, 'nonmean_source_evidence.json', errors)
    selected = [x for x in entries if x.get('result_id') == row.get('result_id')]
    if len(selected) != 1:
        blockers.append(f'{label}: exactly one typed source payload required')
        return
    item = selected[0]
    if item.get('result_type') != row.get('result_type') or item.get('source_locator') != row.get('source_locator') or item.get('evidence_image') != row.get('evidence_image'):
        errors.append(f'{label}: payload/source binding differs')
    check_file(item.get('evidence_image', ''), label)
    if item.get('review_status') != 'reviewed' or not item.get('reviewer'):
        blockers.append(f'{label}: nonmean payload source review pending')
    if item.get('source_value_raw') != row.get('value_raw') or item.get('unit') != row.get('unit_reported'):
        errors.append(f'{label}: raw expression/unit must be preserved')
    payload = item.get('payload', {})
    if not isinstance(payload, dict):
        errors.append(f'{label}: payload must be an object'); return
    kind = item.get('result_type')
    if kind in {'plotted_coordinate', 'curve_point'}:
        mate = [x for x in entries if x.get('result_id') == payload.get('paired_result_id')]
        if (payload.get('axis') not in {'x','y'} or len(mate) != 1
                or not isinstance(mate[0].get('payload'), dict)
                or mate[0].get('payload',{}).get('paired_result_id') != row.get('result_id')
                or mate[0].get('payload',{}).get('axis') == payload.get('axis')
                or not payload.get('marker_id') or mate[0].get('payload',{}).get('marker_id') != payload.get('marker_id')):
            errors.append(f'{label}: coordinate pair must share marker identity with reciprocal opposite axes')
        if decimal_value(payload.get('value')) != decimal_value(row.get('value_reported')) or decimal_value(payload.get('value')) is None:
            errors.append(f'{label}: coordinate scalar differs or is missing')
    elif kind == 'range':
        low, high = decimal_value(payload.get('lower')), decimal_value(payload.get('upper'))
        if low is None or high is None or low > high or str(row.get('value_reported','')).strip():
            errors.append(f'{label}: range needs ordered bounds and no fabricated scalar mean')
    else:
        if decimal_value(payload.get('value')) is None or decimal_value(payload.get('value')) != decimal_value(row.get('value_reported')):
            errors.append(f'{label}: typed scalar missing/mismatched')
        required = {'quantile': ('probability','population'), 'threshold': ('operator','criterion'),
                    'absolute_difference': ('minuend','subtrahend','direction'), 'interquartile_range': ('lower_probability','upper_probability','population'), 'probability': ('event','population'), 'exceedance_quantile': ('exceedance_probability','population')}[kind]
        if any(not str(payload.get(k,'')).strip() for k in required):
            errors.append(f'{label}: statistic definition incomplete')
        if kind == 'quantile' and not (decimal_value(payload.get('probability')) is not None and 0 <= decimal_value(payload['probability']) <= 1):
            errors.append(f'{label}: quantile probability must lie in [0,1]')
        if kind == 'interquartile_range' and (str(payload.get('lower_probability')) != '0.25' or str(payload.get('upper_probability')) != '0.75' or decimal_value(payload.get('value')) is None or decimal_value(payload.get('value')) < 0):
            errors.append(f'{label}: IQR must be nonnegative Q75-Q25, never SD')
        if kind in {'probability','exceedance_quantile'}:
            probability = decimal_value(payload.get('value') if kind=='probability' else payload.get('exceedance_probability'))
            if kind == 'probability':
                unit = normalize_unit(item.get('unit'))
                if unit in {'%', 'percent'} and probability is not None:
                    probability /= 100
                elif unit not in {'1', 'dimensionless', 'fraction', 'probability'}:
                    errors.append(f'{label}: probability needs an explicit fraction or percent unit')
            if probability is None or not 0 <= probability <= 1:
                errors.append(f'{label}: probability must lie in [0,1]')
        if kind == 'threshold' and payload.get('operator') not in {'<','<=','>','>=','='}:
            errors.append(f'{label}: invalid threshold direction')

def validate_baselines(folder, data, review, errors, blockers, check_file):
    from numeric_contract import decimal_value, normalize_unit, scaled_equal, validate_conversion_contract
    new = tuple(int(x) for x in re.findall(r'\d+', str(review.get('release_version','0')))[:3]) >= (2,8,1)
    rows = read_contract(folder, 'baseline_source_evidence.json', errors)
    exps = {r.get('experiment_id'): r for r in data.get('experiments',[])}
    keys = Counter((r.get('experiment_id'),r.get('field')) for r in rows)
    for r in rows:
        eid, field = r.get('experiment_id'), r.get('field'); label=f'baseline {eid}.{field}'
        if eid not in exps or field not in BASE_FIELDS or keys[(eid,field)] != 1:
            errors.append(f'{label}: unknown/duplicate field binding'); continue
        core = exps[eid]; actual=core.get(field,'')
        for key in ('source_pdf_page','source_locator','source_quote','timing','depth_basis','raw_value','raw_unit','disposition'):
            if not str(r.get(key,'')).strip(): blockers.append(f'{label}: missing {key}')
        check_file(r.get('evidence_image',''),label)
        if r.get('review_status') != 'reviewed' or not r.get('reviewer'):
            blockers.append(f'{label}: source review pending')
        disposition = r.get('disposition')
        if disposition == 'retain_source_only':
            if str(actual).strip(): errors.append(f'{label}: source-only amount cannot fill a fixed-unit concentration')
            if not r.get('reason'): blockers.append(f'{label}: source-only decision needs reason')
        elif disposition == 'core':
            if r.get('timing') != 'before_treatment': blockers.append(f'{label}: baseline timing must be established before core import')
            if not str(actual).strip() or str(r.get('normalized_value','')) != str(actual):
                errors.append(f'{label}: approved baseline value missing/differs from core')
            target = core.get('baseline_soc_unit') if field=='baseline_soc_value' else BASE_UNITS.get(field)
            rawunit = str(r.get('raw_unit',''))
            if field in {'baseline_available_p_value','baseline_available_k_value','baseline_total_n'} and re.search(r'ha|m[−-]?2|m²',rawunit,re.I):
                errors.append(f'{label}: area amount cannot be written as mass concentration; retain source only')
            elif field=='baseline_ph':
                if rawunit != 'dimensionless' or not scaled_equal(r.get('raw_value'),1,actual): errors.append(f'{label}: pH source mismatch')
            elif field=='baseline_soc_value' and normalize_unit(rawunit) in {'%','percent'} and normalize_unit(target) in {'%','percent'}:
                if not scaled_equal(r.get('raw_value'),1,actual): errors.append(f'{label}: SOC source mismatch')
            else:
                issues=validate_conversion_contract(rawunit,target,r.get('conversion_factor'))
                errors.extend(f'{label}: {x}' for x in issues['errors']);blockers.extend(f'{label}: {x}' for x in issues['blockers'])
                if not scaled_equal(r.get('raw_value'),r.get('conversion_factor'),actual): errors.append(f'{label}: baseline numeric conversion mismatch')
            if field=='baseline_soc_value':
                for k in ('depth_top_cm','depth_bottom_cm'):
                    if str(r.get(k,'')) != core.get('baseline_soc_'+k,''): errors.append(f'{label}: SOC depth mismatch')
        else: errors.append(f'{label}: invalid baseline disposition')
    if new:
        for eid,core in exps.items():
            for field in BASE_FIELDS:
                if str(core.get(field,'')).strip() and keys[(eid,field)] != 1:
                    blockers.append(f'baseline {eid}.{field}: source-bound value/unit/timing evidence required; legacy value not approved')
    # Existing auxiliary baselines must be reconciled, never blindly copied.
    path=folder/'context_table_text_values.csv'
    if path.exists():
        try:
            candidates=list(csv.DictReader(path.open(encoding='utf-8-sig',newline='')))
        except (OSError,csv.Error,UnicodeError) as exc:
            errors.append(f'baseline auxiliary: {exc}'); candidates=[]
        aliases={'oc':'baseline_soc_value','soc':'baseline_soc_value','organic carbon':'baseline_soc_value','ph':'baseline_ph'}
        for c in candidates:
            field=aliases.get(c.get('column','').strip().lower())
            if c.get('category') != 'baseline' or not field: continue
            bound=[r for r in rows if r.get('auxiliary_record_id') == c.get('side_id') and r.get('field') == field]
            if len(bound)!=1:
                blockers.append(f"baseline reconciliation {c.get('side_id')}: auxiliary {field} needs explicit experiment/depth/timing disposition")
            elif decimal_value(bound[0].get('raw_value')) != decimal_value(c.get('value_raw')):
                errors.append(f"baseline reconciliation {c.get('side_id')}: auxiliary value differs from bound source evidence")
