"""Freeze deterministic development manifests, no sealed draw and no API calls."""
import random
from collections import defaultdict
from pathlib import Path
from .util import ROOT,RUN,STEP2,PAIRING_REPORT,read,write,sha256
from .identity_sources import IdentitySources

def main():
    sources=IdentitySources();facts=sources.facts;mapping=read(STEP2/'final_pipeline_map.json')['papers']
    items={r['paper_id']:{'paper_id':r['paper_id'],'replay_folder':r['final_paper_folder']} for r in mapping}
    def save(name,rows):
        resolved=sources.manifest({'papers':rows});data={'papers':[{k:v for k,v in p.items() if k!='identity'} for p in resolved]}
        write(PAIRING_REPORT/'manifests'/(name+'.json'),data)
    save('cohort1a',[{'paper_id':pid,'replay_folder':str(RUN/'papers'/pid)} for pid in facts['v6_completed_ids']])
    save('saved_response',[{'paper_id':'S1f8e7bc3373f697b','replay_folder':str(RUN/'papers/S1f8e7bc3373f697b')}])
    save('cohort1b',list(items.values()))
    save('cohort1a_ocr',[items[pid] for pid in facts['v6_completed_ids']])
    tableids=[r['paper_id'] for r in facts['step2_final_runs'] if r['has_usable_saved_table']]
    save('cohort1b_ocr',[items[pid] for pid in tableids])
    c2=[*facts['intersections']['a'],'Sdb46928b97acb65d','Sada3fd692a67159a','Sf6123a232d4dac01']
    save('cohort2',c2)
    strata=defaultdict(list)
    for pid in facts['intersections']['d']:
        paper=sources.resolve(pid);outcomes=paper['identity']['pool'][0].get('decision',{}).get('target_outcomes',[]) if paper['identity']['pool'] else []
        strata['+'.join(sorted(outcomes)) or 'unclear'].append(pid)
    rng=random.Random(20261205)
    for members in strata.values():members.sort();rng.shuffle(members)
    selected=[]
    while len(selected)<20:
        for key in sorted(strata):
            if strata[key] and len(selected)<20:selected.append(strata[key].pop())
    branches=['S000e12fbcde082ca','S2db954b17600fa84']
    for branch in ('A','B'):
        available=sorted(f['paper_id'] for f in facts['figures'] if f['source_branch']==branch and f['paper_id'] not in selected+branches)
        branches+=rng.sample(available,2)
    save('cohort3_seeded',selected+branches);save('cohort3_full',facts['intersections']['d'])
    write(PAIRING_REPORT/'cohort3_selection.json',{'seed':20261205,'stratification':'screening target_outcomes exact combination; round-robin shuffled strata',
        'seeded20':selected,'branches6':branches,'selected26':selected+branches,'full352':facts['intersections']['d']})
    write(PAIRING_REPORT/'dev_used_hashes.json',{'seed':20261205,'sealed_set_drawn':False,
        'exclude_these_hashes_and_trial_families_from_future_sealed_draws':True,
        'papers':[{'paper_id':p,'pdf_sha256':sources.resolve(p)['pdf_sha256'],'aliases':sources.resolve(p)['aliases'],
                   'trial_family_status':'requires_family_resolution_before_future_sealed_draw'} for p in sorted(set(c2+selected+branches+facts['intersections']['d']))]})
    print({'cohort1a':20,'cohort1b':30,'cohort1b_ocr':len(tableids),'cohort2':len(c2),'cohort3_seeded':26,'cohort3_full':352})
if __name__=='__main__':main()
