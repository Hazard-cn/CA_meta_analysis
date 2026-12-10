"""Offline assembly of archived responses. Never invokes an extraction client.

The replay boundary is the saved decoded inventory/text parts and fixed-slot
figure receipts. Their raw provider receipts remain hashed in the source runs.
Prompts and extraction schemas are not re-executed or altered.
"""
from pathlib import Path
import argparse
import collections
import copy
import csv
import hashlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess

BASE = Path(__file__).resolve().parent


def load(path):
    return json.loads(Path(path).read_text('utf-8-sig'))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_output(out, protected_roots):
    from flag_rules import config_error
    out = Path(out).resolve()
    for root in protected_roots:
        root = Path(root).resolve()
        if out == root or out in root.parents or root in out.parents:
            config_error('Replay output overlaps frozen input: ' + str(root))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', required=True)
    parser.add_argument('--inputs', default=str(BASE / 'config/offline_replay_inputs.json'))
    parser.add_argument('--baseline', default=str(BASE.parent / 'reports/v5_10_refactor_20261127/replay'))
    parser.add_argument('--decisions', help='Explicit scratch decisions folder; default is inside --out')
    args = parser.parse_args()
    out = Path(args.out).resolve()
    os.environ['CA_PRODUCTION_RUN'] = str(out)
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    from flag_rules import config_error, FLAGS, LEGACY
    def reject_network(*args, **kwargs):
        config_error('Offline-only task: attempted network operation')
    socket.socket.connect = reject_network
    socket.socket.connect_ex = reject_network
    socket.create_connection = reject_network
    from common import save, Budget
    from assemble import assemble_one, aggregate, csv_write
    from review_decisions import review_queue, default_filter

    entries = load(args.inputs)
    baseline = Path(args.baseline).resolve()
    validate_output(out, [baseline] + [e[key] for e in entries for key in ('source_folder', 'reference_root')]
                    + [root for e in entries for root in e['raw_receipt_roots']])
    out.mkdir(parents=True, exist_ok=True)
    policy = dict(wave_id='v5_10_offline', allowed_paper_ids=[], combined_cap_cny=0,
                  wave_openai_cap_usd=0, usd_cny_budget_rate=8, deepseek_per_paper_max_calls=0,
                  deepseek_per_paper_cap_cny=0, prefer_offpeak=False)
    save(out / 'run_policy.json', policy)
    (out / 'STOP_NEW_REQUESTS').write_text('Offline replay; no provider calls authorized.\n', encoding='utf8')
    protected = {}
    receipt_counts = collections.Counter()
    for entry in entries:
        folder = Path(entry['source_folder'])
        for path in folder.rglob('*'):
            if path.is_file(): protected[str(path)] = digest(path)
        reference = Path(entry['reference_root'])
        freeze = load(reference / 'audit/reference_freeze.json')
        for name, expected in freeze['files_sha256'].items():
            path = reference / name
            if digest(path) != expected: config_error('Frozen reference hash mismatch: ' + str(path))
            protected[str(path)] = expected
        for location in entry['raw_receipt_roots']:
            for path in (Path(location) / entry['paper']['paper_id']).rglob('*.json'):
                if path.name in ('response.json', 'provider_receipt.json', 'result.json'):
                    protected[str(path)] = digest(path)
                    receipt_counts[entry['paper']['production_id']] += 1
    save(out / 'protected_inputs_sha256.json', protected)
    save(out / 'wave_manifest.json', {'papers': [entry['paper'] for entry in entries]})
    old_pairs, old_rows, inventories = [], {}, {}
    for entry in entries:
        paper = entry['paper']; pid = paper['paper_id']
        source = Path(entry['source_folder']); destination = out / 'papers' / pid
        destination.mkdir(parents=True, exist_ok=True)
        # Copy only replay inputs. Derived outputs are rebuilt below.
        for name in ('source_bundle.json', 'inventory.json', 'inventory_raw.json', 'text_done.json',
                     'vision_done.json', 'frozen_figure_slots.json', 'reading_results.json'):
            path = source / name
            if path.exists(): shutil.copy2(path, destination / name)
        shutil.copytree(source / 'text_parts', destination / 'text_parts', dirs_exist_ok=True)
        prior = baseline / 'papers' / pid
        for name in ('pairs.json', 'merged_observations.json', 'inventory.json'):
            protected[str(prior / name)] = digest(prior / name)
        old_pairs.extend(load(prior / 'pairs.json'))
        old_rows[pid] = load(prior / 'merged_observations.json')
        inventories[pid] = load(prior / 'inventory.json')
        stats = assemble_one(paper)
        print(paper['production_id'], stats['candidate_pairs'], stats['mean_pairs'], stats['n_weighted_pairs'], flush=True)
    aggregate(args.decisions)
    pairs = load(out / 'delivery/pairs.json')
    all_rows = [r for entry in entries for r in load(out / 'papers' / entry['paper']['paper_id'] / 'merged_observations.json')]
    def pair_key(pair):
        return tuple(pair.get(key) for key in ('paper_id', 'comparison_id', 'treatment_observation_id', 'control_observation_id'))
    before, after = {pair_key(p): p for p in old_pairs}, {pair_key(p): p for p in pairs}
    changed = []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        old_flags = (old or {}).get('flag_codes', [])
        fields = ('mean_tier_pass', 'n_weighted_tier_pass', 'var_weighted_tier_pass', 'default_analysis_filter')
        old_tiers = {name: (old or {}).get(name) for name in fields}
        new_tiers = {name: (new or {}).get(name) for name in fields}
        if old is None or new is None or old_tiers != new_tiers:
            causes = []
            if old_flags != (new or {}).get('flag_codes', []): causes.append('registry_flags_changed')
            if (old or {}).get('aggregation_level') != (new or {}).get('aggregation_level'): causes.append('unlisted_aggregation_tokens_no_longer_force_unclear')
            if old_tiers['default_analysis_filter'] != new_tiers['default_analysis_filter']:
                causes.append('metadata_missing_R01' if (new or {}).get('contrast_route_inputs',{}).get('metadata_missing') else 'active_flags_or_eligibility_or_aggregation')
            changed.append(dict(paper_id=key[0], comparison_id=key[1], treatment_observation_id=key[2], control_observation_id=key[3],
                                old_pair_id=(old or {}).get('pair_id'), new_pair_id=(new or {}).get('pair_id'),
                                change_kind='scope_recode_removed' if new is None else 'candidate_added' if old is None else 'tier_changed',
                                cause='; '.join(causes) or 'candidate_set_changed',
                                old_flags=old_flags, new_flags=(new or {}).get('flag_codes', []), old_tiers=old_tiers, new_tiers=new_tiers))
    csv_write(out / 'delivery/changed_pairs.csv', changed, ['paper_id','comparison_id','treatment_observation_id','control_observation_id','old_pair_id','new_pair_id','change_kind','cause','old_flags','new_flags','old_tiers','new_tiers'])
    save(out / 'delivery/changed_pairs.json', changed)
    printed, figures, values = [], [], []
    for entry in entries:
        pid = entry['paper']['paper_id']; production_id = entry['paper']['production_id']
        rows = load(out / 'papers' / pid / 'merged_observations.json')
        inv = load(out / 'papers' / pid / 'inventory.json')
        spec = importlib.util.spec_from_file_location('frozen_scorer', entry['scorer'])
        scorer = importlib.util.module_from_spec(spec); spec.loader.exec_module(scorer)
        scorer.AUD = Path(entry['reference_root']) / 'audit'
        refs = load(scorer.AUD / 'source_reference.json')
        for graph, group in ((False, 'printed_rows'), (True, 'graph_points')):
            for reference in refs[group]:
                if reference['production_id'] != production_id: continue
                row = dict(production_id=production_id, reference=reference,
                           before=scorer.inspect(reference, old_rows[pid], inventories[pid], graph),
                           after=scorer.inspect(reference, rows, inv, graph))
                (figures if graph else printed).append(row)
        prior = {r['arm_observation_id']: r for r in old_rows[pid]}
        for row in rows:
            old = prior.get(row['arm_observation_id'])
            if old:
                fields = ('mean_value', 'uncertainty_value', 'uncertainty_type', 'unit_reported', 'reading_interval_low', 'reading_interval_high',
                          'independent_n','n_unit','measurement_year','season_label','soil_depth_top_cm','soil_depth_bottom_cm','metric_id')
                delta = {key: {'old': old.get(key), 'new': row.get(key)} for key in fields if old.get(key) != row.get(key)}
                if delta: values.append(dict(production_id=production_id, observation_id=row['arm_observation_id'], changed=delta))
    save(out / 'printed_reference_comparison.json', printed)
    save(out / 'figure_reference_comparison.json', figures)
    save(out / 'value_differences.json', values)
    summaries = []
    for entry in entries:
        pid = entry['paper']['paper_id']; ps = [p for p in pairs if p['paper_id'] == pid]
        rs = [r for r in all_rows if r['paper_id'] == pid]
        queue = review_queue(ps + rs)
        summaries.append(dict(production_id=entry['paper']['production_id'], candidates=len(ps),
                             mean_by_aggregation=dict(collections.Counter(p['aggregation_level'] for p in ps if p['mean_tier_pass'])),
                             n_weighted=sum(p['n_weighted_tier_pass'] for p in ps), var_weighted=sum(p['var_weighted_tier_pass'] for p in ps),
                             default_filter=sum(p['default_analysis_filter'] for p in ps),
                             default_n=sum(p['default_analysis_filter'] and p['n_weighted_tier_pass'] for p in ps),
                             contrast_routes=dict(collections.Counter(p['contrast_route'] for p in ps)),
                             review_queue=dict(collections.Counter(r['flag_codes'] for r in queue)),
                             R17_observations=sum('R17' in r.get('flag_codes', []) for r in rs),
                             R17_pairs=sum('R17' in p['flag_codes'] for p in ps)))
    save(out / 'per_paper_summary.json', summaries)
    csv_write(out / 'per_paper_summary.csv', summaries)
    mappings = [dict(legacy=legacy, registry_codes=codes) for legacy, codes in sorted(LEGACY.items())]
    csv_write(out / 'legacy_mapping.csv', mappings)
    mismatches = [path for path, expected in protected.items() if digest(path) != expected]
    if mismatches: config_error('Protected input changed: ' + str(mismatches))
    ledger = Budget().totals()
    save(out / 'protected_inputs_sha256.json', protected)
    save(out / 'cost_ledger.json', ledger)
    save(out / 'run_manifest.json', dict(code_commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=BASE.parent, text=True).strip(),
         source_files_sha256={p.name: digest(p) for p in BASE.glob('*.py')}, inputs=entries, baseline=str(baseline),
         replay_boundary='archived decoded text/inventory and fixed-slot reading receipts; raw responses hashed, no extraction requests',
         raw_receipt_files_by_paper=dict(receipt_counts), protected_files=len(protected), protected_hash_mismatches=mismatches,
         api_calls=0, cny=0, usd=0, source_accuracy_verified=False,analysis_ready=False,
         changed_pairs=len(changed), value_differences=len(values),
         tier_changes=sum(any((r['old_tiers'][k]!=r['new_tiers'][k]) for k in ('mean_tier_pass','n_weighted_tier_pass','var_weighted_tier_pass')) for r in changed),
         candidate_key_changes=len(before.keys()^after.keys()),
         observation_identity_changes={pid:sorted({r['arm_observation_id'] for r in old_rows[pid]}^{r['arm_observation_id'] for r in all_rows if r['paper_id']==pid}) for pid in old_rows}))
    print(json.dumps(summaries, ensure_ascii=False), flush=True)


if __name__ == '__main__': main()
