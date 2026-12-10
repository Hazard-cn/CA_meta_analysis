import random,collections
from common import *
from sources import prepare_one
from full_budget_guard import FullBatchBudget,FullDeepSeekBudget
def main():
    policy=read(OUT/'run_policy.json');old50=read(ROOT/'reports/hybrid50_20261119/protocol.json')['papers'];old25=read(BASE/'blind25_manifest.json')['papers'];ids={r['original_paper_id'] for r in old50}|{r['paper_id'] for r in old25};hashes={r['pdf_sha256'] for r in old50+old25}
    gates={r['paper_id']:r['gate'] for r in read(BASE/'ingress_results.json')};pool=[r for r in read(STAGE1/'delivery/全部2789篇结构化判定.json') if r['cohort']=='main' and gates[r['paper_id']]['decision']=='retain'];assert len(pool)==1874
    eligible=[{**r,'stage2_ingress':gates[r['paper_id']],'sample_design':gates[r['paper_id']].get('study_design_class',r['decision']['study_design_class'])} for r in pool if r['paper_id'] not in ids and r['pdf_sha256'] not in hashes]
    rng=random.Random(policy['seed']);chosen=[]
    for kind,n in policy['sample_strata'].items():chosen+=rng.sample(sorted([r for r in eligible if r['sample_design']==kind],key=lambda r:r['paper_id']),n)
    rng.shuffle(chosen);assert len({r['pdf_sha256'] for r in chosen})==10
    manifest={'papers':chosen,'seed':policy['seed'],'pool_size':1874,'sample_counts':dict(collections.Counter(r['sample_design'] for r in chosen)),'old50_and25_id_overlap':0,'old50_and25_sha256_overlap':0,'frozen_utc':utc(),'full_batch_authorized':False,'performance_based_resampling':False}
    if (OUT/'blind10_manifest.json').exists():assert [r['paper_id'] for r in read(OUT/'blind10_manifest.json')['papers']]==[r['paper_id'] for r in chosen]
    else:save(OUT/'blind10_manifest.json',manifest)
    results=[]
    for r in chosen:
        try:b=prepare_one(r);results.append({'paper_id':r['paper_id'],'status':'ready','sources':len(b['sources']),'tables':sum(a['kind']=='table' for a in b['assets']),'regions':sum(a['kind']=='figure' for a in b['assets'])})
        except Exception as e:results.append({'paper_id':r['paper_id'],'status':'error','error':str(e)[:400]})
    save(OUT/'source_preparation.json',results)
    FullBatchBudget(OUT/'full_pool_ledgers/openai_usd.sqlite');FullDeepSeekBudget(OUT/'full_pool_ledgers/deepseek_cny.sqlite')
    print(packed({'counts':manifest['sample_counts'],'source_preparation':results}))
if __name__=='__main__':main()
