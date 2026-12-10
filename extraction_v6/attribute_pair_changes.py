"""Account for every old/new candidate using observation provenance, not values."""
import argparse
from collections import Counter,defaultdict
from .evaluate_ablation import load
from .util import PAIRING_REPORT,PAIRING_RUNS,read,write,sha256
from .canonical import key_values

def key(p):
    ids=[]
    for side in ('treatment','control'):
        members=p.get(side+'_repeated_measurements',[])
        ids.append(members[0]['observation_id'] if len(members)==1 else p[side+'_observation_id'])
    return (p['paper_id'],*ids)

def attribute(version):
    _,old,done=load(version);summary={}
    for pop,previous in old.items():
        root=PAIRING_RUNS/(('cohort1a_' if pop.startswith('v6') else 'cohort1b_')+version)
        new=read(root/'pairs.json');new=[p for p in new if pop!='v5_11_same20' or p['paper_id'] in done]
        oldkeys=defaultdict(list);newkeys=defaultdict(list)
        for p in previous:oldkeys[key(p)].append(p)
        for p in new:newkeys[key(p)].append(p)
        records=[];cache={}
        for p in previous:
            pid=p['paper_id'];partner=newkeys.get(key(p),[])
            if partner:
                differences=sorted(k for k in p.keys()|partner[0].keys() if p.get(k)!=partner[0].get(k))
                records.append({'side':'old','pair_id':p['pair_id'],'status':'retained','new_pair_ids':[q['pair_id'] for q in partner],
                    'rule':'single_date_scalar_restored' if not p.get('scalar_effect_available',True) and partner[0].get('scalar_effect_available',True) else 'same_observation_endpoints','changed_fields':differences});continue
            if pid not in cache:
                folder=root/'papers'/pid
                core=read(folder/'core_tables.json');rows={r['arm_observation_id']:r for r in core['observations']}
                diagnostics={r['observation_id']:r for r in read(folder/'unpaired_observations_diagnostic.json')}
                cache[pid]=(rows,diagnostics,read(folder/'excluded_contrasts.json'),read(folder/'pairing_observations.json'))
            rows,diag,excluded,selected=cache[pid];ids=[p['treatment_observation_id'],p['control_observation_id']]
            for side in ('treatment','control'):
                ids.extend(r.get('observation_id') for r in p.get(side+'_repeated_measurements',[]) if r.get('observation_id'))
            rowrules=[{'id':rid,'rule':rows[rid].get('scope_exclusion_rule')} for rid in ids if rid in rows and rows[rid].get('target_outcome_eligible') is False]
            contrasts=[c for c in excluded if set(c.get('arm_ids') or [c.get('treatment_arm_id'),c.get('control_arm_id')])=={p['treatment_arm_id'],p['control_arm_id']}]
            blocks=[{'block_id':r['arm_observation_id'],'member_ids':r['block_member_observation_ids']} for r in selected if r.get('block_member_observation_ids') and set(ids)&set(r['block_member_observation_ids'])]
            diagnostics=[diag[rid] for rid in ids if rid in diag]
            endpoints=key(p)[1:];direct_difference=None
            if all(rid in rows for rid in endpoints):
                a,b=[key_values(rows[rid]) for rid in endpoints];different=[k for k in a if a[k]!=b[k]]
                if different:direct_difference={'first_mismatching_key_field':different[0],'fields':{k:[a[k],b[k]] for k in different}}
            rule='outcome_crop_or_timing_exclusion' if rowrules else 'contrast_exclusion' if contrasts else 'repeated_measures_collapsed' if blocks else 'scientific_key_or_comparison_binding' if diagnostics or direct_difference else 'old_block_identity_replaced' if any(str(rid).startswith('block:') for rid in ids) else 'canonical_identity_or_duplicate_selection'
            records.append({'side':'old','pair_id':p['pair_id'],'status':'removed_or_collapsed','rule':rule,'source_observation_ids':ids,
                'row_exclusions':rowrules,'contrast_exclusions':contrasts,'repeated_blocks':blocks,'unpaired_diagnostics':diagnostics,'direct_endpoint_key_mismatch':direct_difference})
        for p in new:
            prior=oldkeys.get(key(p),[])
            records.append({'side':'new','pair_id':p['pair_id'],'status':'retained' if prior else 'added','old_pair_ids':[q['pair_id'] for q in prior],
                'rule':'same_observation_endpoints' if prior else 'new_deterministic_comparison_or_normalized_join',
                'source_observation_ids':[p['treatment_observation_id'],p['control_observation_id']],
                'comparison_class':p['comparison_class'],'scientific_pairing_blockers':p['scientific_pairing_blockers']})
        path=PAIRING_RUNS/('ablation_'+version)/pop/'assembly_pair_changes.json';write(path,records)
        summary[pop]={'old_pairs':len(previous),'new_pairs':len(new),'accounted_old_records':sum(r['side']=='old' for r in records),
            'accounted_new_records':sum(r['side']=='new' for r in records),'statuses':dict(Counter(r['side']+':'+r['status'] for r in records)),
            'rules':dict(Counter(r['side']+':'+r['rule'] for r in records)),'path':str(path),'sha256':sha256(path)}
    write(PAIRING_REPORT/'assembly_pair_change_accounting.json',summary);print(summary)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--version',required=True);attribute(p.parse_args().version)
