"""Frozen inventory followed by independent numeric-figure extraction and one repair round."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from .budget import GateStop
from .common import FLAGS, MODEL, TERMINAL, allowed, digest, iso, read, safe_component, sha256, write, textfile
from .packet import build_packet, figure_images
from .prompts import INVENTORY_INSTRUCTIONS, EXTRACTION_INSTRUCTIONS
from .schema import INVENTORY, EXTRACTION, validate_inventory, valid_extraction_panels

def freeze_inventory(folder, inventory, pdf_sha256, page_count):
    inventory, normalization_flags = validate_inventory(inventory, page_count)
    path = allowed(Path(folder) / 'inventory_frozen.json')
    if path.exists():
        envelope, fingerprint = load_inventory(folder, pdf_sha256, page_count)
        if envelope != inventory:
            raise ValueError('Frozen inventory is immutable')
        return fingerprint
    envelope = {'inventory': inventory, 'normalization_flags': normalization_flags,
                'pdf_sha256': pdf_sha256, 'frozen_at': iso(), **FLAGS}
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents accidental replacement. A crash without the checksum blocks resume.
    with path.open('x', encoding='utf-8') as f:
        json.dump(envelope, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write('\n')
    fingerprint = sha256(path)
    textfile(Path(folder) / 'inventory_frozen.sha256', fingerprint + '\n')
    return fingerprint

def load_inventory(folder, pdf_sha256, page_count):
    path = Path(folder) / 'inventory_frozen.json'
    fingerprint = sha256(path)
    if fingerprint != (Path(folder) / 'inventory_frozen.sha256').read_text('utf-8').strip():
        raise ValueError('Frozen inventory hash mismatch')
    envelope = read(path)
    if envelope['pdf_sha256'] != pdf_sha256:
        raise ValueError('Frozen inventory source mismatch')
    validate_inventory(envelope['inventory'], page_count, frozen=True)
    return envelope['inventory'], fingerprint

def result_status(figures):
    if any(f['status'].startswith('not_attempted_') for f in figures):
        return 'stopped'
    return 'partial' if any(f['status'] in ('failed', 'not_located_in_pdf') for f in figures) else 'complete'

def extract_figure(paper, packet, figure, inventory_sha, folder, transport, policy):
    figure_folder = allowed(Path(folder) / 'figures' / digest(figure['figure_key'])[:20])
    result_file, state_file = figure_folder / 'figure_result.json', figure_folder / 'extraction_state.json'
    base = {'figure_key': figure['figure_key'], 'inventory_sha256': inventory_sha,
            'mock_only': getattr(transport, 'mock_only', False),
            'binding': {'inventory_sha256': inventory_sha, 'figure_key': figure['figure_key']},
            'non_numeric_panels': [p for p in figure['panels'] if not p['numeric_extractable']], **FLAGS}
    wanted = [p['panel_label'] for p in figure['panels'] if p['numeric_extractable']]
    if result_file.exists():
        previous = read(result_file)
        if previous.get('inventory_sha256') != inventory_sha:
            raise ValueError('Figure inventory binding changed')
        if previous['status'] in ('extracted', 'non_numeric', 'failed', 'not_located_in_pdf'):
            return previous
    if not figure['pages']:
        result = {**base, 'status': 'not_located_in_pdf', 'panels': []}
        write(result_file, result)
        return result
    if not wanted:
        result = {**base, 'status': 'non_numeric', 'panels': [], 'description': [p['nonnumeric_description'] for p in figure['panels']]}
        write(result_file, result)
        return result
    state = read(state_file) if state_file.exists() else {
        'inventory_sha256': inventory_sha, 'successes': {}, 'first_pass_done': False,
        'repair_eligible': False, 'repair_attempted': [], 'receipts': [], 'figure_notes': [], **FLAGS}
    if state['inventory_sha256'] != inventory_sha:
        raise ValueError('Extraction state inventory binding changed')
    images, crop_flags = [], []
    try:
        transport.controller.check()
        images, crop_flags = figure_images(packet, figure, figure_folder / 'images', policy, transport.controller.check)
        high = any(p['dense'] for p in figure['panels']) or sum(p['estimated_data_points'] for p in figure['panels']) > 60
        effort = 'high' if high else 'medium'
        max_tokens = policy['extract_high_max_output_tokens' if high else 'extract_medium_max_output_tokens']
        context = {'paper_id': paper['paper_id'], 'inventory_sha256': inventory_sha,
                   'frozen_figure': figure, 'caption': figure['caption_as_seen'],
                   'image_views_in_input_order': [{k: image[k] for k in ('page', 'kind', 'dpi')} for image in images],
                   'methods': packet['methods']['text'][:policy['extraction_methods_chars']],
                   'methods_source_pages': packet['methods']['source_pages'], 'requested_panels': wanted}
        if not state['first_pass_done']:
            response = transport.call(paper['paper_id'], folder, 'extract:' + figure['figure_key'],
                                      EXTRACTION_INSTRUCTIONS, json.dumps(context, ensure_ascii=False), images,
                                      EXTRACTION, max_tokens, effort)
            state['receipts'].extend(response.receipts)
            good = valid_extraction_panels(response.data, figure, wanted) if response.status in ('ok', 'repairable') else {}
            state['successes'].update(good)
            missing = set(wanted) - set(good)
            state['first_pass_done'] = True
            state['repair_eligible'] = response.status == 'repairable' or (response.status == 'ok' and bool(missing))
            state['first_pass_failure'] = response.failure
            if isinstance(response.data, dict) and isinstance(response.data.get('figure_notes'), list):
                state['figure_notes'] = response.data['figure_notes']
            write(state_file, state)
        if state['repair_eligible']:
            for label in wanted:
                if label in state['successes'] or label in state['repair_attempted']:
                    continue
                transport.controller.check()
                # One round even across process restarts. A crash retains the reservation and attempt marker.
                state['repair_attempted'].append(label)
                write(state_file, state)
                repair_context = {**context, 'requested_panels': [label], 'repair_round': 1}
                response = transport.call(paper['paper_id'], folder, 'repair:' + figure['figure_key'] + ':' + label,
                                          EXTRACTION_INSTRUCTIONS, json.dumps(repair_context, ensure_ascii=False),
                                          images, EXTRACTION, max_tokens, effort)
                state['receipts'].extend(response.receipts)
                if response.status in ('ok', 'repairable'):
                    good = valid_extraction_panels(response.data, figure, [label])
                    if label in good:
                        state['successes'][label] = good[label]
                write(state_file, state)
        failed = [p for p in wanted if p not in state['successes']]
        result = {**base, 'status': 'failed' if failed else 'extracted',
                  'panels': [{'inventory_sha256': inventory_sha, 'figure_key': figure['figure_key'], **state['successes'][p]}
                             for p in wanted if p in state['successes']],
                  'failed_panels': failed, 'figure_notes': state['figure_notes'], 'images': images,
                  'crop_flags': crop_flags, 'receipts': state['receipts'], 'repair_attempted': state['repair_attempted']}
    except GateStop as exc:
        reason = exc.reason if exc.reason in ('budget', 'deadline') else 'stop'
        result = {**base, 'status': 'not_attempted_' + reason, 'stop_reason': exc.reason,
                  'panels': [{'inventory_sha256': inventory_sha, 'figure_key': figure['figure_key'], **p} for p in state['successes'].values()],
                  'remaining_panels': [p for p in wanted if p not in state['successes']],
                  'receipts': state['receipts'], 'images': images, 'crop_flags': crop_flags}
    write(result_file, result)
    return result

def paper_pipeline(paper, run, transport, policy, on_inventory=None):
    folder = allowed(Path(run) / 'papers' / safe_component(paper['paper_id']))
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    base = {'paper_id': paper['paper_id'], 'production_id': paper['production_id'], 'model': MODEL,
            'mock_only': getattr(transport, 'mock_only', False),
            'started_at': iso(), 'pdf_sha256': paper['pdf_sha256'], **FLAGS}
    inventory, inventory_sha, packet, figures, actual_pdf_sha = None, None, None, [], None
    status, failure = 'failed', None
    write(folder / 'paper_status.json', {**base, 'status': 'in_progress'})
    try:
        source = Path(paper['pdf_path'])
        actual_pdf_sha = sha256(source) if source.is_file() else None
        if actual_pdf_sha != paper['pdf_sha256']:
            status = 'source_mismatch'
        else:
            transport.controller.check()
            packet = build_packet(paper, folder, policy, transport.controller.check)
            if (folder / 'inventory_frozen.json').exists():
                inventory, inventory_sha = load_inventory(folder, paper['pdf_sha256'], len(packet['pages']))
            else:
                prompt = {'paper_id': paper['paper_id'], 'physical_page_count': len(packet['pages']),
                          'images_in_physical_page_order': [p['page'] for p in packet['pages']],
                          'caption_candidates': packet['caption_candidates'], 'methods': packet['methods']}
                response = transport.call(paper['paper_id'], folder, 'inventory', INVENTORY_INSTRUCTIONS,
                                          json.dumps(prompt, ensure_ascii=False), [p['inventory_image'] for p in packet['pages']],
                                          INVENTORY, policy['inventory_max_output_tokens'], 'medium')
                if response.status != 'ok':
                    status = 'inventory_failed'
                    failure = {'classification': 'inventory_response_failed', 'output_saturated': response.output_saturated,
                               'schema_error': response.schema_error, 'details': response.failure}
                else:
                    try:
                        inventory_sha = freeze_inventory(folder, response.data, paper['pdf_sha256'], len(packet['pages']))
                        inventory, inventory_sha = load_inventory(folder, paper['pdf_sha256'], len(packet['pages']))
                    except (ValueError, TypeError) as exc:
                        status = 'inventory_failed'
                        failure = {'classification': 'inventory_semantic_validation', 'error_type': type(exc).__name__}
            if inventory is not None:
                if on_inventory:
                    on_inventory()
                if not inventory['figures']:
                    status = 'no_figures_disputed' if packet['offline_figure_evidence'] else 'no_figures'
                else:
                    with ThreadPoolExecutor(max_workers=policy['figure_concurrency']) as pool:
                        futures = {pool.submit(extract_figure, paper, packet, f, inventory_sha, folder, transport, policy): f
                                   for f in inventory['figures']}
                        for future in as_completed(futures):
                            f = futures[future]
                            try:
                                figures.append(future.result())
                            except Exception as exc:
                                figures.append({'figure_key': f['figure_key'], 'inventory_sha256': inventory_sha,
                                                'status': 'failed', 'error_type': type(exc).__name__, **FLAGS})
                    order = {f['figure_key']: i for i, f in enumerate(inventory['figures'])}
                    figures.sort(key=lambda f: order[f['figure_key']])
                    status = result_status(figures)
    except GateStop as exc:
        status, failure = 'stopped', {'classification': exc.reason}
    except Exception as exc:
        status, failure = 'failed', {'classification': 'local_failure', 'error_type': type(exc).__name__}
    receipts = []
    for path in sorted((folder / 'requests').glob('*/receipt.json')):
        receipts.append(read(path))
    result = {**base, 'status': status, 'ended_at': iso(), 'duration_seconds': time.monotonic() - started,
              'inventory': inventory, 'inventory_sha256': inventory_sha, 'figures': figures, 'failure': failure,
              'provenance': {'pdf_path': paper['pdf_path'], 'pdf_sha256': paper['pdf_sha256'],
                             'actual_pdf_sha256': actual_pdf_sha,
                             'inventory_sha256': inventory_sha, 'calls': receipts,
                             'first_pass_seconds': sum(r['seconds'] for r in receipts if not r.get('repair')),
                             'repair_seconds': sum(r['seconds'] for r in receipts if r.get('repair')),
                             'render_seconds': packet['render_seconds'] if packet else None,
                             'inventory_images': [p['inventory_image'] for p in packet['pages']] if packet else []}, **FLAGS}
    write(folder / 'paper_result.json', result)
    write(folder / 'paper_status.json', {**base, 'status': status, 'ended_at': result['ended_at'], 'failure': failure})
    return result

def pending_queue(queue, run):
    pending = []
    for paper in queue:
        status = Path(run) / 'papers' / safe_component(paper['paper_id']) / 'paper_status.json'
        if status.exists() and read(status).get('status') in TERMINAL:
            continue
        pending.append(paper)
    return pending
