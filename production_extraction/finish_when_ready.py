"""Finish the authorized rehearsal locally after the existing Batch worker ends.

This process cannot call either paid API and cannot start the full cohort.
"""
import csv
import sqlite3
import time
import zipfile

from common import OUT, read, save, sha256, utc
from finalize import main as finalize


def validate_delivery():
    delivery = read(OUT / 'delivery_manifest.json')
    archive = delivery['archive']
    assert sha256(archive) == delivery['sha256']
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
    dest = OUT / 'delivery'
    summary = read(dest / 'combined_summary.json')
    with (dest / '一级配对.csv').open(encoding='utf-8-sig', newline='') as f:
        pairs = list(csv.DictReader(f))
    assert len(pairs) == summary['candidate_pairs']
    assert sum(r['mean_tier_pass'] == 'True' for r in pairs) == summary['mean_pairs']
    assert sum(r['weighted_tier_pass'] == 'True' for r in pairs) == summary['weighted_pairs']
    assert len(list((dest / 'five_core_tables').glob('*.csv'))) == 5
    selection = read(dest / 'review_selection.json')
    assert len(selection['paper_ids']) == len(set(selection['paper_ids'])) == 5
    for pid in selection['paper_ids']:
        page = (dest / 'review' / (pid + '.html')).read_text(encoding='utf8')
        assert 'data:image/' in page
        assert '<script' not in page.lower()
    for provider in ('deepseek_cny', 'openai_usd'):
        with sqlite3.connect(OUT / 'full_pool_ledgers' / (provider + '.sqlite')) as c:
            assert c.execute('SELECT count(*) FROM reservations').fetchone()[0] == 0
    assert (OUT / 'STOP_NEW_REQUESTS').exists()
    assert read(OUT / 'run_policy.json')['full_batch_authorized'] is False
    return {'archive_sha256_verified': True, 'zip_crc_verified': True,
            'pair_totals_verified': True, 'core_tables': 5, 'review_pages': 5,
            'full_pool_dispatches': 0, 'source_accuracy_verified': False}


def main():
    statusfile = OUT / 'delivery_completion_status.json'
    deadline = time.monotonic() + 72 * 3600
    save(statusfile, {'state': 'waiting_for_existing_batch_worker', 'utc': utc(),
                      'api_calls_allowed': False, 'full_pool_frozen': True})
    while time.monotonic() < deadline:
        status = read(OUT / 'vision_secure_status.json')
        if status['phase'] == 'finished' and (OUT / 'vision_summary.json').exists():
            save(statusfile, {'state': 'finalizing_offline', 'utc': utc()})
            finalize()
            checks = validate_delivery()
            save(statusfile, {'state': 'complete', 'utc': utc(), **checks})
            return
        if status['phase'] in ('stopped', 'cancelled'):
            save(statusfile, {'state': 'blocked_by_worker', 'utc': utc(),
                              'worker_status': status, 'api_calls_allowed': False})
            return
        time.sleep(20)
    save(statusfile, {'state': 'waiting_deadline_reached', 'utc': utc(),
                      'api_calls_allowed': False})


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        save(OUT / 'delivery_completion_status.json', {
            'state': 'offline_finalization_failed', 'utc': utc(),
            'error_type': type(exc).__name__, 'detail': str(exc)[:500],
            'api_calls_allowed': False, 'full_pool_frozen': True})
        raise
