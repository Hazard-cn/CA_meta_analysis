"""Explicit httpx.MockTransport fixtures. No sockets or provider calls."""
import copy
import json
import threading
from datetime import datetime, timedelta, timezone
import httpx
from .schema import INVENTORY

FAKE_KEY = 'sk-' + 'OFFLINE-ONLY-NOT-A-CREDENTIAL-3f9c7ab2'

class FakeClock:
    def __init__(self, at=None):
        self.at = at or datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
        self.elapsed = 0.0
        self.lock = threading.RLock()

    def now(self):
        with self.lock:
            return self.at + timedelta(seconds=self.elapsed)

    def monotonic(self):
        with self.lock:
            return self.elapsed

    def sleep(self, seconds):
        with self.lock:
            self.elapsed += seconds

def panel_inventory(label='a', numeric=True):
    return {'panel_label': label, 'chart_type': 'bar' if numeric else 'photo',
            'outcome_variable_as_printed': 'SYNTHETIC MOCK OUTCOME', 'y_unit_as_printed': 'mock unit',
            'y_scale': 'linear', 'x_variable_as_printed': 'mock treatment', 'x_unit_as_printed': None,
            'legend_entries_as_printed': ['MOCK'], 'years': [], 'depths': [], 'timepoints_or_dates': [],
            'crops': [], 'sites': [], 'error_bar_type': 'none_shown', 'error_basis_quote': None,
            'n_as_stated': None, 'significance_letters_present': False, 'numeric_extractable': numeric,
            'nonnumeric_description': None if numeric else 'Synthetic nonnumeric fixture; not a source reading',
            'dense': False, 'estimated_data_points': 1 if numeric else 0}

def inventory(page_count=1, figures=True, panels=('a', 'b'), page=1):
    return {'figures': [{'figure_key': 'FMOCK1', 'figure_label_as_printed': 'SYNTHETIC MOCK', 'pages': [page],
                         'caption_as_seen': 'SYNTHETIC FIXTURE, NOT SOURCE RECOGNITION',
                         'page_regions': [{'page': page, 'bbox_normalized': [.1, .1, .9, .9]}],
                         'panels': [panel_inventory(p) for p in panels]}] if figures else [],
            'no_figures': not figures, 'figure_mentions_not_found_in_pdf': [],
            'pages_reviewed': list(range(1, page_count + 1)), 'notes': ['MOCK ONLY; no real recognition']}

def extracted_panel(label):
    return {'panel_label': label, 'outcome_variable_as_printed': 'SYNTHETIC MOCK OUTCOME',
            'y_unit_as_printed': 'mock unit', 'x_unit_as_printed': None,
            'axis_calibration': {'x_ticks_as_printed': ['MOCK'], 'y_ticks_as_printed': ['0', '1'],
                                 'y_scale': 'linear', 'notes': 'Synthetic fixture'},
            'series': [{'legend_label_as_printed': 'MOCK', 'treatment_note': 'No source claim', 'points': [
                {'x_category_or_value_as_printed': 'MOCK', 'year': None, 'depth': None, 'timepoint': None,
                 'crop': None, 'site': None, 'y_value': 1, 'y_value_method': 'graph_read_approximation',
                 'error_value': None, 'error_type': 'none_shown', 'error_reading_method': None,
                 'significance_letters': None, 'n_as_stated': None, 'confidence': 'low',
                 'note': 'SYNTHETIC MOCK VALUE. NEVER USE AS SOURCE DATA.'}]}],
            'unreadable_items': [], 'panel_notes': ['Synthetic mock panel']}

def extraction(labels=('a', 'b'), key='FMOCK1'):
    return {'figure_key': key, 'panels': [extracted_panel(p) for p in labels], 'figure_notes': ['MOCK ONLY']}

def raw_response(data, number=1, saturated=False, usage=True):
    return {'id': f'resp_mock_{number}', 'object': 'response', 'created_at': 1796104800,
            'status': 'incomplete' if saturated else 'completed', 'model': 'gpt-6.1-terra',
            'incomplete_details': {'reason': 'max_output_tokens'} if saturated else None,
            'output': [{'id': f'msg_mock_{number}', 'type': 'message', 'role': 'assistant', 'status': 'completed',
                        'content': [{'type': 'output_text', 'text': json.dumps(data), 'annotations': []}]}],
            'usage': {'input_tokens': 1000, 'input_tokens_details': {'cached_tokens': 0},
                      'output_tokens': 100, 'output_tokens_details': {'reasoning_tokens': 10}, 'total_tokens': 1100} if usage else None}

class MockService:
    def __init__(self, script=None, responder=None, count=1000, preflight_status=200):
        self.script = list(script or [])
        self.responder, self.count, self.preflight_status = responder, count, preflight_status
        self.generations, self.counts, self.models = 0, 0, 0
        self.requests = []
        self.lock = threading.Lock()

    def handle(self, request):
        # Do not retain headers, which contain only the fake key but should follow production hygiene.
        with self.lock:
            if request.url.path.endswith('/models/gpt-6.1-terra'):
                self.models += 1
                if self.preflight_status != 200:
                    return httpx.Response(self.preflight_status, json={'error': {'type': 'mock', 'code': 'invalid_api_key', 'message': 'mock'}})
                return httpx.Response(200, json={'id': 'gpt-6.1-terra', 'object': 'model', 'created': 0, 'owned_by': 'mock'})
            body = json.loads(request.content)
            if request.url.path.endswith('/responses/input_tokens'):
                self.counts += 1
                return httpx.Response(200, json={'object': 'response.input_tokens', 'input_tokens': self.count}, headers={'x-request-id': f'req_mock_count_{self.counts}'})
            if not request.url.path.endswith('/responses'):
                raise AssertionError('Unexpected mock endpoint')
            self.generations += 1
            number = self.generations
            self.requests.append(body)
            action = self.script.pop(0) if self.script else None
        if action == 'connection':
            raise httpx.ConnectError('mock connection error', request=request)
        if isinstance(action, tuple):
            status, code = action
            return httpx.Response(status, json={'error': {'type': code, 'code': code, 'message': 'mock ' + code}})
        if isinstance(action, dict):
            raw = action
        else:
            prompt = json.loads(body['input'][0]['content'][0]['text'])
            if self.responder:
                raw = self.responder(body, prompt, number)
            elif body['text']['format']['name'] == 'figure_inventory':
                page = (prompt.get('caption_candidates') or [{'page': 1}])[0]['page']
                raw = raw_response(inventory(prompt['physical_page_count'], page=page), number)
            else:
                raw = raw_response(extraction(prompt['requested_panels'], prompt['frozen_figure']['figure_key']), number)
        return httpx.Response(200, json=raw, headers={'x-request-id': f'req_mock_{number}'})

    def transport(self):
        return httpx.MockTransport(self.handle)
