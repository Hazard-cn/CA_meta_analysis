import os, uuid, re
from pathlib import Path
from .common import packed, read
from .semantics import normalize_unit
import csv
def csv_write(path, rows, fields=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or list(dict.fromkeys((k for r in rows for k in r)))
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with temporary.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: packed(v) if isinstance(v, (dict, list)) else v for k, v in r.items()})
    os.replace(temporary, path)

def scope_guard(row):
    config = Path(__file__).resolve().parent / 'config/water_input_metrics.json'
    metrics = read(config) if config.exists() else []
    if row.get('outcome_domain') == 'WUE' and (normalize_unit(row.get('unit_reported')) in ('mm', 'cm', 'm3/ha') or row.get('outcome_metric') in metrics):
        row.update(target_outcome_eligible=False, non_target_exclusion_reason='water_input_not_efficiency')
    text = ' '.join((str(row.get(k, '')) for k in ('outcome_name_reported', 'outcome_metric', 'measurement_basis', 'crop_name'))).casefold()
    if row['outcome_domain'] == 'Yield' and any((x in text for x in ('silage', 'straw', 'whole plant', 'biomass yield', 'forage'))):
        row.setdefault('quality_flags', []).append('ambiguous_target_yield_non_grain_or_seed')
    if row['outcome_domain'] == 'Yield' and row.get('measurement_basis') in ('economic_price_equivalent', 'relative_change_percent'):
        row['target_outcome_eligible'] = False
        row['non_target_exclusion_reason'] = 'non_absolute_grain_yield'
        row.setdefault('quality_flags', []).append('ambiguous_target_yield_non_absolute_grain')
    if row['outcome_domain'] == 'SWC':
        local = ' '.join((str(row.get(k, '')) for k in ('column_context', 'outcome_name_reported', 'timepoint_within_year'))).lower()
        if re.search('\\bsaturated\\b|at saturation|saturated[ _-]+water', local):
            row['measurement_scope'] = 'saturation_reference_condition'
            row.setdefault('quality_flags', []).append('ambiguous_reference_condition_not_field_water_mean')
        if re.search('water[ _-]+absorb|absorbed[ _-]+water', local):
            row['measurement_scope'] = 'water_absorption_change_or_process'
            row.setdefault('quality_flags', []).append('ambiguous_water_absorption_not_absolute_soil_water_mean')
    excluded_metrics = {('Yield', 'straw_yield'): 'non_grain_yield', ('NUE', 'nitrogen_harvest_index'): 'nitrogen_harvest_index_not_NUE'}
    reason = excluded_metrics.get((row.get('outcome_domain'), row.get('outcome_metric')))
    if row.get('measurement_scope') in ('saturation_reference_condition', 'water_absorption_change_or_process'):
        reason = row['measurement_scope']
    if reason:
        row.update(target_outcome_eligible=False, non_target_exclusion_reason=reason)
    return row
