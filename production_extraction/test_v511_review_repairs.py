"""Regressions for cached assembly, figure identity and technical stop delivery."""
import copy
import csv
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import assemble
from gate import build_pairs
from metadata_bd import failure
from review_decisions import apply_decisions, fingerprint
import test_registry_refactor


class ReviewRepairs(unittest.TestCase):
    def fixture(self, root):
        inv, rows = test_registry_refactor.RegistryRefactor().fixture()
        inv.update(admission_confirmed=True, admission_reason='', assets=[], site_registry=[],
                   stratum_registry=[], metric_registry=[], measurement_basis_rules=[])
        paper = dict(paper_id='p', production_id='FIXTURE', title='Fixture', sample_design='field_experiment')
        folder = root / 'papers' / 'p'
        (folder / 'text_parts').mkdir(parents=True)
        documents = {'source_bundle': dict(pdf_sha256='hash', assets=[], sources=[]),
                     'text_done': dict(status='complete', seconds=0, errors=[]), 'inventory': inv}
        for name, value in documents.items():
            (folder / (name + '.json')).write_text(json.dumps(value), encoding='utf8')
        (folder / 'text_parts/table.json').write_text(json.dumps({'observations': rows}), encoding='utf8')
        (root / 'wave_manifest.json').write_text(json.dumps({'papers': [paper]}), encoding='utf8')
        return paper, folder

    def isolate_assembly(self, root):
        stack = ExitStack()
        for key, value in (('OUT', root), ('DEST', root / 'delivery'), ('PRODUCTION', root / 'store')):
            stack.enter_context(patch.object(assemble, key, value))
        stack.enter_context(patch.dict(os.environ, {'CA_PRODUCTION_RUN': str(root)}))
        budget = stack.enter_context(patch.object(assemble, 'Budget'))
        budget.return_value.records.return_value = []
        budget.return_value.totals.return_value = {}
        stack.enter_context(patch.object(assemble, 'bind_provenance'))
        stack.enter_context(patch.object(assemble, 'integrate_metadata'))
        stack.enter_context(patch.object(assemble, 'completeness_warnings', return_value=[]))
        stack.enter_context(patch.object(assemble, 'safe_normalize', side_effect=lambda row, inv: row))
        return stack

    def test_aggregate_then_cache_only_reassembly_is_repeatable(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paper, folder = self.fixture(root)
            with self.isolate_assembly(root):
                assemble.assemble_one(paper)
                assemble.aggregate(decisions_folder=root / 'decisions')
                before = json.loads((folder / 'pairs.json').read_text('utf8'))
                persisted = json.loads((folder / 'inventory.json').read_text('utf8'))
                self.assertTrue(all(r['paper_id'] == 'p' for r in persisted['treatment_arms']))
                assemble.assemble_one(paper)
                assemble.aggregate(decisions_folder=root / 'decisions')
                after = json.loads((folder / 'pairs.json').read_text('utf8'))
            self.assertEqual(before, after)
            core = json.loads((folder / 'core_tables.json').read_text('utf8'))
            self.assertTrue(all(r['paper_id'] == 'p' for name in ('experiments', 'treatment_arms', 'comparisons') for r in core[name]))

    def test_figure_point_changes_invalidate_observation_verification(self):
        original = dict(paper_id='p', arm_observation_id='o', mean_value=0.247, unit_reported='kg/kg',
                        source_panel_id='panel_a', source_panel_pairing_key='figure:panel_a',
                        timepoint_within_year='48 days', flag_codes=['H01'])
        decision = dict(paper_id='p', record_id='o', fingerprint=fingerprint(original, 'observation'),
                        flag_codes='H01', decision='verified')
        for field, value in (('timepoint_within_year', '62 days'), ('source_panel_id', 'panel_b'),
                             ('source_panel_pairing_key', 'figure:panel_b')):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as d:
                changed = copy.deepcopy(original)
                changed[field] = value
                apply_decisions({}, [changed], [], d, eligibility=[], reviews=[decision])
                self.assertNotEqual(decision['fingerprint'], changed['fingerprint'])
                self.assertTrue({'H01', 'R18'} <= set(changed['flag_codes']))
                self.assertNotIn('H01', changed['resolved_flags'])

    def test_pair_fingerprint_binds_both_figure_sources_and_timepoint(self):
        inv, rows = test_registry_refactor.RegistryRefactor().fixture()
        for row in rows:
            row.update(source_panel_id='panel_a', source_panel_pairing_key='figure:panel_a',
                       timepoint_within_year='48 days')
        original = build_pairs('p', copy.deepcopy(inv), copy.deepcopy(rows))[0]
        for field, value in (('timepoint_within_year', '62 days'), ('source_panel_id', 'panel_b'),
                             ('source_panel_pairing_key', 'figure:panel_b')):
            with self.subTest(field=field):
                changed_rows = copy.deepcopy(rows)
                for row in changed_rows:
                    row[field] = value
                changed = build_pairs('p', copy.deepcopy(inv), changed_rows)[0]
                for side in ('treatment', 'control'):
                    self.assertEqual(changed[side + '_source_cell'].get(field), value)
                self.assertNotEqual(fingerprint(original, 'pair'), fingerprint(changed, 'pair'))
        changed = copy.deepcopy(original)
        changed['control_source_cell']['source_panel_id'] = 'different_control_panel'
        self.assertNotEqual(fingerprint(original, 'pair'), fingerprint(changed, 'pair'))

    def test_structured_budget_stop_reaches_delivery_and_marks_partial(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            paper, folder = self.fixture(root)
            stop = failure('p', 'metadata_bd', 'p', 'BudgetStop', 'Per-paper cost cap')
            (folder / 'runner_error.json').write_text(json.dumps(stop), encoding='utf8')
            with self.isolate_assembly(root):
                assemble.assemble_one(paper)
                stats, pairs = assemble.aggregate(decisions_folder=root / 'decisions')
            with (root / 'delivery/run_failures.csv').open(encoding='utf-8-sig') as stream:
                failures = list(csv.DictReader(stream))
            self.assertEqual(failures, [stop])
            self.assertEqual(stats[0]['status'], 'partial')
            self.assertTrue(pairs)
            core = json.loads((folder / 'core_tables.json').read_text('utf8'))
            self.assertTrue(core['observations'])
            self.assertEqual(json.loads((folder / 'production_done.json').read_text('utf8'))['status'], 'partial')

    def category_point(self):
        return dict(paper_id='p', arm_observation_id='point_a', mean_value=4.3,
                    source_panel_id='panel_a', source_panel_pairing_key='figure:panel_a',
                    stratum_id='stratum_a', stratum_label_reported='size=small',
                    stratum_dimensions={'size': 'small'}, x_label='small',
                    row_context='series A', column_context='small', visual_locator='small, series A',
                    flag_codes=['H01'])

    def category_mutations(self):
        return (('stratum_id', 'stratum_b'), ('stratum_label_reported', 'size=large'),
                ('stratum_dimensions', {'size': 'large'}), ('x_label', 'large'),
                ('row_context', 'series B'), ('column_context', 'large'), ('visual_locator', 'large, series A'))

    def test_same_panel_category_changes_stale_record_decisions(self):
        original = self.category_point()
        for field, value in self.category_mutations():
            for action in ('verified', 'confirmed', 'excluded'):
                with self.subTest(field=field, action=action), tempfile.TemporaryDirectory() as d:
                    changed = copy.deepcopy(original)
                    changed[field] = value
                    decision = dict(paper_id='p', record_id='point_a', fingerprint=fingerprint(original, 'observation'),
                                    flag_codes='H01', decision=action)
                    apply_decisions({}, [changed], [], d, eligibility=[], reviews=[decision])
                    self.assertTrue({'H01', 'R18'} <= set(changed['flag_codes']))
                    self.assertNotIn('H01', changed['resolved_flags'])
                    self.assertEqual(changed['flag_reasons']['R18'], ['stale_decision'])

    def test_verification_never_transfers_to_different_category_sibling(self):
        original = self.category_point()
        decision = dict(paper_id='p', record_id='point_a', fingerprint=fingerprint(original, 'observation'),
                        flag_codes='H01', decision='verified')
        sibling = copy.deepcopy(original)
        sibling['arm_observation_id'] = 'point_b'
        sibling.update(dict(self.category_mutations()))
        with tempfile.TemporaryDirectory() as d:
            orphans = apply_decisions({}, [sibling], [], d, eligibility=[], reviews=[decision])
            self.assertIn('H01', sibling['flag_codes'])
            self.assertNotIn('H01', sibling['resolved_flags'])
            self.assertTrue(any(r.get('source_id') == 'point_a' and 'R18' in r['flag_codes'] for r in orphans))
        renamed = copy.deepcopy(original)
        renamed['arm_observation_id'] = 'renamed_same_point'
        with tempfile.TemporaryDirectory() as d:
            apply_decisions({}, [renamed], [], d, eligibility=[], reviews=[decision])
            self.assertIn('H01', renamed['resolved_flags'])
            self.assertEqual(renamed['review_decision_source']['matched_by'], 'fingerprint')

    def test_pair_verification_binds_each_within_panel_category(self):
        inv, rows = test_registry_refactor.RegistryRefactor().fixture()
        source = self.category_point()
        fields = [k for k, _ in self.category_mutations()]
        for row in rows:
            row.update({k: copy.deepcopy(source[k]) for k in fields})
        original = build_pairs('p', copy.deepcopy(inv), copy.deepcopy(rows))[0]
        original.update(flag_codes=['H01'], own_flag_codes=['H01'])
        decision = dict(paper_id='p', record_id=original['pair_id'], fingerprint=fingerprint(original, 'pair'),
                        flag_codes='H01', decision='verified')
        for side in ('treatment', 'control'):
            for field, value in self.category_mutations():
                with self.subTest(side=side, field=field), tempfile.TemporaryDirectory() as d:
                    self.assertEqual(original[side + '_source_cell'].get(field), source[field])
                    changed = copy.deepcopy(original)
                    changed[side + '_source_cell'][field] = value
                    apply_decisions({}, [], [changed], d, eligibility=[], reviews=[decision])
                    self.assertTrue({'H01', 'R18'} <= set(changed['flag_codes']))
                    self.assertNotIn('H01', changed['resolved_flags'])


if __name__ == '__main__':
    unittest.main()
