"""Coding Manual sections 3 and 8: enumerated structured inputs only."""
from flag_rules import emit

TILLAGE = {'no_till': 'NT', 'reduced_noninversion': 'RT',
           'conventional_inversion': 'CT', 'NT': 'NT', 'RT': 'RT', 'CT': 'CT',
           'other': 'other'}
RESIDUE = {'retained_surface': 'retained', 'incorporated': 'retained', 'mixed': 'retained',
           'stubble_only': 'partial', 'grazed': 'partial',
           'removed': 'removed', 'burned': 'removed', 'none': 'removed'}
BOOL = {True: True, False: False, 'yes': True, 'no': False}
FACTORS = frozenset(('tillage', 'residue', 'crop_rotation', 'establishment_method',
                     'n_rate', 'irrigation', 'season', 'year', 'site', 'experiment'))


def aggregation_level(inputs):
    kind, marginal = inputs.get('arm_estimand_type'), inputs.get('is_marginal_mean')
    over = inputs.get('marginal_over_factors')
    if kind not in ('factorial_cell', 'natural_reference', 'marginal_mean') or type(marginal) is not bool:
        return 'unclear'
    if not isinstance(over, list) or any(token not in FACTORS for token in over):
        return 'unclear'
    if set(over) & {'site', 'experiment'}:
        return 'pooled'
    if kind == 'marginal_mean':
        return 'marginal'
    return 'multi_year_mean' if marginal else 'cell'


def annotate_aggregation(row, arm):
    inputs = {key: row[key] if key in row else arm.get(key)
              for key in ('arm_estimand_type', 'is_marginal_mean', 'marginal_over_factors')}
    row['aggregation_inputs'] = inputs
    row['aggregation_level'] = aggregation_level(inputs)
    if row['aggregation_level'] == 'unclear':
        emit(row, 'R17', 'aggregation_level: missing or unlisted structured input')
    elif row['aggregation_level'] != 'cell':
        emit(row, 'R03', 'aggregation_level=' + row['aggregation_level'])
    return row


def arm_inputs(arm):
    management = arm.get('management') or {}
    return {'tillage_category': arm.get('tillage_category'),
            'residue_management': arm.get('residue_management', management.get('residue_management', management.get('residue_action'))),
            **{key: arm.get(key, management.get(key))
               for key in ('rotation_temporal', 'cover_crop_present', 'intercrop_present')}}


def component_state(a, b):
    return 'unknown' if a is None or b is None else 'same' if a == b else 'differs'


def contrast_route(treatment, control, comparison):
    a, b = arm_inputs(treatment), arm_inputs(control)
    states = {'tillage': component_state(TILLAGE.get(a['tillage_category']), TILLAGE.get(b['tillage_category'])),
              'residue': component_state(RESIDUE.get(a['residue_management']), RESIDUE.get(b['residue_management']))}
    div = [component_state(BOOL.get(a[key]), BOOL.get(b[key]))
           for key in ('rotation_temporal', 'cover_crop_present', 'intercrop_present')]
    if 'differs' in div:
        states['diversification'] = 'differs'
    elif all(value == 'same' for value in div):
        states['diversification'] = 'same'
    elif comparison.get('contrast_type') == 'tillage_only' and all(
            a[key] is None and b[key] is None for key in ('rotation_temporal', 'intercrop_present')):
        # v5.9: cover-crop differences still take precedence; the two new
        # diversification fields are absent from both arms.
        states['diversification'] = 'same'
    else:
        states['diversification'] = 'unknown'
    route = route_from_states(states, a['tillage_category'], b['tillage_category'])
    return route, {'treatment': a, 'control': b, 'contrast_type': comparison.get('contrast_type'), 'component_states': states}


def route_from_states(states, treatment, control):
    differences = [key for key, value in states.items() if value == 'differs']
    if len(differences) >= 2:
        return 'multi_component'
    if 'unknown' in states.values():
        return 'unclear'
    if differences == ['tillage']:
        return 'tillage_reduction' if is_tillage_reduction(treatment, control) else 'tillage_other'
    return {'residue': 'residue', 'diversification': 'diversification'}.get(
        differences[0] if differences else '', 'no_ca_difference')


def is_tillage_reduction(treatment, control):
    return TILLAGE.get(treatment) in ('NT', 'RT') and TILLAGE.get(control) == 'CT'
