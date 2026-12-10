import ast
import copy
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_registry_refactor as fixtures
from flag_rules import apply_quality_lookup, exact_quality_lookup, unmapped_notes, row_validation_flag
from derived_fields import annotate_aggregation, contrast_route
from gate import build_pairs
from review_decisions import (apply_decisions, default_filter, review_queue, grouped_review_queue,
    expand_queue_decisions, read_csv, write_decision_rows, QUEUE_COLUMNS, RECORD_QUEUE_COLUMNS)
from run_failures import collect_run_failures, failure_status
from assemble import retained_part_rows
from offline_replay import validate_output


class PatchTests(unittest.TestCase):
    def fixture(self):
        return fixtures.RegistryRefactor().fixture()

    def test_replay_cannot_overwrite_frozen_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            source=Path(d)/'frozen'
            for output in (source,source/'child',source.parent):
                with self.assertRaises(ValueError):validate_output(output,[source])
            self.assertIsNone(validate_output(Path(d)/'new_report',[source]))
            self.assertFalse(source.exists())

    def test_h12_uses_structured_errors_not_note(self):
        inv, rows = self.fixture()
        rows[0]['quality_flags'] = ['ambiguous_local_observation_validation']
        self.assertNotIn('H12', build_pairs('p', inv, rows)[0]['flag_codes'])
        rows[0]['local_validation_errors'] = ['mean absent from quoted source']
        pairs = build_pairs('p', inv, rows)
        self.assertEqual(len(pairs), 1)
        self.assertIn('H12', rows[0]['flag_codes'])
        self.assertNotIn('H12', rows[1]['flag_codes'])
        self.assertFalse(pairs[0]['mean_tier_pass'])
        self.assertEqual(rows[0]['mean_value'], 10)

    def test_quarantined_rows_retained_once_with_h12(self):
        row = dict(arm_observation_id='a', mean_value=10, local_validation_errors=['source cell missing'])
        self.assertEqual(retained_part_rows({'observations': [], 'quarantined_observations': [row]}), [row])
        self.assertEqual(retained_part_rows({'observations': [row], 'quarantined_observations': [row]}), [row])
        self.assertIn('H12', row_validation_flag(row)['flag_codes'])

    def test_lookup_maps_only_exact_approved_strings(self):
        lookup = exact_quality_lookup()
        self.assertEqual(sum(bool(v) for v in lookup.values()), 12)
        self.assertEqual(sum(not v for v in lookup.values()), 18)
        row = {'paper_id': 'p', 'arm_observation_id': 'a', 'quality_flags': [
            'treatment_contrast_not_arm_mean', 'asterisk_significance_marker', 'new_note', 'new_note']}
        apply_quality_lookup(row)
        self.assertEqual(row['flag_codes'], ['H08'])
        self.assertEqual(row['unmapped_quality_notes'], ['new_note'])
        self.assertEqual(unmapped_notes([row])[0]['rows'], 1)
        other = {'quality_flags': ['prefix_treatment_contrast_not_arm_mean']}
        apply_quality_lookup(other)
        self.assertFalse(other.get('flag_codes'))

    def test_lookup_rejects_unregistered_code(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'lookup.csv'
            p.write_text('quality_flag,flag_codes\nexample,H99\n', encoding='utf8')
            with self.assertRaises(ValueError): exact_quality_lookup(p)

    def test_all_exception_handlers_have_valid_tags(self):
        base = Path(__file__).resolve().parent
        counts = {}
        for path in base.glob('*.py'):
            if path.name.startswith('test_'): continue
            source = path.read_text(encoding='utf-8-sig'); lines = source.splitlines()
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, ast.ExceptHandler): continue
                line = lines[node.lineno - 1]
                self.assertIn('# except-class: ', line, str(path) + ':' + str(node.lineno))
                label = line.split('# except-class: ')[1].strip()
                self.assertIn(label, ('technical', 'row_flag', 'probe', 'reraise'))
                self.assertFalse(len(node.body) == 1 and isinstance(node.body[0], ast.Pass))
                counts[label] = counts.get(label, 0) + 1
        self.assertEqual(set(counts), {'technical', 'row_flag', 'probe', 'reraise'})

    def test_terminal_failures_keep_partial_rows_and_skip_row_issues(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / 'papers' / 'p'; folder.mkdir(parents=True)
            (folder / 'text_done.json').write_text(json.dumps({'errors': [
                {'source': 'table1', 'error': 'timeout', 'error_type': 'TimeoutError'},
                {'source': 'table2', 'row_validation_errors': ['bad cell']},
                {'source': 'table3', 'unresolved_items': ['unknown unit']}
                , {'stage': 'reading_coverage', 'error': ['overlapping points']}
                , {'stage': 'offline_cache', 'error': {'rejected': 'ambiguous mapping'}}
            ]}))
            failures = collect_run_failures(d, [{'paper_id': 'p'}])
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0]['exception_type'], 'TimeoutError')
            self.assertEqual(failure_status([{'mean_value': 10}], failures), 'partial')
            self.assertEqual(failure_status([], failures), 'failed')
            self.assertEqual(failure_status([], []), 'complete')

    def test_grouping_sources_pages_and_fingerprints(self):
        records = [dict(paper_id='p', record_id=str(i), arm_observation_id=str(i), table_figure_id='Table 1',
                        mean_value=i, flag_codes=['H12'], provenance=[{'physical_page': i + 1}]) for i in range(2)]
        rows = review_queue(records); groups = grouped_review_queue(rows)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['n_records'], 2)
        self.assertEqual(groups[0]['source_pdf_pages'], '1|2')
        self.assertTrue(all(r['fingerprint'] and r['group_id'] == groups[0]['group_id'] for r in rows))

    def test_group_decisions_expand_and_are_idempotent(self):
        records = [dict(paper_id='p', arm_observation_id=str(i), mean_value=i, table_figure_id='T', flag_codes=['R04']) for i in range(2)]
        rows = review_queue(records); groups = grouped_review_queue(rows)
        groups[0].update(decision='exclude_all', reviewer='fixture', decision_date='2026-11-27')
        with tempfile.TemporaryDirectory() as d:
            delivery = Path(d) / 'delivery'; delivery.mkdir()
            folder = Path(d) / 'decisions'
            write_decision_rows(delivery / 'review_queue.csv', groups, QUEUE_COLUMNS)
            write_decision_rows(delivery / 'review_queue_records.csv', rows, RECORD_QUEUE_COLUMNS)
            expand_queue_decisions(delivery, folder); expand_queue_decisions(delivery, folder)
            decisions = read_csv(folder / 'record_decisions.csv')
            self.assertEqual(len(decisions), 2)
            self.assertTrue(all(r['decision'] == 'excluded' and r['fingerprint'] for r in decisions))
            groups[0]['decision'] = 'per_record'
            rows[0]['decision'] = 'confirmed'
            write_decision_rows(delivery / 'review_queue.csv', groups, QUEUE_COLUMNS)
            write_decision_rows(delivery / 'review_queue_records.csv', rows, RECORD_QUEUE_COLUMNS)
            expand_queue_decisions(delivery, folder)
            self.assertEqual(read_csv(folder / 'record_decisions.csv')[0]['decision'], 'confirmed')

    def test_eligibility_group_uses_scoped_decision_and_orphan_cannot_be_silenced(self):
        record = dict(paper_id='p', record_id='e', scope='experiment', source_id='e', fingerprint='site|2000|rcbd', flag_codes=['R13'])
        rows=review_queue([record]);groups=grouped_review_queue(rows);groups[0]['decision']='exclude_all'
        with tempfile.TemporaryDirectory() as d:
            delivery=Path(d)/'delivery';delivery.mkdir();folder=Path(d)/'decisions'
            write_decision_rows(delivery/'review_queue.csv',groups,QUEUE_COLUMNS)
            write_decision_rows(delivery/'review_queue_records.csv',rows,RECORD_QUEUE_COLUMNS)
            expand_queue_decisions(delivery,folder)
            result=read_csv(folder/'eligibility_decisions.csv')
            self.assertEqual(result[0]['scope'],'experiment');self.assertEqual(result[0]['target_id'],'e');self.assertEqual(result[0]['decision'],'exclude')
            record['flag_codes']=['R18'];rows=review_queue([record]);groups=grouped_review_queue(rows);groups[0]['decision']='accept_all'
            write_decision_rows(delivery/'review_queue.csv',groups,QUEUE_COLUMNS)
            write_decision_rows(delivery/'review_queue_records.csv',rows,RECORD_QUEUE_COLUMNS)
            with self.assertRaises(ValueError):expand_queue_decisions(delivery,folder)

    def test_runner_failure_without_any_assembled_rows_is_exported(self):
        import assemble
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);folder=root/'papers'/'p';folder.mkdir(parents=True)
            (root/'wave_manifest.json').write_text(json.dumps({'papers':[{'paper_id':'p','production_id':'P'}]}))
            (folder/'runner_error.json').write_text(json.dumps({'stage':'text','error':'timeout','error_type':'TimeoutError'}))
            with patch.object(assemble,'OUT',root),patch.object(assemble,'DEST',root/'delivery'),patch.object(assemble,'PRODUCTION',root/'store'),patch.object(assemble,'apply_decisions',return_value=[]),patch.object(assemble,'expand_queue_decisions'),patch.object(assemble,'Budget') as budget:
                budget.return_value.totals.return_value={}
                stats,_=assemble.aggregate()
            self.assertEqual(stats[0]['status'],'failed')
            self.assertEqual(len(read_csv(root/'delivery/run_failures.csv')),1)

    def test_r13_once_per_target_pending_pairs_and_resolution(self):
        inv, rows = self.fixture(); pairs = build_pairs('p', inv, rows)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'eligibility_review.csv'
            p.write_text('scope,target_id,fingerprint,reason\nexperiment,e,,review\n', encoding='utf8')
            requests = []
            self.assertFalse(apply_decisions({'p': inv}, rows, pairs, d, eligibility=[], reviews=[], requests_out=requests))
            self.assertEqual(len(requests), 1)
            self.assertEqual(pairs[0]['eligibility_decision'], 'pending')
            self.assertNotIn('R13', pairs[0]['flag_codes'])
            self.assertEqual(grouped_review_queue(review_queue(requests))[0]['source_id'], 'e')
            requests = []
            apply_decisions({'p': inv}, rows, pairs, d, eligibility=[dict(scope='experiment', target_id='e', decision='include')], reviews=[], requests_out=requests)
            self.assertFalse(requests)
            self.assertEqual(pairs[0]['eligibility_decision'], 'include')

    def test_schema_pending_only_for_absent_schema_inputs(self):
        a = dict(tillage_category='no_till', residue_management='retained_surface', cover_crop_present=False)
        b = dict(tillage_category='conventional_inversion', residue_management='retained_surface', cover_crop_present=False)
        route, trace = contrast_route(a, b, {'contrast_type': 'multi_component'})
        self.assertEqual(route, 'unclear'); self.assertTrue(trace['schema_pending'])
        self.assertFalse(review_queue([dict(flag_codes=['R17'], flag_reasons={'R17': ['schema_pending']})]))
        for bad in ({'residue_management': 'not_reported'}, {'cover_crop_present': None}, {'rotation_temporal': 'unclear'}):
            _, trace = contrast_route({**a, **bad}, b, {'contrast_type': 'multi_component'})
            self.assertFalse(trace['schema_pending'])
        self.assertTrue(review_queue([dict(flag_codes=['R17'], flag_reasons={'R17': ['schema_pending', 'aggregation unresolved']})]))

    def pair(self, level, year='2000', season='', **updates):
        return dict(paper_id='p', experiment_id='e', outcome_metric='SOC', crop='maize',
                    soil_depth_top_cm=0, soil_depth_bottom_cm=20, year=year, season=season,
                    aggregation_level=level, mean_tier_pass=True, flag_codes=[],
                    contrast_route_inputs={'treatment': {'tillage_category': 'no_till'}, 'control': {'tillage_category': 'conventional_inversion'}}, **updates)

    def test_default_filter_hierarchy_period_and_keys(self):
        cell = self.pair('cell'); marginal = self.pair('marginal'); multi = self.pair('multi_year_mean')
        self.assertTrue(default_filter(cell, [cell, marginal, multi]))
        self.assertFalse(default_filter(marginal, [cell, marginal, multi]))
        self.assertFalse(default_filter(multi, [cell, marginal, multi]))
        self.assertTrue(default_filter(marginal, [marginal]))
        self.assertTrue(default_filter(multi, [multi]))
        self.assertFalse(default_filter(multi, [self.pair('marginal', year='1990'), multi]))
        self.assertTrue(default_filter(marginal, [self.pair('cell', year='1990'), marginal]))
        self.assertFalse(default_filter(self.pair('marginal', year=''), [cell]))
        self.assertFalse(default_filter(self.pair('marginal', year='', season='wet'), [self.pair('cell', year='1990', season='wet')]))
        self.assertTrue(default_filter(self.pair('marginal', season='dry'), [self.pair('cell', season='wet')]))
        for key, value in [('experiment_id', 'e2'), ('outcome_metric', 'stock'), ('crop', 'wheat'), ('soil_depth_bottom_cm', 30)]:
            other = {**cell, key: value}
            self.assertTrue(default_filter(marginal, [other]))
        self.assertTrue(default_filter(marginal, [{**cell, 'mean_tier_pass': False}]))
        for level in ('pooled', 'unclear'): self.assertFalse(default_filter(self.pair(level)))

    def test_unlisted_aggregation_tokens_audited_without_forcing_unclear(self):
        row = {'is_marginal_mean': True}
        annotate_aggregation(row, {'arm_estimand_type': 'marginal_mean', 'marginal_over_factors': ['unknown_token']})
        self.assertEqual(row['aggregation_level'], 'marginal')
        self.assertEqual(row['aggregation_inputs']['unlisted_tokens'], ['unknown_token'])
        self.assertNotIn('R17', row['flag_codes'])
        annotate_aggregation(row, {'arm_estimand_type': 'marginal_mean', 'marginal_over_factors': ['unknown_token', 'site']})
        self.assertEqual(row['aggregation_level'], 'pooled')

    def test_residue_tillage_only_assumption_is_explicit_and_narrow(self):
        a = dict(tillage_category='no_till', residue_management='not_reported')
        b = dict(tillage_category='conventional_inversion', residue_management='not_reported')
        route, trace = contrast_route(a, b, {'contrast_type': 'tillage_only'})
        self.assertEqual(route, 'tillage_reduction')
        self.assertEqual(trace['residue_basis'], 'not_reported_both_arms')
        for comparison, residue in [('multi_component', 'not_reported'), ('tillage_only', None), ('tillage_only', 'other')]:
            route, trace = contrast_route(a, {**b, 'residue_management': residue}, {'contrast_type': comparison})
            self.assertEqual(route, 'unclear'); self.assertEqual(trace['residue_basis'], '')

    def test_two_experiment_decision_scope_and_unknown_id(self):
        inv, rows = self.fixture(); first = build_pairs('p', inv, rows)[0]
        inv['experiments'].append(dict(experiment_id='other'))
        pairs = [first, {**copy.deepcopy(first), 'experiment_id': 'other', 'pair_id': 'second'}]
        self.assertTrue(all(default_filter(p, pairs) for p in pairs))
        with tempfile.TemporaryDirectory() as d:
            apply_decisions({'p': inv}, rows, pairs, d, eligibility=[dict(scope='experiment', target_id='e', decision='exclude')], reviews=[])
            self.assertEqual([default_filter(p, pairs) for p in pairs], [False, True])
            orphaned = apply_decisions({'p': inv}, rows, pairs, d, eligibility=[dict(scope='experiment', target_id='missing', fingerprint='', decision='exclude')], reviews=[])
            self.assertEqual(orphaned[0]['flag_codes'], ['R18'])

    def test_user_resolved_specific_include_overrides_paper_exclude(self):
        inv, rows = self.fixture(); pairs = build_pairs('p', inv, rows)
        with tempfile.TemporaryDirectory() as d:
            apply_decisions({'p': inv}, rows, pairs, d, eligibility=[dict(scope='paper', target_id='p', decision='exclude'),
                dict(scope='experiment', target_id='e', decision='include')], reviews=[])
        self.assertTrue(default_filter(pairs[0], pairs))

    def test_review_exclusion_survives_confirmation_of_another_flag(self):
        inv, rows = self.fixture(); pairs = build_pairs('p', inv, rows)
        reviews = [dict(paper_id='p', record_id='a', flag_codes='R04', decision='excluded'),
                   dict(paper_id='p', record_id='a', flag_codes='R05', decision='confirmed')]
        with tempfile.TemporaryDirectory() as d:
            apply_decisions({'p': inv}, rows, pairs, d, eligibility=[], reviews=reviews)
        self.assertFalse(default_filter(pairs[0], pairs))


if __name__ == '__main__': unittest.main()
