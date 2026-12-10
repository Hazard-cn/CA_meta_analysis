"""Aggregate exact pilot usage and source-grounded audit findings, including failures."""
from __future__ import annotations
import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from v32_common import load, save, known_sum, utc

def summarize(root):
    root = Path(root)
    calls = []
    for invocation in root.rglob('calls/*/invocation.json'):
        p=invocation.with_name('usage.json')
        u=load(p) if p.exists() else {**load(invocation),'error':{'type':'missing_usage','message':'Interrupted/unmetered request; charge unknown'}}
        usage = u.get('usage') or {}
        calls.append({'path': str(p.relative_to(root)), 'effort': u['effort_requested'],
            'max_tokens': u['max_tokens'], 'finish_reason': u.get('finish_reason'),
            'input_tokens': usage.get('prompt_tokens'), 'cache_hit_tokens': usage.get('prompt_cache_hit_tokens'),
            'cache_miss_tokens': usage.get('prompt_cache_miss_tokens'),
            'output_tokens': usage.get('completion_tokens'),
            'reasoning_tokens': usage.get('completion_tokens_details', {}).get('reasoning_tokens'),
            'estimated_cost_cny': u.get('estimated_cost_cny'), 'seconds': u.get('seconds'), 'error': u.get('error')})
    audits = []
    for invocation in root.rglob('codex_audit/*/*/invocation.json'):
        p=invocation.with_name('usage.json')
        u=load(p) if p.exists() else {**load(invocation),'status':'incomplete','seconds':None,'usage':{}}
        audits.append({'paper_id': p.parent.parent.name, 'phase': p.parent.name, 'path':str(p.relative_to(root)),
            'status': u['status'], 'seconds': u['seconds'], **u['usage']})
    records = []
    for p in root.glob('extractions/*/*/result.json'):
        r = load(p)
        row = {k: r.get(k) for k in ('paper_id', 'effort', 'status', 'calls', 'repaired', 'estimated_cost_cny')}
        metered=[load(u) for u in (p.parent/'calls').glob('*/usage.json')]
        row['calls']=len(metered)
        row['estimated_cost_cny']=known_sum(u.get('estimated_cost_cny') for u in metered)
        row['error'] = json.dumps(r.get('error'), ensure_ascii=False)
        row['observations'] = None
        if r.get('build'):
            f = Path(r['build']) / 'arm_observations.csv'
            with f.open(encoding='utf-8-sig', newline='') as h:
                row['observations'] = sum(1 for _ in csv.DictReader(h))
        records.append(row)
    replays=[]
    for folder in root.glob('extractions/*/*'):
        paths=sorted(folder.glob('replay_result_*.json'))
        if paths:
            item=load(paths[-1]);replays.append({'paper_id':folder.parent.name,'effort':folder.name,**item})
    findings = []
    for p in root.glob('codex_audit/*/compare/response.json'):
        r = load(p)
        for f in r.get('findings', []):
            findings.append({'paper_id': p.parent.parent.name, **f, 'audit_file': str(p),
                             'verification_basis': 'Codex source audit; not independent human gold label'})
    out = root / 'summary'
    out.mkdir(exist_ok=True)
    for name, values in [('deepseek_calls', calls), ('codex_calls', audits), ('paired_results', records), ('audit_findings', findings), ('local_replays',replays)]:
        save(out / (name + '.json'), values, overwrite=True)
        if values:
            with (out / (name + '.csv')).open('w', encoding='utf-8-sig', newline='') as h:
                fields=list(dict.fromkeys(key for row in values for key in row))
                w = csv.DictWriter(h, fieldnames=fields); w.writeheader(); w.writerows(values)
    counters = Counter((f['effort'], f['certainty'], f['severity']) for f in findings)
    result = {'generated_at': utc(), 'papers_in_manifest': len(load(root / 'pilot_manifest.json')['papers']),
        'deepseek_requests_including_failed_probes': len(calls),
        'deepseek_estimated_cost_cny': known_sum(r['estimated_cost_cny'] for r in calls),
        'deepseek_known_cost_cny': sum(r['estimated_cost_cny'] or 0 for r in calls),
        'deepseek_unmetered_requests': sum(r['estimated_cost_cny'] is None for r in calls),
        'deepseek_tokens': {k: known_sum(r[k] for r in calls) for k in ('input_tokens','cache_hit_tokens','cache_miss_tokens','output_tokens','reasoning_tokens')},
        'codex_invocations': len(audits), 'codex_completed': sum(r['status']=='complete' for r in audits),
        'codex_tokens': {k: known_sum(r.get(k) for r in audits) for k in ('input_tokens','cached_input_tokens','output_tokens')},
        'codex_account_quota_exact_attribution': False,
        'formal_runs_completed': len(records), 'formal_run_status': dict(Counter(r['status'] for r in records)),
        'local_replay_status':dict(Counter(r['status'] for r in replays)),
        'source_audit_findings': len(findings),
        'finding_counts': [{'effort':k[0], 'certainty':k[1], 'severity':k[2], 'count':v} for k,v in sorted(counters.items())],
        'full_library_run': False, 'manual_gold_standard': False, 'source_accuracy_verified': False, 'analysis_ready': False,
        'no_cost_ceiling_user_authorized': True,
        'limits': ['10 deliberately selected engineering cases do not estimate corpus error prevalence',
                   'Shared account quota includes parent conversation and other jobs',
                   'Accepted OCR transcription was reused, not independently rechecked',
                   'Figure digitization remains explicitly pending where required']}
    save(out / 'pilot_summary.json', result, overwrite=True)
    return result

if __name__ == '__main__':
    p=argparse.ArgumentParser(); p.add_argument('--pilot', type=Path, required=True)
    print(json.dumps(summarize(p.parse_args().pilot), ensure_ascii=False, indent=2))
