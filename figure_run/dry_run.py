"""Full offline pipeline on three real PDFs, with synthetic SDK MockTransport responses."""
import argparse
import json
import socket
import time
from unittest.mock import patch
from .budget import Budget, StopController
from .common import DRY, RUN, REPORTS, FLAGS, read, sha256, write, textfile, safe_component
from .mock import FAKE_KEY, FakeClock, MockService
from .pipeline import paper_pipeline
from .report import generate
from .transport import Transport

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output-label', default='full_pipeline')
    args = parser.parse_args()
    queue = read(RUN / 'queue.json')[:3]
    policy = read(RUN / 'run_policy.json')
    target = DRY / safe_component(args.output_label)
    if (target / 'ledger').exists():
        raise ValueError('Offline dry run already exists; preserve evidence')
    write(target / 'queue.json', queue)
    dry_policy = {**policy, 'mock_only': True, 'real_provider_calls': 0}
    write(target / 'run_policy.json', dry_policy)
    clock = FakeClock()
    controller = StopController(target, policy, clock.now, clock.sleep, clock.monotonic)
    budget = Budget(target)
    service = MockService()
    transport = Transport(FAKE_KEY, budget, controller, policy, http_transport=service.transport())
    records = []
    try:
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden in offline dry run')):
            for paper in queue:
                start = time.monotonic()
                result = paper_pipeline(paper, target, transport, policy)
                packet = read(target / 'papers' / paper['paper_id'] / 'packet.json')
                images = [p for p in (target / 'papers' / paper['paper_id']).rglob('*') if p.suffix.lower() in ('.jpg', '.png')]
                record = {'paper_id': paper['paper_id'], 'production_id': paper['production_id'],
                          'pdf_pages': paper['input_pages'], 'status': result['status'],
                          'wall_seconds': time.monotonic() - start, 'render_seconds': packet['render_seconds'],
                          'inventory_image_bytes': packet['inventory_image_bytes'],
                          'all_image_bytes': sum(p.stat().st_size for p in images), 'image_count': len(images),
                          'result_path': str(target / 'papers' / paper['paper_id'] / 'paper_result.json'), **FLAGS}
                records.append(record)
                print(json.dumps(record), flush=True)
                if result['status'] != 'complete':
                    raise ValueError('Mock full pipeline did not complete')
    finally:
        transport.close()
    progress = generate(target, copy_to_worktree=False)
    # Mock usage and costs must never be presented as real provider spend.
    write(target / 'run_result.json', {'mock_only': True, 'real_provider_calls': 0, 'real_spend_usd': 0,
                                     'synthetic_ledger': progress['spend'], 'papers': records, **FLAGS})
    files = [p for p in target.rglob('*') if p.is_file()]
    leaked = [str(p) for p in files if FAKE_KEY.encode() in p.read_bytes()]
    clean_live = not any((RUN / p).exists() for p in ('ledger', 'STARTED.json', 'papers'))
    evidence = {'mock_only': True, 'real_provider_calls': 0, 'real_spend_usd': 0, 'run_dir': str(target),
                'papers': records, 'mock_generations': service.generations, 'mock_counts': service.counts,
                'artifact_count': len(files), 'fake_key_scan_passed': not leaked,
                'live_run_contains_no_ledger_started_or_papers': clean_live,
                'tree_sample': [str(p.relative_to(target)).replace('\\', '/') for p in sorted(files)[:65]], **FLAGS}
    write(REPORTS / 'DRY_RUN_EVIDENCE.json', evidence)
    if leaked or not clean_live:
        raise ValueError('Dry-run isolation or fake-key scan failed')
    print('PASS: three real PDFs, mock HTTP only, no credential in artifacts, live run untouched.')

if __name__ == '__main__':
    main()
