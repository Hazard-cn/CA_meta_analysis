from common import *
from semantics import normalize_row,validate_locations
from gate import build_pairs,deduplicate
from provenance import bind_provenance
def main():
    pid=read(OUT/'run_policy.json')['diagnostic_papers']['semantic_pairing'];folder=REPAIR/'papers'/pid;inv=read(folder/'inventory.json');bundle=read(folder/'source_bundle.json');old=read(folder/'text_observations.json')
    rows=[]
    for r in old:
        r=normalize_row(r,inv,legacy=True);bind_provenance(r,bundle);rows.append(r)
    validate_locations(rows,inv);clean,dups=deduplicate(rows);pairs=build_pairs(pid,inv,clean)
    assert all(a['mean_value']==b['mean_value'] and a['uncertainty_value']==b['uncertainty_value'] for a,b in zip(old,rows))
    result={'paper_id':pid,'old_mean_pairs':0,'new_candidate_pairs':len(pairs),'mean_pairs':sum(p['mean_tier_pass'] for p in pairs),'weighted_pairs':sum(p['weighted_tier_pass'] for p in pairs),'api_calls':0,'source_numbers_changed':False,'site_treatment_code_violations':0,'source_accuracy_verified':False}
    save(OUT/'diagnostics/semantic_pairs.json',pairs);save(OUT/'diagnostics/semantic_observations.json',rows);save(OUT/'diagnostics/semantic_regression.json',result);print(packed(result));assert result['mean_pairs']>0
if __name__=='__main__':main()
