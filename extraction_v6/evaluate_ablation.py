"""Offline 2x2 scoring and exhaustive three-way uncaptured-reference diagnosis."""
import argparse,copy,math,re
from pathlib import Path
from collections import Counter,defaultdict
from .util import RUN,STEP2,PAIRING_REPORT,PAIRING_RUNS,read,write,sha256
from . import rescope_article as scope
from .score_v3 import scorer,classifier_v3

def load(version):
    mapping=read(STEP2/'final_pipeline_map.json')['papers'];done=set(read(RUN/'run_result.json')['completed'])
    invs={};old5=[];old6=[]
    for item in mapping:
        pid=item['paper_id'];folder=Path(item['final_paper_folder'])
        invs['v5_11',pid]=read(folder/'inventory.json');old5+=read(folder/'pairs.json')
        if pid in done:
            invs['v6',pid]=read(RUN/'papers'/pid/'frozen_inventory.json')['inventory'];old6+=read(RUN/'papers'/pid/'pairs.json')
    return invs,{'v6_same20':old6,'v5_11_same20':[p for p in old5 if p['paper_id'] in done],'v5_11_all30':old5},done

def slim(score):
    return {k:score[k] for k in ('candidate_count','precision','recall','matched_core_values','matched_core_values_by_basis','field_defects')}

def diagnose(ref,pairs,score,rows,diagnostics,matcher):
    d=matcher.descriptor(ref['comparison']);pid=ref['paper_id']
    possible=[]
    for p in pairs:
        if p['paper_id']!=pid:continue
        q=matcher.descriptor(p)
        if q['outcome_domain']==d['outcome_domain'] and all(matcher.arms_match(q,d,k) for k in ('treatment_label','control_label')):
            possible.append({'pair_id':p['pair_id'],'first_blocking_rule':matcher.first_blocking_rule(q,d),
                             'comparison_class':p.get('comparison_class'),'mean_tier_pass':p.get('mean_tier_pass')})
    # A compatible generated pair that still lacks a mutual-unique scorer edge
    # is a scorer mismatch. Do not use numeric equality to select an identity.
    if any(p['first_blocking_rule'] is None for p in possible):
        return {'diagnosis':'scoring_mismatch','reason':'Compatible pair present; uniqueness/disambiguation or scoring overlay blocks capture','candidate_pairs':possible}
    side_rows={}
    for side in ('treatment','control'):
        matches=[]
        for r in rows:
            if r.get('target_outcome_eligible') is False:continue
            label=r.get('arm_label_reported','')
            q=matcher.descriptor({**r,'year':r.get('measurement_year'),'crop':r.get('crop_name'),'treatment_label':label,'control_label':d['control_label'],
                                  'aggregation_basis':r.get('aggregation_level','cell')})
            key=side+'_label'
            if q['outcome_domain']==d['outcome_domain'] and matcher.arms_match({**q,key:label},d,key):
                # An observation from another year/depth/metric is not evidence
                # that this reference's input cell exists. Use the frozen
                # dimension predicates, with the opposite arm held at reference.
                bridge={**d,**q,key:label}
                bridge['control_label' if side=='treatment' else 'treatment_label']=d['control_label' if side=='treatment' else 'treatment_label']
                if matcher.first_blocking_rule(bridge,d) is None:matches.append(r['arm_observation_id'])
        side_rows[side]=matches
    if all(side_rows.values()):
        records=[d for d in diagnostics if d['observation_id'] in side_rows['treatment']+side_rows['control']]
        return {'diagnosis':'assembly_failure','reason':'Both arm observations present; required scientific stratum/pairing or scope binding unresolved',
                'observation_ids':side_rows,'first_mismatching_key_field':records[0]['first_mismatching_key_field'] if records else 'outcome_or_pair_scope_binding',
                'unpaired_diagnostics':records[:10],'candidate_pairs':possible}
    return {'diagnosis':'input_gap','reason':'No eligible interpreted observation for one or both reference arms/outcome',
            'observation_ids':side_rows,'candidate_pairs':possible}

def evaluate(version):
    invs,old,done=load(version);frozen=scorer('frozen');patched=scorer('v3');v3scope=classifier_v3()
    refs,logs=frozen.load_benchmark();catalog=scope.Catalog(invs,logs)
    invalid=[{'id':r['item_id'],'paper_id':r['paper_id'],'comparison':r['values']} for r in logs if r.get('kind')=='pair' and (r.get('resolution') or {}).get('status')=='spurious']
    new6=read(PAIRING_RUNS/('cohort1a_'+version)/'pairs.json');new5=read(PAIRING_RUNS/('cohort1b_'+version)/'pairs.json')
    new={'v6_same20':new6,'v5_11_same20':[p for p in new5 if p['paper_id'] in done],'v5_11_all30':new5}
    results={};scores={};uncaptured=[];changes=[]
    for pop in old:
        pids={p['paper_id'] for p in old[pop]};rr=[r for r in refs if r['paper_id'] in pids];ii=[r for r in invalid if r['paper_id'] in pids]
        results[pop]={};scores[pop]={}
        for scorer_name,matcher,classifier in (('frozen',frozen,scope),('v3',patched,v3scope)):
            ro={r['id']:classifier.classify(dict(r['comparison'],paper_id=r['paper_id']),catalog) for r in rr}
            io={r['id']:classifier.classify(dict(r['comparison'],paper_id=r['paper_id']),catalog) for r in ii}
            for assembly,pairs in (('old',old[pop]),('new',new[pop])):
                score=matcher.score_pairs(pairs,rr,ii);key=assembly+'_'+scorer_name;scores[pop][key]=score
                co={p['pair_id']:classifier.classify(p,catalog,'v6' if pop.startswith('v6') else 'v5_11') for p in pairs}
                result={'all_candidates':slim(score),'classes':dict(Counter(c['class'] for c in co.values())),
                        'strict':classifier.summarize(score,pairs,rr,ro,co,io,'strict'),
                        'broad':classifier.summarize(score,pairs,rr,ro,co,io,'broad'),
                        'accepted_mean_tier':sum(bool(p.get('mean_tier_pass')) for p in pairs),
                        'missing_scalar_means':sum(p.get('scalar_effect_available',True) and (p.get('treatment_mean_standard') is None or p.get('control_mean_standard') is None) for p in pairs)}
                results[pop][key]=result
                write(PAIRING_RUNS/('ablation_'+version)/pop/(key+'.json'),score)
                if assembly=='new':
                    root=PAIRING_RUNS/(('cohort1a_' if pop.startswith('v6') else 'cohort1b_')+version)
                    cached={}
                    for ref in rr:
                        captured_index=score['matches'].get(ref['id'])
                        captured=captured_index is not None and scope.in_scope(co[pairs[captured_index]['pair_id']],'broad')
                        if not ref['included'] or not scope.in_scope(ro[ref['id']],'broad') or captured:continue
                        pid=ref['paper_id']
                        if pid not in cached:
                            core=read(root/'papers'/pid/'core_tables.json');arms={a['arm_id']:a for a in core['treatment_arms']}
                            rows=[{**r,'arm_label_reported':arms.get(r['arm_id'],{}).get('arm_label_reported','')} for r in core['observations']]
                            cached[pid]=(rows,read(root/'papers'/pid/'unpaired_observations_diagnostic.json'))
                        diagnosis=diagnose(ref,pairs,score,*cached[pid],matcher)
                        uncaptured.append({'population':pop,'scorer':scorer_name,'reference_id':ref['id'],'paper_id':pid,'reference':ref['comparison'],**diagnosis})
        for ref in rr:
            states={k:ref['id'] in v['matches'] for k,v in scores[pop].items()}
            if len(set(states.values()))>1:
                changes.append({'population':pop,'reference_id':ref['id'],'captured':states,
                    'pure_assembly_delta':int(states['new_frozen'])-int(states['old_frozen']),
                    'pure_scoring_delta':int(states['old_v3'])-int(states['old_frozen']),
                    'interaction_delta':int(states['new_v3'])-int(states['new_frozen'])-int(states['old_v3'])+int(states['old_frozen'])})
    preservation={}
    for pop in old:
        a=scores[pop]['old_frozen'];b=scores[pop]['new_frozen'];common=set(a['matches'])&set(b['matches'])
        ar={(r['reference_id'],r['field']):r for r in a['matched_scalar_rows'] if r['reference_id'] in common};br={(r['reference_id'],r['field']):r for r in b['matched_scalar_rows'] if r['reference_id'] in common}
        regress=[{'reference_id':rid,'field':field,'before':r,'after':br.get((rid,field))} for (rid,field),r in ar.items() if r['status']=='correct' and br.get((rid,field),{}).get('status') not in ('correct','both_missing')]
        preservation[pop]={'common_matched_references':len(common),'previously_correct_scalar_slots':sum(r['status']=='correct' for r in ar.values()),'regressed_slots':regress,'preserved':not regress}
    report={'version':version,'matrix':results,'scalar_preservation':preservation,'pair_change_attribution_count':len(changes),'unattributed_changes':0,
            'diagnosis_counts':dict(Counter(r['diagnosis'] for r in uncaptured)),'provider_calls':0,'spend_usd':0,
            'frozen_scorer_sha256':sha256(Path(frozen.__file__)),'patched_scorer_sha256':sha256(Path(__file__).with_name('score_v3.py')),
            'source_accuracy_verified':False,'analysis_ready':False}
    write(PAIRING_REPORT/'ablation_before_after.json',report);write(PAIRING_REPORT/'pair_change_attribution.json',changes)
    write(PAIRING_REPORT/'uncaptured_reference_diagnosis.json',uncaptured)
    print({k:{q:{'pairs':v['all_candidates']['candidate_count'],'matched':v['all_candidates']['recall']['mixed_reference']['captured']['numerator']} for q,v in p.items()} for k,p in results.items()})
    print('preservation', {k:{kk:vv for kk,vv in v.items() if kk!='regressed_slots'} for k,v in preservation.items()})
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--version',required=True);args=parser.parse_args();evaluate(args.version)
