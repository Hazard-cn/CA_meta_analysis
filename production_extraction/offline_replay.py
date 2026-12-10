"""Replay immutable 10-paper cached evidence; no provider calls."""
import copy,collections
from common import *
from provenance import bind_provenance
from semantics import normalize_row
from gate import deduplicate,build_pairs
from figure_binding import mismatch_reported,rebind_candidate

DEST=ROOT/'reports/production_rules_offline10_20261124'
def scope_guard(r):
    context=' '.join(str(r.get(k,'')) for k in ('outcome_metric','outcome_name_reported','measurement_basis','crop_name','column_context')).lower()
    if r['outcome_domain']=='Yield' and any(x in context for x in ('silage','forage','biomass yield','whole plant')):r.setdefault('quality_flags',[]).append('ambiguous_target_yield_non_grain_or_seed')
    if r.get('yield_basis') in ('economic_adjusted','equivalent'):r.setdefault('quality_flags',[]).append('ambiguous_target_yield_adjusted_or_equivalent')
    return r

def clean_cached(pid):
    folder=PILOT/'papers'/pid;b=read(folder/'source_bundle.json');inv=copy.deepcopy(read(folder/'inventory.json'))
    for k in ('experiments','treatment_arms','comparisons','assets','site_registry','stratum_registry','metric_registry'):
        for row in inv[k]:bind_provenance(row,b)
    leaves=list((folder/'text_parts').glob('*.json'))
    rows=[r for p in leaves for r in read(p)['observations']]
    rows += [r for r in read(folder/'merged_observations.json') if r.get('data_location_type')=='figure']
    cleaned=[]
    for raw in rows:
        row=copy.deepcopy(raw)
        for key in ('value_conflict','duplicate_observation_ids','duplicate_resolution_rule'):row.pop(key,None)
        row=normalize_row(row,inv);bind_provenance(row,b);scope_guard(row)
        assert all(row.get(k)==raw.get(k) for k in ('mean_value','uncertainty_value','independent_n'))
        cleaned.append(row)
    clean,dup=deduplicate(cleaned);pairs=build_pairs(pid,inv,clean)
    out=DEST/'papers'/pid;save(out/'inventory.json',inv);save(out/'observations.json',clean);save(out/'pairs.json',pairs);save(out/'deduplicated_source_rows.json',dup)
    return dict(paper_id=pid,observations=len(clean),deduplicated=len(dup),candidate_pairs=len(pairs),mean_pairs=sum(p['mean_tier_pass'] for p in pairs),weighted_pairs=sum(p['weighted_tier_pass'] for p in pairs),blockers=dict(collections.Counter(v for p in pairs for v in p['mean_blockers'])),esm_mass_layers=sorted({r['equivalent_soil_mass_Mg_ha'] for r in clean if r.get('equivalent_soil_mass_Mg_ha') is not None}))

def main():
    manifest=read(PILOT/'blind10_manifest.json')['papers'];paths=[PILOT/'papers'/p['paper_id']/n for p in manifest for n in ('inventory.json','source_bundle.json','merged_observations.json')];before={str(p):sha256(p) for p in paths}
    previous={r['paper_id']:r for r in read(PILOT/'delivery/paper_summary.json')};results=[]
    for paper in manifest:
        r=clean_cached(paper['paper_id']);r.update(previous_mean=previous[r['paper_id']]['mean_pairs'],previous_weighted=previous[r['paper_id']]['weighted_pairs']);results.append(r)
    jobs={j['job_id']:j for j in read(PILOT/'figure_jobs.json')};rebinding=[]
    for result in read(PILOT/'planning_results.json'):
        if result['status']=='complete' and mismatch_reported(result['data']):
            job=jobs[result['job_id']];b=read(PILOT/'papers'/job['paper_id']/'source_bundle.json');assets,audit=rebind_candidate(job,b)
            assert assets and {a['region_id'] for a in assets}!=set(job['region_ids'])
            rebinding.append(dict(paper_id=job['paper_id'],job_id=job['job_id'],**audit,visual_values_not_rerun=True))
    assert before=={str(p):sha256(p) for p in paths}
    summary=dict(previous_mean=sum(r['previous_mean'] for r in results),previous_weighted=sum(r['previous_weighted'] for r in results),mean_pairs=sum(r['mean_pairs'] for r in results),weighted_pairs=sum(r['weighted_pairs'] for r in results),papers=results,caption_rebindings=rebinding,api_calls=0,raw_numeric_values_changed=0,original_artifacts_sha256_unchanged=True,missing_text_not_fabricated=True,source_accuracy_verified=False,utc=utc())
    save(DEST/'summary.json',summary);save(DEST/'original_hashes.json',before);print(packed(summary))
if __name__=='__main__':main()
