import copy
import json
import os
import random
import socket
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
import fitz
import httpx
import jsonschema
from openai import APIStatusError
from figure_run.budget import Budget, GateStop, StopController, maximum_cost, read_totals
from figure_run.common import DRY, FLAGS, read, sha256, write, parse_time
from figure_run.launch import preflight, execute, self_check, main as launch_main
from figure_run.mock import FAKE_KEY, FakeClock, MockService, inventory, extraction, raw_response, panel_inventory
from figure_run.packet import build_packet, figure_images
from figure_run.pipeline import extract_figure, freeze_inventory, load_inventory, paper_pipeline, pending_queue
from figure_run.prepare import base_policy, prepare
from figure_run.schema import EXTRACTION, INVENTORY, validate, validate_inventory, valid_extraction_panels
from figure_run.transport import Transport, make_client, classify_error, HARD_STOP_CODES
from figure_run.report import generate

class RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.network_guard = patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden in offline tests'))
        cls.network_guard.start()

    @classmethod
    def tearDownClass(cls):
        cls.network_guard.stop()

    def setUp(self):
        self.root = DRY / 'tests' / (self._testMethodName + '_' + uuid.uuid4().hex[:8])
        self.root.mkdir(parents=True)
        self.clock = FakeClock()
        self.policy = base_policy()
        self.controller = StopController(self.root, self.policy, self.clock.now, self.clock.sleep, self.clock.monotonic)
        self.budget = Budget(self.root)
        self.transports = []

    def tearDown(self):
        for t in self.transports:
            t.close()
        for path in self.root.rglob('*'):
            if path.is_file():
                self.assertNotIn(FAKE_KEY.encode(), path.read_bytes(), str(path))

    def transport(self, service=None):
        service = service or MockService()
        t = Transport(FAKE_KEY, self.budget, self.controller, self.policy, http_transport=service.transport())
        self.transports.append(t)
        return t, service

    def call(self, t, phase='extract:FMOCK1'):
        return t.call('P1', self.root / 'papers/P1', phase, 'mock instructions',
                      json.dumps({'requested_panels': ['a', 'b'], 'frozen_figure': {'figure_key': 'FMOCK1'}}),
                      [], EXTRACTION, 16000, 'medium')

    def paper(self, caption=False, mismatch=False):
        pdf = self.root / 'input.pdf'
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), 'Methods\nA long synthetic native text for an offline pipeline test. No actual study data.')
        if caption:
            page.insert_text((72, 140), 'Fig. 1 Synthetic offline caption')
            page.draw_rect(fitz.Rect(72, 170, 350, 400))
        doc.save(pdf)
        doc.close()
        return {'paper_id': 'P1', 'production_id': 'CA000001', 'pdf_path': str(pdf),
                'pdf_sha256': '0' * 64 if mismatch else sha256(pdf), 'input_pages': 1}

    def test_cap_boundary_and_precise_settlement(self):
        self.budget.reserve('a', 'p', 'x', 1, 106.9)
        self.budget.reserve('b', 'p', 'x', 1, .1)
        self.assertEqual(self.budget.totals()['committed_usd'], 107)
        with self.assertRaises(GateStop):
            self.budget.reserve('c', 'p', 'x', 1, .000000001)
        self.budget.settle('b', 0, {'audit': 'not_sent'})
        self.budget.reserve('c', 'p', 'x', 1, .1)

    def test_atomic_reservations_16_threads(self):
        barrier = threading.Barrier(16)
        def reserve(i):
            barrier.wait()
            try:
                self.budget.reserve(str(i), 'p', 'x', 1, 10)
                return True
            except GateStop:
                return False
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(reserve, range(16)))
        self.assertEqual(sum(results), 10)
        self.assertEqual(self.budget.totals()['committed_usd'], 100)

    def test_deadline_admission_and_dispatch(self):
        self.clock.at = parse_time(self.policy['paper_admission_deadline'])
        with self.assertRaisesRegex(GateStop, 'deadline'):
            self.controller.check('paper', self.budget)
        self.controller.check('request')
        self.clock.at = parse_time(self.policy['request_dispatch_deadline'])
        with self.assertRaisesRegex(GateStop, 'deadline'):
            self.controller.check('request')

    def test_admission_minimum_two_dollars(self):
        self.budget.reserve('a', 'p', 'x', 1, 105.000000001)
        with self.assertRaisesRegex(GateStop, 'budget'):
            self.controller.check('paper', self.budget)

    def test_stop_file_blocks_admission_and_dispatch(self):
        (self.root / 'STOP_NEW_REQUESTS').write_text('test', encoding='utf-8')
        for kind in ('paper', 'request'):
            with self.assertRaises(GateStop):
                self.controller.check(kind, self.budget)
        t, service = self.transport()
        with self.assertRaises(GateStop):
            self.call(t)
        self.assertEqual(service.counts + service.generations, 0)

    def test_stop_and_deadline_rechecked_after_token_count(self):
        import httpx
        for mode in ('stop', 'deadline'):
            with self.subTest(mode=mode):
                root = self.root / mode
                clock = FakeClock()
                controller = StopController(root, self.policy, clock.now, clock.sleep, clock.monotonic)
                budget, service = Budget(root), MockService()
                def handler(request):
                    response = service.handle(request)
                    if request.url.path.endswith('/responses/input_tokens'):
                        if mode == 'stop':
                            controller.stop('test_after_count')
                        else:
                            clock.at = parse_time(self.policy['request_dispatch_deadline'])
                    return response
                t = Transport(FAKE_KEY, budget, controller, self.policy, http_transport=httpx.MockTransport(handler))
                self.transports.append(t)
                with self.assertRaises(GateStop):
                    self.call(t)
                self.assertEqual(service.counts, 1)
                self.assertEqual(service.generations, 0)
                self.assertEqual(budget.totals()['committed_usd'], 0)

    def test_hard_stop_all_required_provider_errors(self):
        for i, error in enumerate([(401, 'invalid_api_key'), (403, 'permission_denied'), (402, 'payment_required'),
                                    (429, 'insufficient_quota'), (404, 'model_not_found'), (400, 'expired_key')]):
            with self.subTest(error=error):
                root = self.root / str(i)
                controller = StopController(root, self.policy, self.clock.now, self.clock.sleep, self.clock.monotonic)
                budget = Budget(root)
                service = MockService(script=[error])
                t = Transport(FAKE_KEY, budget, controller, self.policy, http_transport=service.transport())
                self.transports.append(t)
                with self.assertRaises(GateStop):
                    self.call(t)
                count = service.generations
                with self.assertRaises(GateStop):
                    self.call(t)
                self.assertEqual(service.generations, count)
                self.assertTrue((root / 'hard_stop.json').exists())
                self.assertEqual(budget.records()[0]['state'], 'unknown')

    def test_429_zero_settlement_retry_and_global_pause(self):
        t, service = self.transport(MockService(script=[(429, 'rate_limit_exceeded')]))
        result = self.call(t)
        self.assertEqual(result.status, 'ok')
        rows = self.budget.records()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['cost_nano'], 0)
        self.assertIn('rate_limited_not_processed', rows[0]['audit'])
        self.assertGreaterEqual(self.clock.elapsed, 5)
        self.assertEqual(service.counts, 2)
        self.assertEqual(service.generations, 2)

    def test_rate_limit_max_four_attempts(self):
        t, service = self.transport(MockService(script=[(429, 'rate_limit_exceeded')] * 5))
        result = self.call(t)
        self.assertEqual(result.status, 'failed')
        self.assertEqual(service.generations, 4)
        self.assertEqual(self.budget.totals()['committed_usd'], 0)

    def test_connection_errors_remain_unknown_at_maximum(self):
        t, service = self.transport(MockService(script=['connection', 'connection']))
        result = self.call(t)
        self.assertEqual(result.status, 'failed')
        self.assertEqual(service.generations, 2)
        self.assertTrue(all(r['state'] == 'unknown' for r in self.budget.records()))
        self.assertAlmostEqual(self.budget.totals()['uncertain_at_max_usd'], 2 * maximum_cost(1000, 16000))

    def test_5xx_one_retry_and_missing_usage_unknown(self):
        t, service = self.transport(MockService(script=[(503, 'server_error'), raw_response(extraction(), usage=False)]))
        result = self.call(t)
        self.assertEqual(result.status, 'failed')
        self.assertEqual(service.generations, 2)
        self.assertEqual(self.budget.totals()['uncertain_attempts'], 2)

    def test_five_400_global_stop(self):
        t, service = self.transport(MockService(script=[(400, 'bad_request')] * 6))
        for n in range(5):
            self.assertEqual(self.call(t, 'extract:' + str(n)).status, 'failed')
        self.assertTrue(self.controller.event.is_set())
        with self.assertRaises(GateStop):
            self.call(t)
        self.assertEqual(service.generations, 5)

    def test_bad_request_counter_survives_resume(self):
        for _ in range(4):
            self.controller.bad_request()
        again = StopController(self.root, self.policy, self.clock.now, self.clock.sleep, self.clock.monotonic)
        self.assertEqual(again.bad_requests, 4)
        again.bad_request()
        self.assertTrue(again.event.is_set())

    def test_budget_refusal_stops_subsequent_figure_dispatches_for_paper(self):
        self.budget.reserve('all', 'other', 'x', 1, 107)
        t, service = self.transport()
        with self.assertRaisesRegex(GateStop, 'budget'):
            self.call(t)
        self.assertEqual(service.counts, 1)
        with self.assertRaisesRegex(GateStop, 'budget'):
            self.call(t, 'extract:another')
        self.assertEqual(service.counts, 1)
        self.assertEqual(service.generations, 0)

    def test_context_above_272k_rejected_before_generation(self):
        t, service = self.transport(MockService(count=256001))
        self.assertEqual(self.call(t).status, 'failed')
        self.assertEqual(service.generations, 0)
        self.assertEqual(self.budget.totals()['committed_usd'], 0)

    def test_schema_strict_required_fields(self):
        validate(inventory(), INVENTORY)
        validate(extraction(), EXTRACTION)

    def test_client_omits_empty_account_headers(self):
        captured = []
        def handler(request):
            captured.append(dict(request.headers))
            return httpx.Response(200, json={'id': 'gpt-6.1-terra', 'object': 'model', 'created': 0, 'owned_by': 'mock'})
        with patch.dict(os.environ, {}, clear=True):
            client = make_client(FAKE_KEY, self.controller, httpx.MockTransport(handler))
            try:
                client.models.retrieve('gpt-6.1-terra')
            finally:
                client.close()
        self.assertEqual(len(captured), 1)
        self.assertNotIn('openai-organization', captured[0])
        self.assertNotIn('openai-project', captured[0])
        self.assertEqual(captured[0]['authorization'], 'Bearer ' + FAKE_KEY)

    def test_error_classification_uses_structured_codes_and_exact_quota_phrase(self):
        cases = [
            (429, {'code': 'rate_limit_exceeded'}, 'See https://platform.openai.com/account/billing', 'rate_limit'),
            (429, {'code': 'insufficient_quota'}, 'mock', 'hard_stop'),
            (429, {}, 'You exceeded your current quota, please check your plan and billing details', 'hard_stop'),
            (429, {}, 'Billing credit expired: documentation link only', 'rate_limit'),
            (400, {'code': 'credit_expired'}, 'mock credit expired', 'bad_request'),
        ]
        for code in HARD_STOP_CODES:
            for body in ({'code': code}, {'type': code}, {'error': {'code': code}}, {'error': {'type': code}}):
                cases.append((429, body, 'mock', 'hard_stop'))
        for status, body, message, expected in cases:
            with self.subTest(status=status, body=body, message=message):
                response = httpx.Response(status, request=httpx.Request('POST', 'https://api.openai.com/v1/responses'))
                exc = APIStatusError(message, response=response, body=body)
                self.assertEqual(classify_error(exc)['classification'], expected)

    def test_sent_schemas_omit_unsupported_keywords(self):
        banned = {'minItems', 'maxItems', 'minimum', 'maximum', 'pattern', 'format',
                  'minLength', 'maxLength', 'uniqueItems', 'default'}
        def walk(value):
            if isinstance(value, dict):
                self.assertFalse(banned.intersection(value), str(banned.intersection(value)))
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)
        paper = self.paper()
        t, service = self.transport()
        result = paper_pipeline(paper, self.root, t, self.policy)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(len(service.requests), 2)
        for request in service.requests:
            walk(request['text']['format']['schema'])
        self.assertEqual(service.requests[0]['max_output_tokens'], 32000)

    def test_inventory_normalizes_bookkeeping_and_preserves_raw(self):
        inv = inventory(page_count=3, panels=('a', 'a', 'a_dup2'))
        inv['pages_reviewed'] = [1]
        inv['no_figures'] = True
        f = inv['figures'][0]
        f['figure_key'] = 'F3'
        f['pages'] = [1, 2, 2, 99]
        f['page_regions'] = [{'page': 1, 'bbox_normalized': [0, 0, 1]},
                             {'page': 3, 'bbox_normalized': [0, 0, 1, 1]},
                             {'page': 3, 'bbox_normalized': [0, 0, 1, 1]},
                             {'page': 99, 'bbox_normalized': None}]
        f['panels'][0]['estimated_data_points'] = -3
        inv['figures'].extend([copy.deepcopy(f), copy.deepcopy(f)])
        inv['figures'][2].update(figure_key='', pages=[99], page_regions=[], panels=[])
        original = copy.deepcopy(inv)
        normalized, flags = validate_inventory(inv, 3)
        self.assertEqual(inv, original)
        self.assertFalse(normalized['no_figures'])
        self.assertEqual([f['figure_key'] for f in normalized['figures']], ['F3', 'F3_dup2', 'FIG_UNKEYED_3'])
        f = normalized['figures'][0]
        self.assertEqual(f['pages'], [1, 2, 3])
        self.assertEqual([r['bbox_normalized'] for r in f['page_regions']], [None, None, [0, 0, 1, 1]])
        self.assertEqual([p['panel_label'] for p in f['panels']], ['a', 'a_dup2', 'a_dup2_dup2'])
        self.assertEqual(f['panels'][0]['estimated_data_points'], 0)
        self.assertEqual(normalized['figures'][2]['status'], 'not_located_in_pdf')
        self.assertEqual(normalized['figures'][2]['panels'][0]['panel_label'], 'unlabeled')
        self.assertFalse(normalized['figures'][2]['panels'][0]['numeric_extractable'])
        names = {f['flag'] for f in flags}
        self.assertTrue({'pages_reviewed_incomplete', 'no_figures_normalized', 'figure_key_normalized',
                         'figure_page_out_of_range', 'duplicate_figure_page', 'region_page_added',
                         'region_page_out_of_range', 'duplicate_page_region', 'page_region_missing',
                         'crop_fallback_full_page', 'panel_label_normalized', 'estimated_data_points_clamped',
                         'not_located_in_pdf', 'no_panel_inventory'}.issubset(names))
        self.assertEqual(flags[0]['missing_pages'], [2, 3])
        frozen = freeze_inventory(self.root / 'frozen', inv, 'mock-pdf', 3)
        envelope = read(self.root / 'frozen/inventory_frozen.json')
        self.assertEqual(envelope['normalization_flags'], flags)
        self.assertEqual(load_inventory(self.root / 'frozen', 'mock-pdf', 3), (normalized, frozen))
        self.assertEqual(freeze_inventory(self.root / 'frozen', inv, 'mock-pdf', 3), frozen)

    def test_invalid_bbox_coordinates_use_null(self):
        for bbox in ([0, 0, 1], [-1, 0, 1, 1], [1, 0, 0, 1], [0, 1, 1, 0],
                     ['0', 0, 1, 1], [False, 0, 1, 1], None):
            with self.subTest(bbox=bbox):
                inv = inventory()
                inv['figures'][0]['page_regions'][0]['bbox_normalized'] = bbox
                normalized, flags = validate_inventory(inv, 1)
                self.assertIsNone(normalized['figures'][0]['page_regions'][0]['bbox_normalized'])
                self.assertIn('crop_fallback_full_page', [f['flag'] for f in flags])

    def test_unlocated_and_no_panel_figures_make_no_extraction_call(self):
        for kind in ('unlocated', 'no_panels'):
            paper, inv = self.paper(), inventory()
            if kind == 'unlocated':
                inv['figures'][0].update(pages=[99], page_regions=[])
            else:
                inv['figures'][0]['panels'] = []
            inv['pages_reviewed'] = []
            original = copy.deepcopy(inv)
            t, service = self.transport(MockService(script=[raw_response(inv)]))
            target = self.root / kind
            result = paper_pipeline(paper, target, t, self.policy)
            self.assertEqual(result['status'], 'partial' if kind == 'unlocated' else 'complete')
            self.assertEqual(result['figures'][0]['status'], 'not_located_in_pdf' if kind == 'unlocated' else 'non_numeric')
            self.assertEqual(service.generations, 1)
            responses = list((target / 'papers/P1/requests').glob('*/response.json'))
            self.assertEqual(json.loads(read(responses[0])['output'][0]['content'][0]['text']), original)

    def test_inventory_shape_errors_still_fail(self):
        with self.assertRaises(jsonschema.ValidationError):
            validate_inventory({'figures': []}, 1)
        inv = inventory()
        inv['figures'][0]['pages'] = 'one'
        with self.assertRaises(jsonschema.ValidationError):
            validate_inventory(inv, 1)

    def test_contradictory_points_normalize_without_repair(self):
        data = extraction()
        data['panels'][0]['series'][0]['points'][0]['y_value'] = None
        data['panels'][1]['series'][0]['points'][0]['y_value_method'] = 'not_readable'
        original = copy.deepcopy(data)
        good = valid_extraction_panels(data, inventory()['figures'][0], ['a', 'b'])
        self.assertEqual(data, original)
        for label, flag in (('a', 'method_normalized_to_not_readable'), ('b', 'value_dropped_contradictory_not_readable')):
            point = good[label]['series'][0]['points'][0]
            self.assertIsNone(point['y_value'])
            self.assertEqual(point['y_value_method'], 'not_readable')
            self.assertEqual(point['normalization_flags'], [flag])
        t, service = self.transport(MockService(script=[raw_response(inventory()), raw_response(data)]))
        result = paper_pipeline(self.paper(), self.root, t, self.policy)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(service.generations, 2)
        self.assertEqual(result['figures'][0]['repair_attempted'], [])

    def test_inventory_immutable_and_extraction_hash_bound(self):
        paper = self.paper()
        folder = self.root / 'papers/P1'
        inv = inventory(panels=('a',))
        frozen = freeze_inventory(folder, inv, paper['pdf_sha256'], 1)
        changed = copy.deepcopy(inv)
        changed['notes'].append('changed')
        with self.assertRaises(ValueError):
            freeze_inventory(folder, changed, paper['pdf_sha256'], 1)
        self.assertEqual(sha256(folder / 'inventory_frozen.json'), frozen)
        packet = build_packet(paper, folder, self.policy)
        t, _ = self.transport()
        result = extract_figure(paper, packet, inv['figures'][0], frozen, folder, t, self.policy)
        self.assertEqual(result['inventory_sha256'], frozen)
        self.assertEqual(result['panels'][0]['inventory_sha256'], frozen)

    def test_saturation_repairs_failed_panel_once_preserves_success(self):
        paper = self.paper()
        folder = self.root / 'papers/P1'
        packet = build_packet(paper, folder, self.policy)
        inv = inventory()
        frozen = freeze_inventory(folder, inv, paper['pdf_sha256'], 1)
        first = extraction(('a',))
        first['panels'][0]['panel_notes'] = ['KEEP THIS SUCCESS UNCHANGED']
        t, service = self.transport(MockService(script=[raw_response(first, saturated=True), raw_response(extraction(('b',)))]))
        result = extract_figure(paper, packet, inv['figures'][0], frozen, folder, t, self.policy)
        self.assertEqual(result['status'], 'extracted')
        self.assertEqual(service.generations, 2)
        self.assertEqual(result['repair_attempted'], ['b'])
        self.assertEqual(result['panels'][0]['panel_notes'], ['KEEP THIS SUCCESS UNCHANGED'])
        saved_panel = {k: v for k, v in result['panels'][0].items() if k not in ('inventory_sha256', 'figure_key')}
        self.assertEqual(saved_panel, first['panels'][0])
        self.assertEqual(json.loads(service.requests[1]['input'][0]['content'][0]['text'])['requested_panels'], ['b'])
        second = extract_figure(paper, packet, inv['figures'][0], frozen, folder, t, self.policy)
        self.assertEqual(second, result)
        self.assertEqual(service.generations, 2)

    def test_schema_failure_one_repair_round_only(self):
        paper = self.paper()
        folder = self.root / 'papers/P1'
        packet = build_packet(paper, folder, self.policy)
        inv = inventory(panels=('a',))
        frozen = freeze_inventory(folder, inv, paper['pdf_sha256'], 1)
        t, service = self.transport(MockService(script=[raw_response({}), raw_response({}, saturated=True)]))
        result = extract_figure(paper, packet, inv['figures'][0], frozen, folder, t, self.policy)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(service.generations, 2)

    def test_no_figures_and_disputed_paths(self):
        for caption, expected in ((False, 'no_figures'), (True, 'no_figures_disputed')):
            paper = self.paper(caption=caption)
            t, service = self.transport(MockService(script=[raw_response(inventory(figures=False))]))
            result = paper_pipeline(paper, self.root / ('caption' if caption else 'plain'), t, self.policy)
            self.assertEqual(result['status'], expected)
            self.assertEqual(service.generations, 1)

    def test_source_mismatch_zero_calls(self):
        t, service = self.transport()
        result = paper_pipeline(self.paper(mismatch=True), self.root, t, self.policy)
        self.assertEqual(result['status'], 'source_mismatch')
        self.assertEqual(service.generations + service.counts, 0)

    def test_resume_skips_terminal_keeps_ledger(self):
        queue = [{'paper_id': 'P1'}, {'paper_id': 'P2'}, {'paper_id': 'P3'}]
        write(self.root / 'papers/P1/paper_status.json', {'status': 'complete', **FLAGS})
        write(self.root / 'papers/P2/paper_status.json', {'status': 'stopped', **FLAGS})
        self.budget.reserve('old', 'P2', 'x', 1, 1)
        self.budget.settle('old', None, {'classification': 'connection'})
        before = sha256(self.budget.path)
        self.assertEqual([p['paper_id'] for p in pending_queue(queue, self.root)], ['P2', 'P3'])
        again = Budget(self.root)
        self.assertEqual(again.totals()['committed_usd'], 1)
        self.assertEqual(before, sha256(self.budget.path))

    def test_preflight_exactly_once_no_ledger_or_generations(self):
        run = self.root / 'preflight'
        controller = StopController(run, self.policy, self.clock.now, self.clock.sleep, self.clock.monotonic)
        service = MockService(preflight_status=401)
        self.assertFalse(preflight(run, FAKE_KEY, controller, service.transport()))
        self.assertEqual(service.models, 1)
        self.assertEqual(service.generations + service.counts, 0)
        self.assertFalse((run / 'ledger').exists())

    def test_crop_always_full_page_and_bad_bbox_fallback(self):
        paper = self.paper()
        folder = self.root / 'papers/P1'
        packet = build_packet(paper, folder, self.policy)
        figure = inventory()['figures'][0]
        images, flags = figure_images(packet, figure, folder / 'views1', self.policy)
        self.assertEqual([i['kind'] for i in images], ['extraction_full_page', 'extraction_crop'])
        figure['page_regions'][0]['bbox_normalized'] = [1.2, 0, 0, 1]
        images, flags = figure_images(packet, figure, folder / 'views2', self.policy)
        self.assertEqual(len(images), 1)
        self.assertEqual(flags[0]['flag'], 'crop_fallback_full_page')

    def test_pymupdf_whole_document_lifetime_serialized_eight_threads(self):
        paper = self.paper(caption=True)
        real_open = fitz.open
        counter_lock = threading.Lock()
        barrier = threading.Barrier(8)
        active = maximum = entries = 0

        @contextmanager
        def counted_open(*args, **kwargs):
            nonlocal active, maximum, entries
            with counter_lock:
                active += 1
                entries += 1
                maximum = max(maximum, active)
            try:
                # Include open, every document/page operation and close in the counter.
                with real_open(*args, **kwargs) as doc:
                    time.sleep(.005)
                    yield doc
                    time.sleep(.005)
            finally:
                with counter_lock:
                    active -= 1

        def render(i):
            folder = self.root / f'render_{i}'
            barrier.wait(timeout=30)
            packet = build_packet(paper, folder, self.policy)
            barrier.wait(timeout=30)
            return figure_images(packet, inventory()['figures'][0], folder / 'views', self.policy)

        with patch('figure_run.packet.fitz.open', side_effect=counted_open):
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(render, range(8)))
        self.assertEqual((maximum, active, entries), (1, 0, 16))
        self.assertTrue(all(len(images) == 2 for images, _ in results))

    def test_no_artifact_contains_fake_key(self):
        t, service = self.transport()
        self.call(t)
        for path in self.root.rglob('*'):
            if path.is_file():
                self.assertNotIn(FAKE_KEY.encode(), path.read_bytes())

    def test_no_numeric_panel_makes_no_extraction_call(self):
        paper = self.paper()
        inv = inventory(panels=('photo',))
        inv['figures'][0]['panels'] = [panel_inventory('photo', numeric=False)]
        t, service = self.transport(MockService(script=[raw_response(inv)]))
        result = paper_pipeline(paper, self.root, t, self.policy)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['figures'][0]['status'], 'non_numeric')
        self.assertEqual(service.generations, 1)

    def test_launcher_mock_run_and_resume_skip_completed(self):
        paper = self.paper()
        queue = [{**paper, 'paper_id': f'P{i}', 'production_id': f'CA{i:06}'} for i in range(1, 4)]
        policy = {**self.policy, 'mock_only': True, 'segment_counts': {'main_queue': 3}}
        write(self.root / 'queue.json', queue)
        write(self.root / 'run_policy.json', policy)
        service = MockService()
        def offline_report(run, **kwargs):
            return generate(run, copy_to_worktree=False, **kwargs)
        with patch('figure_run.launch.generate', side_effect=offline_report), patch('figure_run.launch.threading.BoundedSemaphore', wraps=threading.BoundedSemaphore) as semaphore:
            self.assertEqual(execute(self.root, policy, FAKE_KEY, 32, service.transport(), self.clock.now), 0)
            semaphore.assert_called_with(128)
            runtime = read(self.root / 'runtime_config.json')
            self.assertEqual((runtime['paper_slots'], runtime['figure_concurrency'], runtime['global_inflight_cap']), (32, 4, 128))
            first_cost = read_totals(self.root)['committed_usd']
            self.assertEqual(service.models, 1)
            self.assertEqual(service.generations, 6)
            self.assertEqual(read(self.root / 'progress.json')['papers']['complete'], 3)
            self.assertEqual(execute(self.root, policy, FAKE_KEY, 32, service.transport(), self.clock.now), 0)
            semaphore.assert_called_with(128)
        self.assertEqual(service.models, 2)
        self.assertEqual(service.generations, 6)
        self.assertEqual(first_cost, read_totals(self.root)['committed_usd'])

    def test_launcher_requires_tty_and_explicit_slot_approval(self):
        write(self.root / 'queue.json', [])
        write(self.root / 'run_policy.json', {**self.policy, 'mock_only': True, 'segment_counts': {'main_queue': 0}})
        def offline_report(run, **kwargs):
            return generate(run, copy_to_worktree=False, **kwargs)
        with patch('figure_run.launch.RUN', self.root), patch('figure_run.launch.generate', side_effect=offline_report), patch('figure_run.launch.self_check', return_value=self.policy), patch('sys.stdin.isatty', return_value=False), patch('getpass.getpass') as prompt:
            self.assertEqual(launch_main(['--policy-sha256', 'mock', '--execute', '--authorize-total-usd', '107']), 2)
            prompt.assert_not_called()
            self.assertEqual(read(self.root / 'run_result.json')['status'], 'not_started')
            self.assertEqual(launch_main(['--policy-sha256', 'mock', '--paper-slots', '4']), 2)

    def test_read_only_report_does_not_create_ledger(self):
        target = self.root / 'report_only'
        write(target / 'queue.json', [{'paper_id': 'P1'}])
        write(target / 'run_policy.json', {**self.policy, 'mock_only': True, 'segment_counts': {'main_queue': 1}})
        result = generate(target, copy_to_worktree=False)
        self.assertFalse((target / 'ledger').exists())
        self.assertEqual(result['papers']['not_started'], 1)
        self.assertEqual(result['spend']['committed_usd'], 0)

    def test_paper_slot_ceiling_and_confirmation(self):
        self.assertEqual(self.policy['max_user_approved_paper_slots'], 32)
        with patch('figure_run.launch.RUN', self.root), patch('figure_run.launch.self_check', return_value=self.policy), patch('figure_run.launch.execute') as execute_mock, patch('getpass.getpass') as prompt:
            for slots, confirmed, expected in ((32, True, 0), (33, True, 2), (32, False, 2), (4, False, 2), (0, True, 2)):
                with self.subTest(slots=slots, confirmed=confirmed):
                    args = ['--policy-sha256', 'mock', '--paper-slots', str(slots)]
                    if confirmed:
                        args.append('--confirm-user-approved-slots')
                    self.assertEqual(launch_main(args), expected)
            # The policy controls the ceiling; it is not another hard-coded 32.
            self.policy['max_user_approved_paper_slots'] = 12
            self.assertEqual(launch_main(['--policy-sha256', 'mock', '--paper-slots', '32', '--confirm-user-approved-slots']), 2)
            execute_mock.assert_not_called()
            prompt.assert_not_called()

    def test_stage_only_preserves_run_and_rejects_changed_queue(self):
        paper = self.paper()
        source, run, reports = (self.root / name for name in ('source', 'fake_live', 'staged'))
        records = [{**paper, 'paper_id': f'P{i:04}', 'production_id': f'CA{i:06}', 'cohort': 'main',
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
        expected_hash = sha256(run / 'queue.json')
        with patch('figure_run.prepare.ORIGINAL', source), patch('figure_run.prepare.RUN', run), patch('figure_run.prepare.ROOT', self.root), patch('figure_run.prepare.REPORTS', reports), patch('figure_run.prepare.EXPECTED_QUEUE_SHA256', expected_hash):
            live = {**base_policy(), 'max_user_approved_paper_slots': 8, 'queue_sha256': expected_hash,
                    'registry_sha256': sha256(registry), 'queue_size': 1616, 'prepared_at': 'old', 'code_sha256': {},
                    'segment_counts': {'excluded_survey': 134, 'deferred_prior_wave01': 94,
                                       'deferred_prior_dev30_completed': 20, 'excluded_dev30_unfinished_user_instruction': 10, 'main_queue': 1616}}
            write(run / 'run_policy.json', live)
            write(run / 'STARTED.json', {'test': True})
            before = {p.name: p.read_bytes() for p in run.iterdir()}
            staged = prepare(stage_only=True)
            self.assertEqual(before, {p.name: p.read_bytes() for p in run.iterdir()})
            self.assertEqual({p.name for p in reports.iterdir()}, {'RUN_POLICY.json', 'RUN_POLICY.sha256', 'STAGED_LIVE_RUN_POLICY.json'})
            self.assertEqual((reports / 'RUN_POLICY.json').read_bytes(), (reports / 'STAGED_LIVE_RUN_POLICY.json').read_bytes())
            self.assertEqual(staged['max_user_approved_paper_slots'], 32)
            with self.assertRaisesRegex(ValueError, 'already-started'):
                prepare()
            with patch('figure_run.prepare.write') as writer, patch('figure_run.prepare.textfile') as text_writer:
                with patch('figure_run.prepare.EXPECTED_QUEUE_SHA256', '0' * 64):
                    with self.assertRaisesRegex(ValueError, 'queue SHA256 mismatch'):
                        prepare(stage_only=True)
                write(run / 'queue.json', queue[::-1])
                with self.assertRaisesRegex(ValueError, 'queue SHA256 mismatch'):
                    prepare(stage_only=True)
                writer.assert_not_called()
                text_writer.assert_not_called()

if __name__ == '__main__':
    unittest.main(verbosity=2)
