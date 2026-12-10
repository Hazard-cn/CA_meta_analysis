import io
import random
import socket
import unittest
import uuid
from contextlib import ExitStack, nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from figure_run.budget import Budget, read_totals
from figure_run.common import DRY, read, sha256, write, parse_time
from figure_run.launch import main as launch_main, self_check
from figure_run.mock import FAKE_KEY
from figure_run.prepare import base_policy, continuation_fields, prepare
from figure_run.report import generate


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        self.root = DRY / 'tests' / (self._testMethodName + '_' + uuid.uuid4().hex[:8])
        self.root.mkdir(parents=True)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden')))

        def test_only(path):
            target = Path(path).resolve()
            if not target.is_relative_to(self.root.resolve()):
                raise AssertionError('Write outside this test root: ' + str(target))
            return target
        self.stack.enter_context(patch('figure_run.common.allowed', side_effect=test_only))

    def fixture(self):
        source, run, reports = (self.root / name for name in ('source', 'fake_live', 'staged'))
        pdf = self.root / 'input.pdf'
        pdf.write_bytes(b'Offline existence-only PDF fixture; never rendered')
        records = [{'paper_id': f'P{i:04}', 'production_id': f'CA{i:06}', 'pdf_path': str(pdf),
                    'pdf_sha256': sha256(pdf), 'input_pages': 1, 'cohort': 'main',
                    'decision': {'study_design_class': 'observational_survey' if i < 134 else 'field_experiment'}}
                   for i in range(1874)]
        prior = [r['paper_id'] for r in records[:6] + records[134:228]]
        completed = [r['paper_id'] for r in records[228:248]]
        failed = [r['paper_id'] for r in records[248:258]]
        registry = source / 'data/curated/production_1874_20261124/pool_registry.json'
        write(registry, records)
        write(source / 'reports/production_wave01_20261124/progress.json', {'papers': prior})
        write(source / 'reports/v6_dev30_pilot_20261130/run_policy.json', {'allowed_paper_ids': completed + failed})
        write(source / 'reports/v6_dev30_pilot_20261130/run_result.json', {'completed': completed, 'failures': failed})
        queue = [{k: r[k] for k in ('paper_id', 'production_id', 'pdf_path', 'pdf_sha256', 'input_pages')} for r in records[258:]]
        random.Random(20261201).shuffle(queue)
        write(run / 'queue.json', queue)
        for name, value in (('ORIGINAL', source), ('RUN', run), ('ROOT', self.root), ('REPORTS', reports),
                            ('EXPECTED_QUEUE_SHA256', sha256(run / 'queue.json'))):
            self.stack.enter_context(patch('figure_run.prepare.' + name, value))
        live = {**base_policy(), 'queue_sha256': sha256(run / 'queue.json'), 'registry_sha256': sha256(registry),
                'queue_size': 1616, 'prepared_at': 'old', 'code_sha256': {},
                'segment_counts': {'excluded_survey': 134, 'deferred_prior_wave01': 94,
                                   'deferred_prior_dev30_completed': 20, 'excluded_dev30_unfinished_user_instruction': 10,
                                   'main_queue': 1616}}
        write(run / 'run_policy.json', live)
        return run, reports, live

    def test_stage_continuation_exact_cap_read_only_and_only_allowed_differences(self):
        run, reports, live = self.fixture()
        budget = Budget(run)
        for key, maximum in (('old', 100), ('sent', 2), ('unknown', 1), ('reserved', 3)):
            budget.reserve(key, 'P1', 'x', 1, maximum)
            if key in ('old', 'sent', 'unknown'):
                budget.authorize_dispatch(key)
            if key == 'old':
                budget.settle(key, 91.57425975, {})
            elif key == 'unknown':
                budget.settle(key, None, {})
        before = {str(p.relative_to(run)): p.read_bytes() for p in run.rglob('*') if p.is_file()}
        with patch('figure_run.budget.Budget', side_effect=AssertionError('Do not instantiate a live ledger')):
            staged = prepare(stage_only=True, continuation='cont1')
        self.assertEqual(before, {str(p.relative_to(run)): p.read_bytes() for p in run.rglob('*') if p.is_file()})
        self.assertEqual(staged['ledger_committed_before_continuation_usd'], 97.57425975)
        self.assertEqual(staged['total_cap_usd'], 112.12425975)
        changes = {k for k in staged.keys() | live.keys() if staged.get(k) != live.get(k)}
        self.assertEqual(changes, set(continuation_fields(97.57425975)) | {'prepared_at'})
        self.assertEqual({p.name for p in reports.iterdir()}, {'RUN_POLICY.json', 'RUN_POLICY.sha256', 'STAGED_LIVE_RUN_POLICY.json'})
        self.assertEqual((reports / 'RUN_POLICY.json').read_bytes(), (reports / 'STAGED_LIVE_RUN_POLICY.json').read_bytes())
        self.assertEqual((reports / 'RUN_POLICY.sha256').read_text().strip(), sha256(reports / 'RUN_POLICY.json'))
        with self.assertRaisesRegex(ValueError, 'requires --stage-only'):
            prepare(continuation='cont1')
        write(run / 'run_policy.json', staged)
        with self.assertRaisesRegex(ValueError, 'already installed'):
            prepare(stage_only=True, continuation='cont1')

    def test_continuation_self_check_preserves_frozen_contract(self):
        run, reports, live = self.fixture()
        Budget(run)
        staged = prepare(stage_only=True, continuation='cont1')
        write(run / 'run_policy.json', staged)
        checked = self_check(run, sha256(run / 'run_policy.json'), resume=True,
                             clock=lambda: parse_time('2026-12-01T12:00:00Z'), verify_code=False)
        self.assertEqual(checked, staged)
        with self.assertRaisesRegex(ValueError, 'requires --resume'):
            self_check(run, sha256(run / 'run_policy.json'), verify_code=False)
        staged['extract_page_dpi'] = 199
        write(run / 'run_policy.json', staged)
        with self.assertRaisesRegex(ValueError, 'extract_page_dpi'):
            self_check(run, sha256(run / 'run_policy.json'), resume=True, verify_code=False)

    def test_launcher_authorizes_only_continuation_amount_or_original_total(self):
        self.stack.enter_context(patch('figure_run.launch.RUN', self.root))
        self.stack.enter_context(patch('figure_run.launch.run_lock', return_value=nullcontext()))
        self.stack.enter_context(patch('figure_run.launch.generate', return_value={}))
        self.stack.enter_context(patch('sys.stdin.isatty', return_value=True))
        for continuation, amount, accepted in ((True, '14.55', True), (True, '107', False),
                                               (True, '112.12', False), (False, '107', True)):
            with self.subTest(continuation=continuation, amount=amount):
                policy = base_policy()
                if continuation:
                    policy.update(continuation_fields(97.57425975))
                output = io.StringIO()

                def prompt(_):
                    self.assertIn('accepted authorization USD ' + str(policy.get('continuation_new_spend_cap_usd', 107.0)), output.getvalue())
                    self.assertIn('resulting ledger cap USD ' + str(policy['total_cap_usd']), output.getvalue())
                    return FAKE_KEY
                with patch('figure_run.launch.self_check', return_value=policy), redirect_stdout(output), \
                     patch('getpass.getpass', side_effect=prompt) as key_prompt, \
                     patch('figure_run.launch.execute', return_value=0) as execute:
                    rc = launch_main(['--policy-sha256', 'mock', '--execute', '--resume', '--authorize-total-usd', amount])
                self.assertEqual(rc, 0 if accepted else 2)
                self.assertEqual(key_prompt.call_count, int(accepted))
                self.assertEqual(execute.call_count, int(accepted))

    def test_report_filters_new_spend_by_started_time_and_keeps_categories(self):
        policy = {**base_policy(), **continuation_fields(6), 'prepared_at': '2026-12-01T11:42:00Z',
                  'segment_counts': {}, 'mock_only': True}
        write(self.root / 'run_policy.json', policy)
        write(self.root / 'queue.json', [])
        budget = Budget(self.root)
        for key, maximum, cost, started in (
            ('old', 4, 1, '2026-12-01T11:00:00Z'),
            ('equal', 2, 2, '2026-12-01T11:42:00Z'),
            ('new', 3, 3, '2026-12-01T12:00:00Z'),
            ('unknown', 4, None, '2026-12-01T12:01:00Z'),
            ('reserved', 5, None, '2026-12-01T12:02:00Z'),
        ):
            budget.reserve(key, 'P1', 'x', 1, maximum)
            if key != 'reserved':
                budget.settle(key, cost, {})
            with budget.connect() as db:
                db.execute('UPDATE calls SET started=? WHERE key=?', (started, key))
        before = sha256(budget.path)
        progress = generate(self.root, copy_to_worktree=False)
        self.assertEqual(before, sha256(budget.path))
        self.assertEqual(progress['spend']['committed_usd'], 15)
        c = progress['continuation']
        self.assertEqual((c['new_commitments_usd'], c['new_measured_spend_usd'],
                          c['new_uncertain_at_max_usd'], c['new_outstanding_reservations_usd']), (9, 3, 4, 5))
        self.assertIn('--authorize-total-usd 14.55', progress['resume_command'])
        self.assertIn('Continuation: cont1_20261201', (self.root / 'REPORT.md').read_text())


if __name__ == '__main__':
    unittest.main(verbosity=2)
