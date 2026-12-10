import ast
import copy
import csv
import itertools
import json
from pathlib import Path
import tempfile
import unittest

from flag_rules import REGISTRY, FLAGS, validate_codes
from gate import compute_tiers, build_pairs, sd_value, independent_n
from derived_fields import aggregation_level, annotate_aggregation, contrast_route, route_from_states, TILLAGE, RESIDUE, FACTORS
from review_decisions import apply_decisions, review_queue, default_filter, fingerprint
from assemble import scope_guard


class RegistryRefactor(unittest.TestCase):
    def test_all_registry_flags_and_tier_dependencies(self):
        for code, flag in FLAGS.items():
            tiers = compute_tiers([code])
            effect = flag['blocks'] == 'effect'
            self.assertEqual(tiers['mean_tier_pass'], not effect, code)
            self.assertEqual(tiers['n_weighted_tier_pass'], not effect and flag['blocks'] != 'weight_n', code)
            self.assertEqual(tiers['var_weighted_tier_pass'], not effect and flag['blocks'] not in ('weight_n', 'weight_var') and code != 'R06', code)
        for count in range(4):
            for codes in itertools.combinations(('H01', 'W01', 'W03', 'R06', 'R17'), count):
                expected = {tier: all(compute_tiers([code])[tier] for code in codes) for tier in REGISTRY['tiers']}
                self.assertEqual(compute_tiers(codes), expected)
        with self.assertRaises(ValueError): compute_tiers(['NOT_A_CODE'])
        with self.assertRaises(ValueError): validate_codes(['NOT_A_CODE'])

    def test_tiers_read_configuration_not_hardcoded_policy(self):
        registry = copy.deepcopy(REGISTRY)
        registry['tiers']['n_weighted_tier_pass']['blocked_by_codes'] = ['R01']
        self.assertFalse(compute_tiers(['R01'], registry)['n_weighted_tier_pass'])
        registry['tiers']['var_weighted_tier_pass']['blocked_by_codes'] = []
        self.assertTrue(compute_tiers(['R06'], registry)['var_weighted_tier_pass'])

    def test_aggregation_all_factor_subsets_and_input_states(self):
        tokens = sorted(FACTORS)
        sets = [list(itertools.compress(tokens, mask)) for mask in itertools.product((False, True), repeat=len(tokens))]
        for factors, kind, marginal in itertools.product(sets + [None, ['unlisted_factor']],
                ('factorial_cell', 'natural_reference', 'marginal_mean', None, 'unlisted'), (True, False, None)):
            actual = aggregation_level(dict(arm_estimand_type=kind, is_marginal_mean=marginal, marginal_over_factors=factors))
            if kind in (None, 'unlisted') or marginal is None:
                expected = 'unclear'
            elif 'site' in (factors or []) or 'experiment' in (factors or []): expected = 'pooled'
            elif kind == 'marginal_mean': expected = 'marginal'
            elif marginal: expected = 'multi_year_mean'
            else: expected = 'cell'
            self.assertEqual(actual, expected)

    def test_aggregation_warnings_do_not_spread_to_siblings(self):
        arm = dict(arm_estimand_type='factorial_cell', marginal_over_factors=[])
        rows = [dict(is_marginal_mean=value) for value in (False, True, None)]
        for row in rows: annotate_aggregation(row, arm)
        self.assertNotIn('R03', rows[0].get('flag_codes', []))
        self.assertIn('R03', rows[1]['flag_codes'])
        self.assertIn('R17', rows[2]['flag_codes'])
        self.assertNotIn('R03', rows[2]['flag_codes'])

    def test_route_all_component_combinations(self):
        for states in itertools.product(('same', 'differs', 'unknown'), repeat=3):
            named = dict(zip(('tillage', 'residue', 'diversification'), states))
            for t, c in itertools.product(('NT', 'RT', 'CT', 'other', 'unclear', None), repeat=2):
                if states.count('differs') >= 2: expected = 'multi_component'
                elif 'unknown' in states: expected = 'unclear'
                elif states == ('differs', 'same', 'same'):
                    expected = 'tillage_reduction' if t in ('NT', 'RT') and c == 'CT' else 'tillage_other'
                elif states == ('same', 'differs', 'same'): expected = 'residue'
                elif states == ('same', 'same', 'differs'): expected = 'diversification'
                else: expected = 'no_ca_difference'
                self.assertEqual(route_from_states(named, t, c), expected)

    def test_component_lookups_exhaustive(self):
        blank = dict(metadata=dict(tillage_category='NT',residue_management='retained_surface',cover_crop_present='no',rotation_temporal='no',intercrop_present='no'))
        for key, values, mapping in (('tillage_category', list(TILLAGE) + ['unknown', 'unclear', None], TILLAGE),
                                      ('residue_management', list(RESIDUE) + ['not_reported', 'other', None], RESIDUE)):
            for left, right in itertools.product(values, repeat=2):
                a, b = copy.deepcopy(blank), copy.deepcopy(blank)
                a['metadata'][key], b['metadata'][key] = left, right
                _, trace = contrast_route(a, b, {'contrast_type': 'multi_component'})
                expected = 'unknown' if left not in mapping or right not in mapping else 'same' if mapping[left] == mapping[right] else 'differs'
                self.assertEqual(trace['component_states']['tillage' if key == 'tillage_category' else 'residue'], expected)
        fields = ('rotation_temporal', 'cover_crop_present', 'intercrop_present')
        for values in itertools.product(('yes', 'no', None), repeat=6):
            a, b = copy.deepcopy(blank), copy.deepcopy(blank)
            a['metadata'].update(dict(zip(fields, values[:3]))); b['metadata'].update(dict(zip(fields, values[3:])))
            for contrast in ('tillage_only', 'multi_component', None):
                _, trace = contrast_route(a, b, {'contrast_type': contrast})
                known_difference = any(x is not None and y is not None and x != y for x, y in zip(values[:3], values[3:]))
                all_known = all(x is not None for x in values)
                expected = 'differs' if known_difference else 'same' if all_known else 'unknown'
                self.assertEqual(trace['component_states']['diversification'], expected)

    def test_water_scope_normalized_units_and_exact_metric(self):
        for unit in ('mm', 'cm', 'm3/ha'):
            row = scope_guard(dict(outcome_domain='WUE', unit_reported=unit, outcome_metric='another'))
            self.assertIs(row['target_outcome_eligible'], False)
        self.assertIs(scope_guard(dict(outcome_domain='WUE', unit_reported='unlisted', outcome_metric='water_input_total'))['target_outcome_eligible'], False)
        self.assertIsNot(scope_guard(dict(outcome_domain='WUE', unit_reported='kg/ha/mm', outcome_metric='water_input_total_extra')).get('target_outcome_eligible'), False)
        self.assertIsNot(scope_guard(dict(outcome_domain='SWC', unit_reported='mm', outcome_metric='soil_water_storage')).get('target_outcome_eligible'), False)

    def test_existing_non_target_scope_uses_scope_status(self):
        for row in (dict(outcome_domain='Yield', outcome_metric='straw_yield'),
                    dict(outcome_domain='Yield', measurement_basis='economic_price_equivalent'),
                    dict(outcome_domain='NUE', outcome_metric='nitrogen_harvest_index'),
                    dict(outcome_domain='SWC', column_context='Saturated'),
                    dict(outcome_domain='SWC', column_context='Water absorbed')):
            self.assertIs(scope_guard(row)['target_outcome_eligible'], False)

    def fixture(self):
        arms = [dict(arm_id=label, experiment_id='e', tillage_category=category,
                     arm_estimand_type='factorial_cell', marginal_over_factors=[], independent_n=4, n_unit='plots',
                     management=dict(residue_action='retained_surface', cover_crop_present=False))
                for label, category in (('a', 'no_till'), ('b', 'conventional_inversion'))]
        comp = dict(comparison_id='c', experiment_id='e', treatment_arm_id='a', control_arm_id='b', contrast_type='tillage_only')
        for arm in arms:arm['metadata']=dict(tillage_category={'no_till':'NT','conventional_inversion':'CT'}[arm['tillage_category']],residue_management='retained_surface',rotation_temporal='no',cover_crop_present='no',intercrop_present='no')
        inv = dict(paper={'study_design_class': 'field_experiment'}, treatment_arms=arms,
                   experiments=[dict(experiment_id='e', n_scope='independent_units_per_arm')], comparisons=[comp])
        rows = [dict(arm_observation_id=label, paper_id='p', arm_id=label, experiment_id='e',
                     mean_value=mean, mean_status='read', is_change_score=False, is_marginal_mean=False,
                     unit_reported='g/kg', outcome_domain='SOC', outcome_metric='concentration',
                     data_location_type='table', provenance=[{'quote': str(mean), 'quote_match': True}],
                     uncertainty_value=None, uncertainty_type='not_reported', error_status='not_reported')
                for label, mean in (('a', 10), ('b', 8))]
        return inv, rows

    def test_candidate_survives_effect_flag_and_design_quote_does_not_block(self):
        inv, rows = self.fixture()
        pair = build_pairs('p', inv, rows)[0]
        self.assertIn('R02', pair['flag_codes']); self.assertTrue(pair['mean_tier_pass'])
        rows[0]['mean_value'] = 0; rows[0]['provenance'][0]['quote'] = '0'
        pairs = build_pairs('p', inv, rows)
        self.assertEqual(len(pairs), 1); self.assertIn('H03', pairs[0]['flag_codes'])
        self.assertFalse(any(pairs[0][key] for key in REGISTRY['tiers']))
        rows[0]['target_outcome_eligible'] = False
        self.assertEqual(build_pairs('p', inv, rows), [])

    def test_text_does_not_block_or_derive(self):
        inv, rows = self.fixture()
        rows[0]['quality_flags'] = ['ambiguous unreadable shifted unclear unit conflict']
        rows[0]['season_label'] = rows[1]['season_label'] = 'pooled across sites'
        pair = build_pairs('p', inv, rows)[0]
        self.assertTrue(pair['mean_tier_pass']); self.assertEqual(pair['aggregation_level'], 'cell')

    def test_missing_registered_arm_keeps_candidate_with_registry_flags(self):
        inv, rows = self.fixture()
        inv['treatment_arms'] = inv['treatment_arms'][1:]
        pairs = build_pairs('p', inv, rows)
        self.assertEqual(len(pairs), 1)
        self.assertTrue({'H06', 'H11'} <= set(pairs[0]['flag_codes']))
        self.assertFalse(pairs[0]['mean_tier_pass'])

    def test_record_review_exclusion_is_preserved_at_pair_scope(self):
        inv, rows = self.fixture()
        pairs = build_pairs('p', inv, rows)
        with tempfile.TemporaryDirectory() as folder:
            decision = dict(paper_id='p', record_id='a', fingerprint=fingerprint(rows[0],'observation'), flag_codes='W04', decision='excluded', reason='reviewed')
            orphaned = apply_decisions({'p': inv}, rows, pairs, folder, eligibility=[], reviews=[decision])
        self.assertFalse(orphaned)
        self.assertEqual(len(pairs), 1)
        self.assertFalse(default_filter(pairs[0]))

    def test_dispersion_no_lsd_hsd_sed_conversion_and_missing_n(self):
        for kind in ('LSD', 'HSD', 'SED'):
            self.assertEqual(sd_value(dict(uncertainty_type=kind, uncertainty_value=.5, error_status='read'), 4), (None, 'W01'))
        self.assertEqual(sd_value(dict(uncertainty_type='unknown', uncertainty_value=.5, error_status='read'), 4), (None, 'W02'))
        self.assertEqual(sd_value(dict(uncertainty_type='unknown', uncertainty_value=None), 4), (None, 'W04'))
        self.assertEqual(independent_n({}, {}, {'n_scope': 'subsamples_only'}), (None, 'W03'))
        self.assertEqual(independent_n({}, {}, {}), (None, 'R06'))

    def test_decisions_specificity_fingerprint_orphan_and_queue(self):
        inv, rows = self.fixture()
        pair = build_pairs('p', inv, rows)[0]
        decisions = [dict(scope='paper', target_id='p', fingerprint='', decision='exclude'),
                     dict(scope='experiment', target_id='e', fingerprint='', decision='include'),
                     dict(scope='comparison', target_id='c', fingerprint='', decision='secondary')]
        with tempfile.TemporaryDirectory() as folder:
            orphaned = apply_decisions({'p': inv}, rows, [pair], folder, eligibility=decisions, reviews=[])
            self.assertFalse(orphaned); self.assertEqual(pair['eligibility_decision'], 'secondary'); self.assertFalse(default_filter(pair))
            decisions = [dict(scope='experiment', target_id='gone', fingerprint='missing', decision='exclude')]
            orphaned = apply_decisions({'p': inv}, rows, [pair], folder, eligibility=decisions, reviews=[])
            self.assertEqual(orphaned[0]['flag_codes'], ['R18'])
            self.assertEqual(review_queue(orphaned)[0]['flag_codes'], 'R18')
            inv['experiments'][0].update(site_name='site', start_year=2000, design_type='rcbd')
            decisions[0]['fingerprint'] = fingerprint(inv['experiments'][0], 'experiment')
            self.assertFalse(apply_decisions({'p': inv}, rows, [pair], folder, eligibility=decisions, reviews=[]))
            self.assertEqual(pair['eligibility_decision_source']['matched_by'], 'fingerprint')
        queued = review_queue([dict(record_id='r', flag_codes=['H01', 'R17', 'W01'])])
        self.assertEqual([row['flag_codes'] for row in queued], ['H01', 'R17'])

    def test_regex_and_raise_budgets_no_except_pass(self):
        base = Path(__file__).resolve().parent
        with (base.parent/'reports/v5_10_1_patch_20261127/remaining_raise_sites.csv').open(encoding='utf-8-sig',newline='') as stream: baseline=list(csv.DictReader(stream))
        allowed={(r['file'].replace('production_extraction/',''),ast.unparse(ast.parse(r['statement'])).strip()) for r in baseline}
        regex = raises = swallowing = 0
        for path in base.glob('*.py'):
            if path.name.startswith('test_'): continue
            source=path.read_text('utf-8-sig')
            for node in ast.walk(ast.parse(source)):
                regex += isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == 're'
                raises += isinstance(node, ast.Raise)
                if isinstance(node,ast.Raise) and (path.name,ast.unparse(node)) not in allowed:
                    self.assertIn('# raise-class:',source.splitlines()[node.lineno-1],path.name+':'+str(node.lineno))
                    label=source.splitlines()[node.lineno-1].split('# raise-class:')[1].strip()
                    self.assertIn(label,('budget','credentials','input_integrity','config','programming'))
                swallowing += isinstance(node, ast.ExceptHandler) and len(node.body) == 1 and isinstance(node.body[0], ast.Pass)
        self.assertLessEqual(regex, 252)
        self.assertEqual(swallowing, 0)


if __name__ == '__main__': unittest.main()
