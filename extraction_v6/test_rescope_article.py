"""Offline RESCOPE1 scope and scoring regressions; no API/provider calls."""
import copy
import unittest

from .rescope_article import (Catalog, classify, in_scope, label_states, label_key,
                             norm, residue, summarize, FOUR)
from .test_score2 import reference, candidate
from .score_dev30 import score_pairs


def fixture(t='NT', c='CT', tr='retained_surface', cr='incorporated', trot='yes', crot='yes',
            balanced='yes', common=True, extra_t=None, extra_c=None):
    arms = []
    for aid, label, till, res, rot, extra in [('a', 'NT', t, tr, trot, extra_t), ('b', 'CT', c, cr, crot, extra_c)]:
        arms.append({'arm_id': aid, 'arm_label_reported': label, 'experiment_id': 'trial',
                     'metadata': {'tillage_category': till, 'residue_management': res,
                                  'rotation_temporal': rot, **(extra or {})},
                     'management': {'crop_sequence': ['maize']}})
    inv = {'paper': {'study_design_class': 'field_experiment'}, 'treatment_arms': arms,
           'experiments': [{'experiment_id': 'trial', 'crop_sequence': ['maize']}],
           'comparisons': [{'comparison_id': 'ab', 'experiment_id': 'trial',
                            'treatment_arm_id': 'a', 'control_arm_id': 'b',
                            'contrast_type': 'tillage_only', 'common_management_explicitly_reported': common,
                            'metadata': {'cointerventions_balanced': balanced, 'other_differences': []}}]}
    return Catalog({('v5_11', 'TEST'): inv}, [])


def pair(**kw):
    return dict({'paper_id': 'TEST', 'outcome': 'grain yield', 'crop': 'maize',
                 'treatment_label': 'NT', 'control_label': 'CT'}, **kw)


class ScopeTests(unittest.TestCase):
    def test_zero_and_false_are_not_missing_strings(self):
        self.assertEqual(norm(0), '0')
        self.assertEqual(norm(False), 'false')

    def test_retained_and_incorporated_share_retention_status(self):
        self.assertEqual(residue('retained_surface'), residue('incorporated'))
        self.assertEqual(classify(pair(), fixture())['class'], 'in_strict')

    def test_broad_joint_residue_only_with_common_other_management(self):
        row = classify(pair(), fixture(cr='removed', balanced='no'))
        self.assertEqual(row['class'], 'in_broad_joint')
        self.assertFalse(in_scope(row, 'strict'))
        self.assertTrue(in_scope(row, 'broad'))

    def test_broad_joint_rotation(self):
        self.assertEqual(classify(pair(), fixture(crot='no', balanced='no'))['class'], 'in_broad_joint')

    def test_same_tillage_residue_contrast(self):
        self.assertEqual(classify(pair(), fixture(c='NT', cr='removed'))['class'], 'out_same_tillage')

    def test_nt_rt_excluded(self):
        self.assertEqual(classify(pair(), fixture(c='RT'))['class'], 'out_nt_vs_rt')

    def test_reversed_tillage_not_flipped(self):
        self.assertEqual(classify(pair(), fixture(t='CT', c='NT'))['class'], 'unclear')

    def test_pretreatment_excluded(self):
        self.assertEqual(classify(pair(timepoint='pre-tillage split'), fixture())['class'], 'out_pretreatment')

    def test_change_from_baseline_is_not_itself_pretreatment(self):
        self.assertNotEqual(classify(pair(outcome='SOC stock change', measurement_basis='change from baseline'), fixture())['class'], 'out_pretreatment')
        self.assertNotEqual(classify(pair(outcome='SOC stock change', year_or_season='2005 baseline to year 4'), fixture())['class'], 'out_pretreatment')

    def test_non_cropped_reference(self):
        self.assertEqual(classify(pair(control_label='Adjacent native grassland steady-state reference'), fixture())['class'], 'out_reference_or_crop')

    def test_non_target_crop(self):
        self.assertEqual(classify(pair(crop='cotton'), fixture())['class'], 'out_reference_or_crop')
        self.assertEqual(classify(pair(crop='potato'), fixture())['class'], 'out_reference_or_crop')

    def test_scientific_target_crop_name(self):
        self.assertEqual(classify(pair(crop='Zea mays'), fixture())['class'], 'in_strict')

    def test_non_field_study(self):
        self.assertEqual(classify(pair(study_design_class='pot_experiment'), fixture())['class'], 'out_reference_or_crop')

    def test_soc_fractions_and_bound_c_excluded(self):
        for outcome in ('SOC stock: clay fraction', 'bound organic carbon'):
            with self.subTest(outcome=outcome):
                self.assertEqual(classify(pair(outcome=outcome), fixture())['class'], 'out_outcome')
        self.assertEqual(classify(pair(outcome='SOC stock: clay fraction', carbon_pool='bulk_soil'), fixture())['class'], 'out_outcome')

    def test_same_tillage_marginals_excluded(self):
        cat = fixture(t='unclear', c='unclear')
        for arm in cat.inventories['v5_11', 'TEST']['treatment_arms']:
            arm['marginal_over_factors'] = ['tillage']
        self.assertEqual(classify(pair(), cat)['class'], 'out_same_tillage')

    def test_water_exclusions(self):
        for outcome in ('WFPS', 'soil water depletion'):
            self.assertEqual(classify(pair(outcome=outcome), fixture())['class'], 'out_outcome')

    def test_cost_mbc_co2_nue_wue_runoff_are_targets(self):
        for outcome in ('total cost', 'microbial biomass carbon', 'CO2 flux rate', 'nitrogen use efficiency', 'water use efficiency', 'runoff depth'):
            with self.subTest(outcome=outcome):
                self.assertEqual(classify(pair(outcome=outcome), fixture())['class'], 'in_strict')

    def test_missing_component_status_is_not_equality(self):
        self.assertEqual(classify(pair(), fixture(tr='not_reported', cr='not_reported', balanced='unclear'))['class'], 'unclear')

    def test_explicit_balance_can_certify_shared_unspecified_status(self):
        self.assertEqual(classify(pair(), fixture(tr='not_reported', cr='not_reported'))['class'], 'in_strict')

    def test_other_management_changes_not_broad_rr_cr(self):
        self.assertEqual(classify(pair(), fixture(cr='removed', balanced='no',
                         extra_t={'annual_mineral_n_kg_ha': 120}, extra_c={'annual_mineral_n_kg_ha': 0}))['class'], 'unclear')

    def test_explicit_balance_cannot_override_known_weed_difference(self):
        self.assertEqual(classify(pair(), fixture(extra_t={'weed_control_method': 'herbicide'},
                                                  extra_c={'weed_control_method': 'mechanical'}))['class'], 'unclear')

    def test_structured_tillage_beats_ambiguous_abbreviation(self):
        row = classify(pair(treatment_label='CT'), fixture(t='RT'))
        self.assertEqual(row['class'], 'out_same_tillage')
        p = pair(treatment_label='CT', treatment_arm_id='a', control_arm_id='b')
        self.assertEqual(classify(p, fixture(t='RT'))['class'], 'in_strict')

    def test_generic_dictionary_signs_and_rotation(self):
        self.assertEqual(label_states('Rot, ZT, K'), {'tillage': 'NT', 'residue': 'retained', 'rotation': 'yes'})
        self.assertEqual(label_states('Mono, CT, R'), {'tillage': 'CT', 'residue': 'removed', 'rotation': 'no'})
        self.assertEqual(label_states('MT -R')['residue'], 'removed')
        self.assertEqual(label_states('NT +R')['residue'], 'retained')
        self.assertIsNone(label_states('NF')['tillage'])
        self.assertIsNone(label_states('CT-r')['residue'])
        self.assertEqual(label_states('CT-R')['residue'], 'removed')

    def test_chisel_plough_is_reduced_not_conventional(self):
        self.assertEqual(label_states('Chisel plough')['tillage'], 'RT')

    def test_redundant_labels_link_without_generated_id_sharing(self):
        self.assertEqual(label_key('No-tillage (NT)'), label_key('NT'))
        catalog = fixture()
        x = copy.deepcopy(catalog.inventories['v5_11', 'TEST'])
        for a in x['treatment_arms']: a['arm_id'] = 'v6_' + a['arm_id']
        x['comparisons'] = []
        catalog.inventories['v6', 'TEST'] = x
        self.assertEqual(classify(pair(treatment_label='No-tillage (NT)'), catalog, 'v6')['class'], 'in_strict')

    def test_resolved_tier1_overrides_inventory_and_labels(self):
        catalog = fixture()
        log = {'kind': 'metadata', 'paper_id': 'TEST', 'entity': 'treatment_arms', 'field': 'tillage_category',
               'member_id': 'a', 'members': ['a'], 'item_id': 'tier', 'label': 'rule_resolved',
               'resolution': {'value': 'CT'}}
        catalog = Catalog(catalog.inventories, [log])
        self.assertEqual(classify(pair(), catalog)['class'], 'out_same_tillage')

    def test_tier1_member_resolution_does_not_leak_to_other_group_member(self):
        catalog = fixture()
        log = {'kind': 'metadata', 'paper_id': 'TEST', 'entity': 'treatment_arms', 'field': 'tillage_category',
               'member_id': 'a', 'members': ['a', 'b'], 'item_id': 'tier', 'label': 'rule_resolved',
               'resolution': {'value': 'RT'}}
        catalog = Catalog(catalog.inventories, [log])
        self.assertEqual(classify(pair(), catalog)['class'], 'in_strict')

    def test_crossed_factorial_requires_explicit_shared_background(self):
        bg = {'annual_mineral_n_kg_ha': 120, 'irrigation_regime': 'rainfed', 'weed_control_method': 'herbicide'}
        catalog = fixture(cr='removed', balanced='no', extra_t=bg, extra_c=bg)
        catalog.inventories['v5_11', 'TEST']['comparisons'] = []
        self.assertEqual(classify(pair(), catalog)['class'], 'in_broad_joint')
        del catalog.inventories['v5_11', 'TEST']['treatment_arms'][1]['metadata']['irrigation_regime']
        self.assertEqual(classify(pair(), catalog)['class'], 'unclear')


class ScopeScoringTests(unittest.TestCase):
    def score(self, pp, rr, co=None, ro=None, scope='strict'):
        c = co or {p['pair_id']: {'class': 'in_strict', 'outcome_group': 'grain_yield'} for p in pp}
        r = ro or {x['id']: {'class': 'in_strict', 'outcome_group': 'grain_yield'} for x in rr}
        return summarize(score_pairs(pp, rr), pp, rr, r, c, {}, scope)

    def test_sd_errors_do_not_affect_means_and_n(self):
        r = reference(); p = candidate(r, treatment_sd_standard=999)
        s = self.score([p], [r])
        self.assertEqual(s['matched_means_n']['numerator'], 4)
        self.assertEqual(s['matched_means_n']['denominator'], 4)
        self.assertEqual(s['delta_lnRR']['numerator'], 1)

    def test_wrong_n_does_not_change_lnrr(self):
        r = reference(); p = candidate(r, treatment_n=4)
        s = self.score([p], [r])
        self.assertEqual(s['matched_n']['numerator'], 1)
        self.assertEqual(s['matched_n']['denominator'], 2)
        self.assertEqual(s['delta_lnRR']['numerator'], 1)

    def test_positive_means_and_unit_normalization_required(self):
        r = reference(); p = candidate(r, treatment_mean_standard=6, control_mean_standard=5, unit_standard='t/ha')
        self.assertEqual(self.score([p], [r])['delta_lnRR']['numerator'], 1)
        p['treatment_mean_standard'] = 0
        s = self.score([p], [r])
        self.assertEqual(s['delta_lnRR']['denominator'], 0)
        self.assertEqual(s['delta_lnRR']['not_assessed'], 1)

    def test_unmatched_in_scope_candidate_is_unknown_with_bounds(self):
        r = reference(); p = candidate(r, year_or_season='2099')
        s = self.score([p], [r])
        self.assertEqual(s['precision']['not_assessed'], 1)
        self.assertEqual((s['precision']['lower'], s['precision']['upper']), (0, 1))

    def test_unclear_scope_counts_in_no_denominator(self):
        r = reference(); p = candidate(r)
        co = {p['pair_id']: {'class': 'unclear', 'outcome_group': 'grain_yield'}}
        ro = {r['id']: {'class': 'unclear', 'outcome_group': 'grain_yield'}}
        s = self.score([p], [r], co, ro)
        self.assertEqual(s['recall']['denominator'], 0)
        self.assertEqual(s['precision']['denominator'], 0)
        self.assertEqual(s['precision']['not_assessed'], 0)

    def test_out_of_scope_candidates_not_errors(self):
        r = reference(); p = candidate(r)
        co = {p['pair_id']: {'class': 'out_same_tillage', 'outcome_group': 'grain_yield'}}
        s = self.score([p], [r], co)
        self.assertEqual(s['out_of_scope_candidates'], 1)
        self.assertEqual(s['precision']['denominator'], 0)
        self.assertEqual(s['recall']['numerator'], 0)

    def test_removing_competitor_does_not_create_unique_match(self):
        r = reference(); r2 = reference('r2'); p = candidate(r)
        ro = {'ref': {'class': 'in_strict', 'outcome_group': 'grain_yield'},
              'r2': {'class': 'out_same_tillage', 'outcome_group': 'grain_yield'}}
        s = self.score([p], [r, r2], ro=ro)
        self.assertEqual(s['recall']['numerator'], 0)

    def test_single_checker_scalars_remain_unknown_in_primary(self):
        r = reference(values_label='single_checker_unverified'); p = candidate(r)
        s = self.score([p], [r])
        self.assertEqual(s['matched_means_n']['not_assessed'], 4)
        self.assertEqual(s['matched_means_n_all_resolved']['numerator'], 4)
        self.assertEqual(s['delta_lnRR']['numerator'], 1)

    def test_both_missing_n_not_numeric_success(self):
        r = reference(); r['values']['treatment_n'] = None; r['values']['control_n'] = None
        p = candidate(r); s = self.score([p], [r])
        self.assertEqual(s['matched_n']['both_missing'], 2)
        self.assertEqual(s['matched_n']['denominator'], 0)
        self.assertEqual(s['matched_pair_four_fields']['not_assessed'], 1)


if __name__ == '__main__':
    unittest.main()
