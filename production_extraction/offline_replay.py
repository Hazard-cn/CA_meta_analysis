"""No client construction and no HTTP calls. Replay immutable cached records."""
import copy,csv,json,time
from collections import Counter
from common import BASE,OUT,read,save,sha256,utc,packed
from provenance import bind_provenance
from strata import infer_stratum
from gate import build_pairs,deduplicate

def csv_write(path,rows,base=()):
    path.parent.mkdir(parents=True,exist_ok=True);keys=list(dict.fromkeys(list(base)+[k for r in rows for k in r]))
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=keys);w.writeheader()
        for r in rows:w.writerow({k:packed(v) if isinstance(v,(dict,list)) else v for k,v in r.items()})

def numbers(rows):
    fields=['arm_observation_id','mean_value','uncertainty_value','uncertainty_type','independent_n','is_change_score','is_baseline_zero','reading_interval_low','reading_interval_high']
    return packed([{k:r.get(k) for k in fields} for r in rows])

def main():
    assert (OUT/'STOP_NEW_REQUESTS').exists();start=time.monotonic();dest=OUT/'step1_offline';dest.mkdir(exist_ok=True)
    baseline=read(BASE/'delivery/25篇逐篇完整盘点.json');old={r['paper_id']:r for r in baseline};stats=[];pairs=[];observations=[];source_checks=[];manager=[]
    for paper in read(BASE/'blind25_manifest.json')['papers']:
        pid=paper['paper_id'];p=BASE/'papers'/pid;bundle=read(p/'source_bundle.json');raw=[]
        for name in ['text_observations.json','figure_observations.json']:
            if (p/name).exists():raw.extend(read(p/name));source_checks.append({'path':str(p/name),'sha256':sha256(p/name)})
        before=numbers(raw);inv=read(p/'inventory.json') if (p/'inventory.json').exists() else None
        if inv:
            for group in ['experiments','treatment_arms','comparisons','assets']:
                for r in inv[group]:bind_provenance(r,bundle)
            bind_provenance(inv['paper'],bundle)
        for r in raw:bind_provenance(r,bundle);infer_stratum(r,bundle)
        assert numbers(raw)==before,'Scientific values and labels must not be rewritten in offline replay'
        clean,dups=deduplicate(raw);pp=build_pairs(pid,inv,clean) if inv else [];pairs.extend(pp);observations.extend(clean)
        if inv:
            arm={r['arm_id']:r for r in inv['treatment_arms']}
            manager.extend({**r,'treatment_management':arm[r['treatment_arm_id']]['management'],'control_management':arm[r['control_arm_id']]['management']} for r in pp)
            save(dest/'papers'/pid/'inventory.json',inv)
        save(dest/'papers'/pid/'observations.json',clean)
        stats.append({'paper_id':pid,'title':paper['title'],'study_design_class':paper['sample_design'],'old_candidate_pairs':old[pid]['candidate_pairs'],'candidate_pairs':len(pp),'old_mean_pairs':old[pid]['mean_tier_pairs'],'mean_pairs':sum(r['mean_tier_pass'] for r in pp),'old_weighted_pairs':old[pid]['weighted_tier_pairs'],'weighted_pairs':sum(r['weighted_tier_pass'] for r in pp),'distinct_source_sites':len({r['site_id'] for r in clean if r.get('site_id')}),'unresolved_site_rows':sum(r.get('pair_stratum_status')=='unresolved_multisite' for r in clean),'weighted_blockers':dict(Counter(x for r in pp for x in r['weighted_blockers']))})
    csv_write(dest/'25篇离线回放盘点.csv',stats);csv_write(dest/'一级配对.csv',pairs);csv_write(dest/'management_joined.csv',manager)
    save(dest/'pairs.json',pairs);save(dest/'observations.json',observations);save(dest/'papers.json',stats);save(dest/'source_receipt_hashes.json',source_checks)
    summary={'utc':utc(),'old_mean_pairs':137,'old_weighted_pairs':0,'new_mean_pairs':sum(r['mean_pairs'] for r in stats),'new_weighted_pairs':sum(r['weighted_pairs'] for r in stats),'old_candidate_pairs':sum(r['old_candidate_pairs'] for r in stats),'new_candidate_pairs':len(pairs),'papers_with_mean':sum(r['mean_pairs']>0 for r in stats),'papers_with_weighted':sum(r['weighted_pairs']>0 for r in stats),'new_api_calls':0,'new_api_cost_cny':0,'scientific_values_unchanged':True,'source_receipts_unchanged':all(sha256(r['path'])==r['sha256'] for r in source_checks),'seconds':time.monotonic()-start,'full_batch_frozen':True,'source_accuracy_verified':False,'analysis_ready':False}
    save(dest/'summary.json',summary);print(packed(summary))

if __name__=='__main__':main()
