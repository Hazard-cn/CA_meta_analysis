import copy,unittest
from unittest.mock import patch
from registry_scope import validate_metric_depth_coverage,validate_marginal_semantics,depths
from inventory_rules import descriptive_strata,balanced_parentheses

class ScopeContracts(unittest.TestCase):
    def base(self):
        metric=dict(metric_id='stock',outcome_domain='SOC',outcome_metric='soil_organic_carbon_stock',measurement_basis='fixed_depth_stock',unit_reported='Mg C ha-1',depth_scope='depth_independent',depth_intervals_cm=[])
        asset=dict(region_id='table',action='extract_table',target_outcomes=['SOC'])
        table=dict(rows=[dict(role='data',row_index=1,cells=['0-12 cm','Eq. Depth','8'],group_titles=[]),dict(role='data',row_index=2,cells=['0-40 cm','Eq. Depth','16'],group_titles=[])],caption='',column_header_paths=['Depth','Basis','Stock'])
        return dict(metric_registry=[metric],assets=[asset]),dict(assets=[dict(region_id='table')]),table
    def test_depth_independent_quantity_covers_multiple_layers(self):
        inv,b,t=self.base()
        with patch('registry_scope.prepare_table',return_value=t):validate_metric_depth_coverage(inv,b)
        self.assertEqual(len(inv['assets'][0]['metric_depth_coverage_verified']),2)
    def test_explicit_depth_cannot_be_borrowed_for_other_layer(self):
        inv,b,t=self.base();inv['metric_registry'][0].update(depth_scope='explicit_depths',depth_intervals_cm=[dict(top_cm=0,bottom_cm=40)])
        with patch('registry_scope.prepare_table',return_value=t),self.assertRaisesRegex(ValueError,'depth x basis'):validate_metric_depth_coverage(inv,b)
        inv['metric_registry'][0]['depth_intervals_cm'].append(dict(top_cm=0,bottom_cm=12))
        with patch('registry_scope.prepare_table',return_value=t):validate_metric_depth_coverage(inv,b)
    def test_esm_and_fixed_depth_coverage_separate(self):
        inv,b,t=self.base();t['rows'][0]['cells'][1]='Eq. Mass'
        with patch('registry_scope.prepare_table',return_value=t),self.assertRaisesRegex(ValueError,'equivalent_soil_mass'):validate_metric_depth_coverage(inv,b)
        m=copy.deepcopy(inv['metric_registry'][0]);m.update(metric_id='esm',measurement_basis='equivalent_soil_mass');inv['metric_registry'].append(m)
        with patch('registry_scope.prepare_table',return_value=t):validate_metric_depth_coverage(inv,b)
    def test_declared_independent_metric_must_not_have_fixed_depth(self):
        inv,b,t=self.base();inv['metric_registry'][0]['measurement_basis']='fixed 0-40 cm depth'
        with self.assertRaisesRegex(ValueError,'Depth-independent'):validate_metric_depth_coverage(inv,b)
    def test_depth_unit_conversion_for_coverage(self):
        self.assertEqual(depths('0–0.4 m and 0–120 mm'),{(0,40),(0,12)})
    def test_concentration_does_not_trigger_stock_depth_coverage(self):
        inv,b,t=self.base();inv['metric_registry'][0]['unit_reported']='g/kg'
        with patch('registry_scope.prepare_table',return_value=t):validate_metric_depth_coverage(inv,b)
    def arm(self):return dict(arm_id='a',arm_estimand_type='marginal_mean',fixed_factor_dimensions=['tillage_system'],marginal_over_factors=['fertilizer_level'],single_level_no_averaging=False,provenance=[dict(quote='source')])
    def test_marginal_cannot_average_own_factor_alias(self):
        a=self.arm();a['marginal_over_factors']=['tillage']
        with self.assertRaisesRegex(ValueError,'own defining'):validate_marginal_semantics(dict(treatment_arms=[a]))
    def test_valid_marginal_preserves_other_factor_and_syncs_group(self):
        a=self.arm();g=dict(arm_id='a',arm_estimand_type='marginal_mean',marginal_over_factors=['fertilization'])
        validate_marginal_semantics(dict(treatment_arms=[a],assets=[dict(reported_arm_groups=[g])]))
        self.assertEqual(a['marginal_over_factors'],['fertilization']);self.assertEqual(g['marginal_over_factors'],['fertilization'])
    def test_single_level_true_estimand_normalized(self):
        a=self.arm();a.update(single_level_no_averaging=True,marginal_over_factors=[])
        g=dict(arm_id='a',arm_estimand_type='marginal_mean',marginal_over_factors=[])
        validate_marginal_semantics(dict(treatment_arms=[a],assets=[dict(reported_arm_groups=[g])]))
        self.assertEqual(a['arm_estimand_type'],'factorial_cell');self.assertEqual(g['arm_estimand_type'],'factorial_cell')
    def test_unknown_marginal_not_silently_normalized(self):
        a=self.arm();a['marginal_over_factors']=[]
        with self.assertRaisesRegex(ValueError,'scope missing'):validate_marginal_semantics(dict(treatment_arms=[a]))
    def test_natural_reference_cannot_average_factor(self):
        a=self.arm();a['arm_estimand_type']='natural_reference'
        with self.assertRaisesRegex(ValueError,'Non-marginal'):validate_marginal_semantics(dict(treatment_arms=[a]))
    def test_registered_code_parentheses_balanced_without_eating_description(self):
        for raw,expected in [('Continuous crop (Q)','Continuous crop'),('Continuous crop (Q','Continuous crop'),('Rotation (group QX)','Rotation (group)'),('Crop (QX) 0-12 cm','Crop 0-12 cm'),('C concentration (g/kg)','C concentration (g/kg)')]:
            inv=dict(treatment_arms=[dict(arm_label_reported='Q'),dict(arm_label_reported='QX')],stratum_registry=[dict(stratum_label=raw)])
            descriptive_strata(inv);self.assertEqual(inv['stratum_registry'][0]['stratum_label'],expected)
    def test_nested_and_unmatched_parentheses_keep_content(self):
        self.assertEqual(balanced_parentheses('top (nested (soil)) ()'),'top (nested (soil))')
        self.assertEqual(balanced_parentheses('top (soil'),'top soil')
if __name__=='__main__':unittest.main()
