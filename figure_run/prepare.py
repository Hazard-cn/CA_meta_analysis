"""Offline manifest preparation; continuation reads the existing ledger read-only."""
import argparse
import hashlib
import json
import os
import random
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from .budget import read_totals
from .common import ORIGINAL, ROOT, RUN, REPORTS, MODEL, FLAGS, read, write, sha256, textfile, iso, safe_component

EXPECTED_QUEUE_SHA256 = 'ed18fbe758b2d44af31b32b2ee1ca22d2a8768f65d1ec8df2daf61e6be6bdb06'

def continuation_fields(committed_before):
    before = Decimal(str(committed_before))
    if not before.is_finite() or before < 0:
        raise ValueError('Invalid continuation baseline')
    return {
        'total_cap_usd': float((before + Decimal('14.55')).quantize(Decimal('.00000001'), rounding=ROUND_HALF_UP)),
        'continuation_id': 'cont1_20261201',
        'continuation_new_spend_cap_usd': 14.55,
        'ledger_committed_before_continuation_usd': float(before),
        'provider_balance_reported_by_user_usd': 14.55,
        'continuation_authorization': 'user message about 2026-12-01T11:42Z: Continue with A, and the balance is $14.55',
        'continuation_accounting_note': 'Earlier committed total counts 23 sent-unsettled and 21 never-sent reservations at maximum; the provider balance implies about USD 92.45 was actually billed. The cap admits exactly USD 14.55 of new conservative commitments, so real new spend cannot exceed the reported balance.',
        'operational_cutoff': '2026-12-01T14:42:00Z',
        'paper_admission_deadline': '2026-12-01T14:22:00Z',
        'request_dispatch_deadline': '2026-12-01T14:36:00Z',
        'new_paper_min_remaining_usd': 1.5,
    }

def base_policy():
    return {
        'version': 1, 'checkpoint': 'gpt-figures-runner-v1', 'model': MODEL,
        'base_url': 'https://api.openai.com/v1', 'service_tier': 'default', 'store': False,
        'total_cap_usd': 107.0, 'new_paper_min_remaining_usd': 2.0,
        'prices_usd_per_million': {'input': 1.0, 'cached_input': 0.05, 'cache_write': 1.25, 'output': 5.0},
        'reservation_input_padding_tokens': 512, 'maximum_context_tokens': 272000,
        'operational_cutoff': '2026-12-01T11:10:48Z',
        'paper_admission_deadline': '2026-12-01T10:50:48Z',
        'request_dispatch_deadline': '2026-12-01T11:04:48Z',
        'paper_slots': 4, 'max_user_approved_paper_slots': 32, 'figure_concurrency': 4,
        'global_inflight_cap_formula': 'paper_slots * figure_concurrency',
        'ramp_up': 'one paper until its inventory validates; otherwise remain at one',
        'inventory_effort': 'medium', 'inventory_max_output_tokens': 32000,
        'extract_default_effort': 'medium', 'extract_dense_effort': 'high',
        'extract_medium_max_output_tokens': 16000, 'extract_high_max_output_tokens': 24000,
        'dense_point_threshold': 60, 'inventory_dpi': 110, 'image_only_inventory_dpi': 150,
        'image_only_threshold': 0.5, 'inventory_jpeg_quality': 85,
        'extract_page_dpi': 200, 'extract_crop_dpi': 300,
        'crop_padding_pt': 36, 'crop_padding_page_fraction': 0.06,
        'inventory_methods_chars': 12000, 'extraction_methods_chars': 6000,
        'max_pdf_pages': 38, 'image_detail': 'high',
        'large_visual_area_fraction': 0.05,
        'retry': {'rate_limit_max_attempts': 4, 'rate_limit_backoff_seconds': [5, 15, 45, 90],
                  'rate_limit_jitter_seconds': [0, 1], 'transient_retries': 1,
                  'transient_backoff_seconds': [10, 30], 'bad_request_global_stop_count': 5,
                  'repair_rounds': 1, 'repair_trigger': ['max_output_tokens', 'schema_validation'],
                  'inventory_content_repair_rounds': 0},
        'sdk_max_retries': 0, 'http_timeout_seconds': 300, 'report_interval_seconds': 60,
        'seed': 20261201, 'order_method': 'sort by production_id, then random.Random(20261201).shuffle',
        'run_dir': str(RUN), 'original_project_read_only': True,
        'inputs': 'original PDF, its native text and fresh renders only; no OCR archive content',
        'hard_stop_http_statuses': [401, 402, 403, 404],
        'hard_stop_error_codes_or_types': ['insufficient_quota', 'billing_hard_limit_reached', 'billing_not_active',
                                         'credit_balance_exhausted', 'expired_key', 'access_terminated',
                                         'account_deactivated', 'invalid_api_key'],
        'hard_stop_message_phrase': 'exceeded your current quota',
        'unknown_cost_rule': 'timeouts, connections, 5xx and missing usage remain at maximum reservation',
        'rate_limit_rule': '429 without structured hard-stop code/type or exact quota phrase settles at zero; global dispatch pause',
        'resume_rule': 'same ledger/cap; skip terminal papers; retain frozen inventory and successful figures',
        'stop_file': 'STOP_NEW_REQUESTS', 'no_formal_ingestion': True, **FLAGS,
    }

def prepare(stage_only=False, continuation=None):
    if continuation is not None and (not stage_only or continuation != 'cont1'):
        raise ValueError('Continuation requires --stage-only --continuation cont1')
    registry_path = ORIGINAL / 'data/curated/production_1874_20261124/pool_registry.json'
    wave_path = ORIGINAL / 'reports/production_wave01_20261124/progress.json'
    dev_path = ORIGINAL / 'reports/v6_dev30_pilot_20261130/run_policy.json'
    result_path = ORIGINAL / 'reports/v6_dev30_pilot_20261130/run_result.json'
    records, wave, dev, result = map(read, (registry_path, wave_path, dev_path, result_path))
    if len(records) != 1874 or len({r['paper_id'] for r in records}) != 1874:
        raise ValueError('Registry size or duplicate paper IDs contradict contract')
    if any(r.get('cohort') != 'main' for r in records):
        raise ValueError('Non-main registry record')
    classes = Counter(r['decision']['study_design_class'] for r in records)
    if classes != {'field_experiment': 1740, 'observational_survey': 134}:
        raise ValueError('Study design counts contradict contract')
    prior = set(wave['papers'])
    completed = set(result['completed'])
    failed = {v['paper_id'] if isinstance(v, dict) else v for v in result['failures']}
    if len(prior) != 100 or len(completed) != 20 or len(failed) != 10 or completed & failed:
        raise ValueError('Prior run counts contradict contract')
    if completed | failed != set(dev['allowed_paper_ids']) or prior & (completed | failed):
        raise ValueError('Dev30 membership or overlap contradicts contract')
    segments, queue = {}, []
    for r in records:
        pid = safe_component(r['paper_id'])
        if r['decision']['study_design_class'] == 'observational_survey':
            segment = 'excluded_survey'
        elif pid in prior:
            segment = 'deferred_prior_wave01'
        elif pid in completed:
            segment = 'deferred_prior_dev30_completed'
        elif pid in failed:
            segment = 'excluded_dev30_unfinished_user_instruction'
        else:
            segment = 'main_queue'
            queue.append({k: r[k] for k in ('paper_id', 'production_id', 'pdf_path', 'pdf_sha256', 'input_pages')})
        segments[pid] = segment
    counts = dict(Counter(segments.values()))
    expected = {'excluded_survey': 134, 'deferred_prior_wave01': 94, 'deferred_prior_dev30_completed': 20,
                'excluded_dev30_unfinished_user_instruction': 10, 'main_queue': 1616}
    if counts != expected:
        raise ValueError('Segment counts contradict contract: ' + str(counts))
    from pathlib import Path
    if any(not Path(r['pdf_path']).is_file() for r in queue):
        raise ValueError('A main_queue PDF is missing')
    if any(r['input_pages'] > 38 for r in queue):
        raise ValueError('PDF page count exceeds contract')
    if not stage_only and any((RUN / p).exists() for p in ('ledger', 'STARTED.json', 'papers')):
        raise ValueError('Preparation cannot overwrite an already-started run')
    queue.sort(key=lambda r: r['production_id'])
    random.Random(20261201).shuffle(queue)
    if stage_only:
        # Match common.write/textfile, including native text-mode newline translation.
        queue_text = json.dumps(queue, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        rebuilt_hash = hashlib.sha256(queue_text.replace('\n', os.linesep).encode('utf-8')).hexdigest()
        if rebuilt_hash != sha256(RUN / 'queue.json') or rebuilt_hash != EXPECTED_QUEUE_SHA256:
            raise ValueError('Stage-only queue SHA256 mismatch; no files written')
        if not REPORTS.resolve().is_relative_to(ROOT.resolve()) or REPORTS.resolve().is_relative_to(RUN.resolve()):
            raise ValueError('Stage-only output must stay inside the worktree and outside the live run')
    else:
        write(RUN / 'queue.json', queue)
    policy = base_policy()
    policy.update(queue_sha256=sha256(RUN / 'queue.json'), registry_sha256=sha256(registry_path),
                  segment_counts=counts, queue_size=len(queue), prepared_at=iso())
    policy['code_sha256'] = {str(p.relative_to(ROOT)).replace('\\', '/'): sha256(p)
                             for p in sorted((ROOT / 'figure_run').rglob('*.py'))}
    if stage_only:
        live_policy = read(RUN / 'run_policy.json')
        if continuation:
            if 'continuation_id' in live_policy:
                raise ValueError('Continuation already installed; do not rebase its authorized cap')
            if not (RUN / 'ledger/budget.sqlite').is_file():
                raise ValueError('Continuation requires the existing ledger')
            # Compare frozen inputs before inheriting every existing live policy setting.
            for key in ('queue_sha256', 'registry_sha256', 'segment_counts', 'queue_size'):
                if policy[key] != live_policy.get(key):
                    raise ValueError('Continuation frozen input mismatch: ' + key)
            generated = {key: policy[key] for key in ('code_sha256', 'prepared_at')}
            baseline = read_totals(RUN)['committed_usd']
            policy = {**live_policy, **generated, **continuation_fields(baseline)}
        changed = {k for k in policy.keys() | live_policy.keys() if policy.get(k) != live_policy.get(k)}
        permitted = ({*continuation_fields(baseline), 'code_sha256', 'prepared_at'} if continuation
                     else {'max_user_approved_paper_slots', 'code_sha256', 'prepared_at'})
        if changed - permitted:
            raise ValueError('Stage-only policy differs beyond authorized keys; no files written')
    write(REPORTS / 'RUN_POLICY.json', policy)
    policy_hash = sha256(REPORTS / 'RUN_POLICY.json')
    textfile(REPORTS / 'RUN_POLICY.sha256', policy_hash + '\n')
    if stage_only:
        textfile(REPORTS / 'STAGED_LIVE_RUN_POLICY.json', (REPORTS / 'RUN_POLICY.json').read_text('utf-8'))
        print('PASS: stage-only; live run read-only; queue SHA256=' + rebuilt_hash)
        print('PASS: segment counts=' + str(counts))
        if continuation:
            print('Ledger committed before continuation USD: ' + str(baseline))
            print('Continuation new spend cap USD: 14.55')
            print('Resulting total ledger cap USD: ' + str(policy['total_cap_usd']))
        print('Policy SHA256: ' + policy_hash)
        return policy
    # Byte-identical policy in the result directory.
    textfile(RUN / 'run_policy.json', (REPORTS / 'RUN_POLICY.json').read_text('utf-8'))
    write(REPORTS / 'MANIFEST_SUMMARY.json', {
        'segment_counts': counts, 'segments_by_paper_id': segments,
        'queue_sha256': policy['queue_sha256'], 'registry_sha256': policy['registry_sha256'],
        'source_manifests': [{'path': str(p), 'sha256': sha256(p)} for p in (registry_path, wave_path, dev_path, result_path)],
        'run_dir': str(RUN), 'total_main_queue_pages': sum(r['input_pages'] for r in queue),
        'order_seed': 20261201, 'order_method': policy['order_method'], **FLAGS,
    })
    print('PASS: segment counts=' + str(counts))
    print('Policy SHA256: ' + policy_hash)
    return policy

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--stage-only', action='store_true')
    parser.add_argument('--continuation', choices=['cont1'])
    args = parser.parse_args()
    prepare(stage_only=args.stage_only, continuation=args.continuation)
