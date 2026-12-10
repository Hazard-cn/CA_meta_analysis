"""Read source unit suffixes without accepting ranges or changing meaning."""
import copy
from decimal import Decimal
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from numeric_contract import parse_printed_number, validate_numeric_contract

class UnitSuffixTests(unittest.TestCase):
    def test_exact_declared_source_unit(self):
        for raw, unit, number in [('4.17 kg grain ha-mm-1','kg grain ha-mm-1','4.17'),
                                  ('4.09-g kg-1','g kg-1','4.09'),
                                  ('2986 ± 206ᵃ kg ha-1','kg ha-1','2986')]:
            with self.subTest(raw=raw):
                value=parse_printed_number(raw,unit)
                self.assertEqual(value['status'],'parsed')
                self.assertEqual(value['mean'],Decimal(number))
                self.assertEqual(parse_printed_number(raw)['status'],'unresolved')

    def test_prose_mismatched_units_ranges_and_unknown_locale_remain_pending(self):
        for raw,unit in [('4.17 kg/ha','g/ha'),('4.17 kg grain ha-mm-1','kg ha-mm-1'),
                         ('4-9 g kg-1','g kg-1'),('4,09 g kg-1','g kg-1'),
                         ('4.09 g kg-1 in year 2010','g kg-1'),('5 and 6 kg/ha','kg/ha')]:
            with self.subTest(raw=raw):
                self.assertEqual(parse_printed_number(raw,unit)['status'],'unresolved')

    def test_full_chain_uses_suffix_and_checks_both_scales(self):
        core=dict(arm_observation_id='O1',value_raw='4000 ± 200 kg ha-1',mean_value='4',
                  unit_reported='kg ha-1',unit_standard='t ha-1',unit_conversion_factor='.001',
                  uncertainty_value='.2',uncertainty_type='SD')
        evidence=dict(source_kind='text',value_scale='standard',uncertainty_scale='standard')
        ledger=dict(value_raw=core['value_raw'],value_reported='4000',unit_reported='kg ha-1',approximate='no')
        before=copy.deepcopy((core,evidence,ledger))
        self.assertEqual(validate_numeric_contract(core,evidence,ledger),{'errors':[],'blockers':[]})
        self.assertEqual(before,(core,evidence,ledger))
        core['uncertainty_value']='200'
        self.assertTrue(validate_numeric_contract(core,evidence,ledger)['errors'])

    def test_typo_never_gets_decimal_inserted(self):
        self.assertEqual(parse_printed_number('1135c kg/ha','kg/ha')['mean'],Decimal('1135'))

if __name__=='__main__': unittest.main()
