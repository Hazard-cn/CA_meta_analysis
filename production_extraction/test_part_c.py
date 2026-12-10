"""Synthetic contract tests for independent Part C checking (no provider calls)."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from part_c_common import (CHECKERS, equivalent, normalized, quote_found, read_json,
                           reconcile, sha256, write_json)
from part_c_check import (answer_agrees, disagreement_stats, escalated_items,
                          lock_checker, read_locked, route_one, sample_accepted,
                          validate_answers, validate_decisions)
from part_c_workbook import build_workbook
from part_c_packet import identifying_context


class PartC(unittest.TestCase):
    def test_identifying_context_uses_only_structured_allowlists(self):
        excluded = dict(evidence_quote='SECRET', provenance={'quote': 'SECRET'},
                        flag_notes='SECRET', diagnosis='SECRET', soc_metric_type='SECRET',
                        carbon_pool='SECRET', carbon_form='SECRET', stock_method='SECRET',
                        bd_basis='SECRET', analysis_method='SECRET')
        inv = {
            'treatment_arms': [dict(arm_id='t', arm_label_reported='Treatment', experiment_id='e1', **excluded),
                               dict(arm_id='c', arm_label_reported='Control', experiment_id='e2', **excluded)],
            'comparisons': [dict(comparison_id='cmp', treatment_arm_id='t', control_arm_id='c', **excluded)],
            'metric_registry': [dict(metric_id='m', outcome_metric='Reported carbon outcome',
                                     soil_depth_top_cm=0, soil_depth_bottom_cm=20, unit_reported='g/kg', **excluded)],
            'site_registry': [dict(site_id='s', site_name='Reported site', arm_ids=['c', 't', 't'], **excluded)],
        }
        self.assertEqual(identifying_context('comparisons', 'cmp', inv),
                         dict(treatment_arm_id='t', treatment_arm_label_reported='Treatment',
                              control_arm_id='c', control_arm_label_reported='Control'))
        self.assertEqual(identifying_context('soc_metrics', 'm', inv),
                         dict(outcome_name_reported='Reported carbon outcome', soil_depth_top_cm=0,
                              soil_depth_bottom_cm=20, unit_reported='g/kg'))
        self.assertEqual(identifying_context('sites', 's', inv),
                         dict(site_name='Reported site', experiment_ids=['e1', 'e2']))

    def test_missing_depth_is_not_inferred_from_metric_prose(self):
        inv = {'treatment_arms': [], 'metric_registry': [
            dict(metric_id='m', outcome_metric='SOC 0-20 cm', unit_reported='g/kg',
                 measurement_basis='0-20 cm', provenance={'soil_depth_top_cm': 0,
                                                          'soil_depth_bottom_cm': 20})]}
        context = identifying_context('soc_metrics', 'm', inv)
        self.assertIsNone(context['soil_depth_top_cm'])
        self.assertIsNone(context['soil_depth_bottom_cm'])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.text = 'The field trial used four independent blocks. Soil bulk density was 1.20 grams per cubic centimetre.'
        (self.root/'page_001.txt').write_text(self.text, encoding='utf-8')
        self.item = {'item_id':'P-I001','paper_id':'P','category':'tier1','entity':'arms',
                     'entity_id':'a','field':'soil_inversion','extracted_value':'no',
                     'value_kind':'token','allowed_values':['yes','no','partial','unclear'],
                     'unit':'','members':[{'entity_id':'a','arm_id':'a','arm_label_reported':'A'}], 'row_ids':['sheet:1']}
        self.packet = {'paper_id':'P','page_count':1,'pages':[{'physical_page':1,'text_file':'page_001.txt'}],
                       'items':[self.item], 'decision_prompts':[{'decision_id':'D'}]}

    def answer(self, status='ok', **extra):
        return dict(item_id=self.item['item_id'],status=status,physical_page=1,
                    location='Methods',quote='four independent blocks.',member_overrides=[],**extra)

    def validated(self, answer=None, checker='gpt'):
        data = {'paper_id':'P','checker':checker,'answers':[answer or self.answer()]}
        return validate_answers(data,self.packet,self.root,checker)['items']['P-I001']

    def routes(self, answers):
        return route_one(self.item,{c:self.validated(a,c) for c,a in zip(CHECKERS,answers)})

    def test_three_ok_accepted(self):
        self.assertEqual(self.routes([self.answer() for _ in CHECKERS])['label'],'model_3of3_unverified')

    def test_two_one_split_routes(self):
        r=self.routes([self.answer(),self.answer(),self.answer('should_be_unclear')])
        self.assertEqual(r['reasons'],['status_split'])

    def test_abstention_routes(self):
        self.assertIn('abstention',self.routes([self.answer(),self.answer(),self.answer('cannot_tell')])['reasons'])

    def test_invalid_quote_routes(self):
        a=self.answer();a['quote']='not a source quote'
        r=self.routes([a,self.answer(),self.answer()])
        self.assertIn('invalid_or_missing_answer',r['reasons'])
        self.assertEqual(a['quote'],'not a source quote')

    def test_identical_unanimous_correction_never_accepted(self):
        r=self.routes([self.answer('wrong',correct_value='yes') for _ in CHECKERS])
        self.assertEqual(r['label'],'to_user')
        self.assertIn('unanimous_correction',r['reasons'])
        self.assertEqual(r['action'],'confirm_correction')

    def test_different_unanimous_corrections(self):
        r=self.routes([self.answer('wrong',correct_value=v) for v in ('yes','partial','yes')])
        self.assertIn('different_corrections',r['reasons'])

    def test_member_override_routes(self):
        a=self.answer();override=self.answer('wrong',correct_value='yes')
        override.pop('item_id');override.pop('member_overrides');override['entity_id']='a'
        a['member_overrides']=[override]
        self.assertTrue(self.validated(a)['valid'])
        self.assertIn('member_override',self.routes([a,self.answer(),self.answer()])['reasons'])

    def test_unknown_and_duplicate_member_invalid(self):
        a=self.answer();override=self.answer();override.pop('item_id');override.pop('member_overrides');override['entity_id']='b'
        a['member_overrides']=[override]
        self.assertFalse(self.validated(a)['valid'])
        override['entity_id']='a';a['member_overrides']=[override,copy.deepcopy(override)]
        self.assertFalse(self.validated(a)['valid'])

    def test_correct_value_if_and_only_if_wrong(self):
        self.assertFalse(self.validated(self.answer('wrong'))['valid'])
        self.assertFalse(self.validated(self.answer('ok',correct_value='yes'))['valid'])
        self.assertFalse(self.validated(self.answer('wrong',correct_value='YES'))['valid'])

    def test_vocab_exact_and_string_normalization(self):
        self.assertFalse(equivalent('NT','nt','token'))
        self.assertTrue(equivalent('FIELD  trial','field trial','string'))
        self.assertTrue(equivalent('of\ufb01ce','office','string'))
        self.assertTrue(equivalent('no\u2011till','No-till','string'))

    def test_numeric_relative_tolerance_and_zero(self):
        self.assertTrue(equivalent(100,100.009,'number'))
        self.assertFalse(equivalent(100,100.02,'number'))
        self.assertTrue(equivalent(0,0,'number'))
        self.assertFalse(equivalent(0,1e-12,'number'))
        self.assertFalse(equivalent(float('nan'),1,'number'))
        self.assertFalse(equivalent(True,1,'number'))

    def test_coordinates_absolute_tolerance_and_precision(self):
        a={'latitude':20,'longitude':-10,'coordinate_precision':'exact'}
        self.assertTrue(equivalent(a,{**a,'latitude':20.001},'coordinates'))
        self.assertFalse(equivalent(a,{**a,'latitude':20.0011},'coordinates'))
        self.assertFalse(equivalent(a,{**a,'coordinate_precision':'approximate'},'coordinates'))
        self.assertFalse(equivalent(a,{**a,'longitude':-10.002},'coordinates'))

    def test_relative_corrections_compared_all_pairs(self):
        self.item.update(value_kind='number',allowed_values=[],extracted_value=100)
        r=self.routes([self.answer('wrong',correct_value=v) for v in (100,100.009,99.991)])
        self.assertIn('different_corrections',r['reasons'])

    def test_quote_normalization_and_word_limit(self):
        self.assertTrue(quote_found('Four independent blocks.','four\n independent   blocks.'))
        self.assertTrue(quote_found('office','of\ufb01ce'))
        self.assertTrue(quote_found('independent','inde-\npendent'))
        self.assertTrue(quote_found('long-term','long-\nterm'))
        self.assertFalse(quote_found('1.2','11.2'))
        a=self.answer();a['quote']=' '.join(['word']*41)
        self.assertIn('quote_over_40_words',self.validated(a)['errors'])

    def test_page_range_and_location(self):
        for p in (0,2,'1',True,None):
            a=self.answer();a['physical_page']=p
            self.assertIn('page_out_of_range_or_missing',self.validated(a)['errors'])
        a=self.answer();a['location']=''
        self.assertFalse(self.validated(a)['valid'])

    def test_missing_duplicate_and_unknown_items(self):
        for answers in ([],[self.answer(),self.answer()],[self.answer(),{**self.answer(),'item_id':'other'}]):
            result=validate_answers({'checker':'gpt','paper_id':'P','answers':answers},self.packet,self.root,'gpt')
            self.assertFalse(result['items']['P-I001']['valid'])

    def test_bad_file_identity_and_status(self):
        result=validate_answers({'checker':'gemini','paper_id':'P','answers':[self.answer()]},self.packet,self.root,'gpt')
        self.assertFalse(result['items']['P-I001']['valid'])
        self.assertFalse(self.validated(self.answer('verified'))['valid'])

    def test_blank_and_unclear_semantics(self):
        a=self.answer('not_in_paper',sections_searched=['Methods'])
        self.item['extracted_value']=''
        self.assertEqual(self.routes([a,a,a])['label'],'model_3of3_unverified')
        self.item['extracted_value']='unclear'
        self.assertEqual(self.routes([a,a,a])['label'],'to_user')
        a=self.answer('should_be_unclear')
        self.assertEqual(self.routes([a,a,a])['label'],'model_3of3_unverified')
        self.item['extracted_value']='no'
        self.assertEqual(self.routes([a,a,a])['label'],'to_user')
        self.assertFalse(self.validated(self.answer('not_in_paper'))['valid'])

    def test_decision_evidence_has_quotes_no_recommendation(self):
        quote={k:v for k,v in self.answer().items() if k in ('physical_page','location','quote')}
        entry={'decision_id':'D','quotes':[quote],'sections_searched':[]}
        data={'checker':'gpt','paper_id':'P','evidence':[entry]}
        self.assertTrue(validate_decisions(data,self.packet,self.root,'gpt')['decisions']['D']['valid'])
        entry['recommendation']='include'
        self.assertFalse(validate_decisions(data,self.packet,self.root,'gpt')['decisions']['D']['valid'])

    def lock_fixture(self):
        write_json(self.root/'PACKET_MANIFEST.json',{'files':{}})
        write_json(self.root/'answers/gpt/P.json',{'x':1})
        with patch('part_c_check.load_packets',return_value=([self.packet],[self.item])):
            lock_checker(self.root,'gpt')

    def test_locker_hash_and_missing_files(self):
        self.lock_fixture()
        locked=read_locked(self.root,'gpt',[self.packet])
        self.assertEqual(locked['answers/gpt/P.json'],{'x':1})
        self.assertIsNone(locked['evidence/gpt/P.json'])

    def test_merge_refuses_unlocked_changed_and_new_files(self):
        with self.assertRaises(ValueError):read_locked(self.root,'gpt',[self.packet])
        self.lock_fixture()
        write_json(self.root/'answers/gpt/P.json',{'x':2})
        with self.assertRaises(ValueError):read_locked(self.root,'gpt',[self.packet])
        write_json(self.root/'answers/gpt/P.json',{'x':1})
        write_json(self.root/'evidence/gpt/P.json',{'x':1})
        with self.assertRaises(ValueError):read_locked(self.root,'gpt',[self.packet])

    def test_locker_refuses_relock_and_packet_change(self):
        self.lock_fixture()
        with patch('part_c_check.load_packets',return_value=([self.packet],[self.item])):
            with self.assertRaises(ValueError):lock_checker(self.root,'gpt')
        write_json(self.root/'PACKET_MANIFEST.json',{'files':{},'changed':True})
        with self.assertRaises(ValueError):read_locked(self.root,'gpt',[self.packet])

    def sample_fixture(self):
        items=[]
        for cat,n in [('tier1',25),('coordinates',6),('bd_values',12),('soc_presence',5),('tier2_sample',9)]:
            for i in range(n):
                items.append({'item_id':cat+str(i),'category':cat,'paper_id':'P'+str(i%10),
                              'field':'f'+str(i%3),'bd_table':'T'+str(i%4)})
        return items,{'items':[{'item_id':i['item_id'],'label':'model_3of3_unverified'} for i in items]}

    def test_sampler_seed_and_stratum_spread(self):
        items,routing=self.sample_fixture()
        a=sample_accepted(items,routing,501)
        self.assertEqual(a,sample_accepted(list(reversed(items)),routing,501))
        self.assertNotEqual(a['item_ids'],sample_accepted(items,routing,502)['item_ids'])
        self.assertEqual(len(a['item_ids']),30)
        self.assertEqual(a['strata'][0]['spread_units_selected'],10)
        self.assertEqual(a['strata'][2]['spread_units_selected'],4)

    def test_sampler_short_strata_all_taken(self):
        items,routing=self.sample_fixture();items=items[:2]
        sample=sample_accepted(items,routing,1)
        self.assertEqual(set(sample['item_ids']),{i['item_id'] for i in items})
        self.assertEqual(sample['strata'][0]['shortfall'],13)
        self.assertTrue(all(s['all_taken'] for s in sample['strata']))

    def test_spot_error_escalates_field_or_bd_table(self):
        items,routing=self.sample_fixture();sample=sample_accepted(items,routing,3)
        bid=next(i for i in items if i['category']=='bd_values' and i['item_id'] in sample['item_ids'])
        self.assertEqual(set(escalated_items(items,routing,[bid['item_id']],sample)),{i['item_id'] for i in items if i.get('bd_table')==bid['bd_table']})
        item=next(i for i in items if i['category']=='tier1' and i['item_id'] in sample['item_ids'])
        self.assertEqual(set(escalated_items(items,routing,[item['item_id']],sample)),{i['item_id'] for i in items if i['field']==item['field']})
        with self.assertRaises(ValueError):escalated_items(items,routing,['unknown'],sample)

    def test_crosswalk_reconciliation_and_rejection(self):
        rows=[{'row_id':'sheet:1','category':'tier1','item_id':'P-I001'}]
        expected={'tier1':1}
        self.assertEqual(reconcile(rows,[self.item],expected,expected)['total_rows'],1)
        for bad in ([rows[0],rows[0]],[{**rows[0],'item_id':''}],[{**rows[0],'row_id':'other'}]):
            with self.assertRaises(ValueError):reconcile(bad,[self.item],expected,expected)
        with self.assertRaises(ValueError):reconcile(rows,[self.item],{'tier1':2},expected)

    def test_disagreement_denominators(self):
        vals={c:{self.item['item_id']:self.validated(self.answer('wrong',correct_value='yes') if c=='claude' else self.answer(),c)} for c in CHECKERS}
        stats=disagreement_stats([self.item],vals)
        self.assertEqual(stats['claude']['valid_peer_comparisons'],2)
        self.assertEqual(stats['claude']['disagreements_with_peers'],2)
        self.assertEqual(stats['gpt']['disagreements_with_peers'],1)

    def test_workbook_round_trip_and_blindness(self):
        from openpyxl import load_workbook
        packet=copy.deepcopy(self.packet)
        second={**copy.deepcopy(self.item),'item_id':'P-I002','field':'=UNTRUSTED()'}
        packet['items'].append(second)
        routed1=self.routes([self.answer('wrong',correct_value='yes') for _ in CHECKERS])
        routed2={**copy.deepcopy(routed1),'item_id':'P-I002','label':'model_3of3_unverified','reasons':[]}
        decisions=[{'decision_id':'D','paper_id':'P','question':'Design?','options':['confirmed','pending']}]
        out=self.root/'human.xlsx'
        build_workbook([packet],{'items':[routed1,routed2]}, {'item_ids':['P-I002']},decisions,out)
        workbook=load_workbook(out)
        self.assertEqual(workbook.sheetnames,['Instructions','P','Decisions'])
        sheet=workbook['P']
        header=next(i for i in range(1,sheet.max_row+1) if sheet.cell(i,1).value=='item_id')
        blind=next(i for i in range(header+1,sheet.max_row+1) if sheet.cell(i,1).value=='P-I002')
        self.assertTrue(all(sheet.cell(blind,c).value is None for c in range(13,sheet.max_column+1)))
        routed=next(i for i in range(header+1,sheet.max_row+1) if sheet.cell(i,1).value=='P-I001')
        self.assertEqual(sheet.cell(routed,14).value,'wrong')
        self.assertEqual(sheet.cell(routed,18).value,'four independent blocks.')
        self.assertTrue(sheet.data_validations.dataValidation)
        sheet.cell(routed,7).value='wrong';sheet.cell(routed,8).value='yes'
        workbook.save(out)
        reopened=load_workbook(out)
        self.assertEqual(reopened['P'].cell(routed,8).value,'yes')
        self.assertTrue(any(c.value=='pending' for row in reopened['Decisions'] for c in row))
        self.assertTrue(all(c.data_type!='f' for ws in reopened for row in ws for c in row))


if __name__=='__main__':
    unittest.main()
