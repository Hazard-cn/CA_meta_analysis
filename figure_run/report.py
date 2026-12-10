"""Read-only ledger inspection and offline progress/report regeneration."""
import argparse
from decimal import Decimal
from collections import Counter
from pathlib import Path
from .budget import read_totals
from .common import FLAGS, RUN, ROOT, REPORTS, TERMINAL, iso, read, sha256, textfile, write

def generate(run=RUN, copy_to_worktree=True, exit_reason=None):
    run = Path(run)
    policy, queue = read(run / 'run_policy.json'), read(run / 'queue.json')
    counts = Counter({k: 0 for k in ('complete', 'partial', 'no_figures', 'no_figures_disputed',
                                   'inventory_failed', 'source_mismatch', 'stopped', 'failed', 'in_progress', 'not_started')})
    figures = Counter({k: 0 for k in ('inventoried', 'numeric', 'non_numeric', 'extracted', 'failed', 'not_attempted')})
    results, first, repair = {}, 0.0, 0.0
    for paper in queue:
        folder = run / 'papers' / paper['paper_id']
        status_path, result_path = folder / 'paper_status.json', folder / 'paper_result.json'
        status = read(status_path).get('status', 'failed') if status_path.exists() else 'not_started'
        counts[status] += 1
        results[paper['paper_id']] = status
        inv = None
        if (folder / 'inventory_frozen.json').exists():
            inv = read(folder / 'inventory_frozen.json')['inventory']
        result = read(result_path) if result_path.exists() else {}
        per_figure = {f['figure_key']: f for f in result.get('figures', [])}
        # Include in-progress figure files so reporting does not wait for paper completion.
        for path in (folder / 'figures').glob('*/figure_result.json'):
            item = read(path)
            per_figure[item['figure_key']] = item
        if inv is not None:
            figures['inventoried'] += len(inv['figures'])
            for f in inv['figures']:
                numeric = any(p['numeric_extractable'] for p in f['panels'])
                figures['numeric' if numeric else 'non_numeric'] += 1
                actual = per_figure.get(f['figure_key'], {}).get('status')
                if actual in ('extracted', 'failed'):
                    figures[actual] += 1
                elif numeric:
                    figures['not_attempted'] += 1
        for path in (folder / 'requests').glob('*/receipt.json'):
            r = read(path)
            if r.get('repair'):
                repair += r.get('seconds', 0)
            else:
                first += r.get('seconds', 0)
    stop_path = run / 'STOP_NEW_REQUESTS'
    stop_reason = exit_reason or (stop_path.read_text('utf-8').strip() if stop_path.exists() else None)
    if not stop_reason and (run / 'run_result.json').exists():
        stop_reason = read(run / 'run_result.json').get('stop_reason')
    totals = read_totals(run)
    policy_hash = sha256(run / 'run_policy.json')
    authorization = policy.get('continuation_new_spend_cap_usd', policy['total_cap_usd'])
    resume = f'& C:\\Python314\\python.exe -B -m figure_run.launch --policy-sha256 {policy_hash} --execute --authorize-total-usd {authorization} --resume'
    remaining = sum(status not in TERMINAL for status in results.values())
    progress = {'generated_at': iso(), 'mock_only': policy.get('mock_only', False),
                'segment_counts': policy['segment_counts'], 'papers': dict(counts),
                'figures': dict(figures), 'spend': totals, 'first_pass_seconds': first, 'repair_seconds': repair,
                'stop_reason': stop_reason, 'remaining_queue_count': remaining, 'paper_statuses': results,
                'resume_command': resume, 'policy_sha256': policy_hash,
                'coverage_shortfall': f'{remaining} eligible queue papers remain non-terminal; {counts["partial"]} partial, '
                    f'{counts["inventory_failed"]} inventory failures, {counts["no_figures_disputed"]} disputed no-figure results. '
                    'Completed recognition is provisional and is not verified source coverage or an analysis-ready dataset.', **FLAGS}
    if 'continuation_new_spend_cap_usd' in policy:
        new_totals = read_totals(run, started_after=policy['prepared_at'])
        progress['continuation'] = {
            'continuation_id': policy['continuation_id'],
            'continuation_new_spend_cap_usd': policy['continuation_new_spend_cap_usd'],
            'ledger_committed_before_continuation_usd': policy['ledger_committed_before_continuation_usd'],
            'new_commitments_usd': float(Decimal(str(totals['committed_usd'])) - Decimal(str(policy['ledger_committed_before_continuation_usd']))),
            'new_measured_spend_usd': new_totals['measured_settled_usd'],
            'new_uncertain_at_max_usd': new_totals['uncertain_at_max_usd'],
            'new_outstanding_reservations_usd': new_totals['outstanding_reservations_usd'],
            'started_after': policy['prepared_at'],
        }
    write(run / 'progress.json', progress)
    lines = ['# Provisional GPT figure recognition', '', f'Generated: {progress["generated_at"]}', '',
             'source_accuracy_verified=false; analysis_ready=false.', '',
             'Segments: ' + ', '.join(f'{k}={v}' for k, v in policy['segment_counts'].items()), '',
             'Papers: ' + ', '.join(f'{k}={v}' for k, v in counts.items()), '',
             'Figures: ' + ', '.join(f'{k}={v}' for k, v in figures.items()), '',
             f'Measured settled USD: {totals["measured_settled_usd"]:.8f}. '
             f'Uncertain at maximum USD: {totals["uncertain_at_max_usd"]:.8f}. '
             f'Outstanding reservations USD: {totals["outstanding_reservations_usd"]:.8f}. '
             f'Committed USD: {totals["committed_usd"]:.8f} / {policy["total_cap_usd"]:.8f}.', '',
             f'Measured usage: input={totals["input_tokens"]}, cached_input={totals["cached_input_tokens"]}, '
             f'output={totals["output_tokens"]}, reasoning_output={totals["reasoning_output_tokens"]}.', '',
             f'First-pass call time: {first:.2f} s; repair call time: {repair:.2f} s. These are summed call durations, not wall time.', '',
             'Stop reason: ' + str(stop_reason or 'none recorded'), '', progress['coverage_shortfall'], '',
             'Resume from the worktree in an interactive PowerShell terminal:', '', '```powershell',
             f"Set-Location -LiteralPath '{ROOT}'", resume, '```', '',
             'Resume retains the same ledger and all uncertain/outstanding reservations. The stop file, hard stop '
             'and deadlines remain enforced; this command does not clear them. Key entry uses OpenAI key (hidden): .', '']
    if 'continuation' in progress:
        c = progress['continuation']
        lines[6:6] = [f'Continuation: {c["continuation_id"]}. Authorized new spend cap USD: {c["continuation_new_spend_cap_usd"]:.8f}. '
                      f'Committed before continuation USD: {c["ledger_committed_before_continuation_usd"]:.8f}. '
                      f'New commitments USD: {c["new_commitments_usd"]:.8f}.', '',
                      f'New measured settled USD: {c["new_measured_spend_usd"]:.8f}. '
                      f'New uncertain at maximum USD: {c["new_uncertain_at_max_usd"]:.8f}. '
                      f'New outstanding reservations USD: {c["new_outstanding_reservations_usd"]:.8f}. '
                      f'New spend includes only ledger rows started after {c["started_after"]}.', '']
    if policy.get('mock_only'):
        lines[2:2] = ['OFFLINE MOCK ONLY. All ledger amounts and token usage below are synthetic fixtures. '
                      'Real provider calls: 0. Real spend: USD 0. No source values were recognized.', '']
    report = '\n'.join(lines)
    textfile(run / 'REPORT.md', report)
    if copy_to_worktree:
        textfile(REPORTS / 'REPORT.md', report)
        write(REPORTS / 'progress.json', progress)
    return progress

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-dir', default=str(RUN), choices=[str(RUN)])
    args = parser.parse_args()
    progress = generate(Path(args.run_dir))
    print('PASS: offline report regenerated; committed USD=' + str(progress['spend']['committed_usd']))

if __name__ == '__main__':
    main()
