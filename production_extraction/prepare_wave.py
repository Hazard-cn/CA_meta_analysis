import collections,concurrent.futures
from common import *
from sources import prepare_one

def main():
    OUT.mkdir(parents=True,exist_ok=True);PRODUCTION.mkdir(parents=True,exist_ok=True)
    gates={r['paper_id']:r['gate'] for r in read(BASE/'ingress_results.json')}
    pool=[{**r,'stage2_ingress':gates[r['paper_id']],'sample_design':gates[r['paper_id']].get('study_design_class',r['decision']['study_design_class'])} for r in read(STAGE1/'delivery/全部2789篇结构化判定.json') if r['cohort']=='main' and gates[r['paper_id']]['decision']=='retain']
    assert len(pool)==1874
    old50=read(ROOT/'reports/hybrid50_20261119/protocol.json')['papers'];old25=read(BASE/'blind25_manifest.json')['papers'];old10=read(PILOT/'blind10_manifest.json')['papers']
    ids={r.get('original_paper_id',r.get('paper_id')) for r in old50+old25+old10};hashes={r['pdf_sha256'] for r in old50+old25+old10}
    for i,r in enumerate(pool,1):r.update(production_id=f'CA{i:06d}',prior_test_cache=r['paper_id'] in ids or r['pdf_sha256'] in hashes)
    chosen=[r for r in pool if not r['prior_test_cache']][:100]
    assert len(chosen)==100 and len({r['pdf_sha256'] for r in chosen})==100
    policy=dict(wave_id='wave01',authorized_wave_ids=['wave01'],require_manifest=True,wave_size=100,
        full_vision_transport='Standard',vision_transport='Standard',model=MODEL,deepseek_effort='high',deepseek_concurrency=12,openai_concurrency=6,
        wave_deepseek_cap_cny=60,wave_openai_cap_usd=8,deepseek_per_paper_max_calls=20,deepseek_per_paper_cap_cny=1.2,
        prefer_offpeak=True,full_deepseek_soft_cny=800,full_deepseek_hard_cny=1000,full_openai_soft_usd=90,full_openai_hard_usd=100,
        stop_after_wave=True,remaining_waves_authorized=False,seed=2026112405,maximum_figure_rebind_retries=1)
    if (OUT/'wave_manifest.json').exists():assert [r['paper_id'] for r in read(OUT/'wave_manifest.json')['papers']]==[r['paper_id'] for r in chosen]
    else:save(OUT/'wave_manifest.json',dict(papers=chosen,pool_size=1874,selection='first 100 in accepted main-cohort order excluding all previous development/test PDFs; no resampling',excluded_prior_tests=sum(r['prior_test_cache'] for r in pool),counts=dict(collections.Counter(r['sample_design'] for r in chosen)),utc=utc()))
    save(OUT/'run_policy.json',policy);save(PRODUCTION/'run_policy.json',policy);save(PRODUCTION/'pool_registry.json',pool)
    save(ROOT/'config/production_extraction.json',dict(active_wave='wave01',active_run_dir=str(OUT),production_store=str(PRODUCTION),full_vision_transport='Standard',deepseek_concurrency=12,openai_concurrency=6,authorized_wave_ids=['wave01'],auto_dispatch_remaining_waves=False))
    oldpolicy=read(PILOT/'run_policy.json')
    if not (OUT/'pilot_policy_before_production_authorization.json').exists():save(OUT/'pilot_policy_before_production_authorization.json',oldpolicy)
    oldpolicy.update(full_vision_transport='Standard',deepseek_per_paper_max_calls=20,deepseek_per_paper_cap_cny=1.2)
    save(PILOT/'run_policy.json',oldpolicy)
    results=[]
    def one(p):
        try:
            b=prepare_one(p);return dict(paper_id=p['paper_id'],status='ready',sources=len(b['sources']),figures=sum(a['kind']=='figure' for a in b['assets']))
        except Exception as exc:return dict(paper_id=p['paper_id'],status='error',error=type(exc).__name__+': '+str(exc)[:400])
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        for future in concurrent.futures.as_completed([executor.submit(one,p) for p in chosen]):
            results.append(future.result());save(OUT/'source_preparation.json',dict(done=len(results),total=100,papers=results,utc=utc()))
    Budget();print(packed(dict(statuses=dict(collections.Counter(r['status'] for r in results)),policy=policy)))
if __name__=='__main__':main()
