"""Ten source-bound examples, including blocked and excluded outcomes."""
import argparse
from collections import Counter
from pathlib import Path
from .util import PAIRING_REPORT,PAIRING_RUNS,read,write,sha256

def dereference(data,pointer):
    for token in pointer.strip('/').split('/'):
        token=token.replace('~1','/').replace('~0','~');data=data[int(token)] if isinstance(data,list) else data[token]
    return data

def trace(version):
    cases=[('Sc5eb304a94180de2','cohort2_a','OCR Table 5 and repeated soil water',lambda p:p['outcome_domain']=='SOC' and p['treatment_mean_raw']==13.6 and p['control_mean_raw']==9.0),
           ('Sef44fa3cc8033931','cohort2_a','Volumetric water, decimal depths, unreadable points',lambda p:p['outcome_domain']=='SWC'),
           ('Se992460313dc4a39','cohort2_b','Small plots and monitoring wells',lambda p:p['experiment_id']=='exp_small_plots' and p['outcome_domain']=='Yield'),
           ('S090ab73603784e97','cohort1a','Single-date scalar preservation',lambda p:p['timepoint_scope']=='single_date_in_season'),
           ('S1b3156db45ccf1bc','cohort1a','Experiment replication fallback',lambda p:p['treatment_n']==3),
           ('Sb51318968ecd4dcb','cohort1a','Three sampled blocks of four',lambda p:p['treatment_n']==3),
           ('S68dd3c8c4391f05a','cohort1b','Year duplicate and multi-year scorer',lambda p:p['outcome_domain']=='Yield' and p['year']=='2004'),
           ('Sdb46928b97acb65d','cohort2_b','Weather exclusion with separately retained table evidence',lambda p:True),
           ('S5247d77f1c0e6cf1','cohort3_seeded','Seeded uncached OCR table',lambda p:True),
           ('S2ef239e4c43ee6bb','cohort3_seeded','Seeded explicit-mean figure',lambda p:True)]
    out=[]
    for pid,suite,title,predicate in cases:
        folder=PAIRING_RUNS/(suite+'_'+version)/'papers'/pid;core=read(folder/'core_tables.json');pairs=read(folder/'pairs.json')
        selected=read(folder/'pairing_observations.json');byid={r['arm_observation_id']:r for r in selected};allrows={r['arm_observation_id']:r for r in core['observations']}
        pair=next((p for p in pairs if predicate(p)),None);chain=[]
        excluded=read(folder/'excluded_contrasts.json');unpaired=read(folder/'unpaired_observations_diagnostic.json')
        bindings=[(side,byid[pair[side+'_observation_id']]) for side in ('treatment','control')] if pair else []
        if not pair:
            for contrast in excluded:
                if not contrast.get('comparison_id'):continue
                possible=[(side,next((r for r in core['observations'] if r['arm_id']==contrast.get(side+'_arm_id')),None)) for side in ('treatment','control')]
                if all(r for _,r in possible):bindings=possible;break
        for side,row in bindings:
            if row.get('repeated_measurements'):row=allrows[row['repeated_measurements'][0]['observation_id']]
            artifact=row.get('source_artifact');locator=row.get('source_point_locator') or row.get('source_cell_binding');raw=None
            if row.get('source_point_locator'):
                raw=dereference(read(artifact),row['source_point_locator'])
                assert raw==row['source_point_raw']
            elif row.get('source_cell_binding'):raw=row['source_cell_binding']
            else:
                candidates=[p for p in row.get('provenance',[]) if p.get('source_artifact')]
                artifact=candidates[0]['source_artifact'] if candidates else None
                locator=row.get('visual_locator') or row.get('value_raw') or row.get('cell_id')
                raw=row.get('replay_original_record')
            chain.append({'side':side,'pdf_sha256':row['source_pdf_sha256'],'artifact_path':artifact,
                'artifact_sha256':sha256(artifact) if artifact and Path(artifact).is_file() else None,
                'locator':locator,'raw':raw,'observation':row,'pair_id':pair['pair_id'] if pair else None,
                'binding_status':'paired_candidate' if pair else 'source_observation_in_excluded_comparison'})
        scorelinks=[]
        for pop in ('v6_same20','v5_11_same20','v5_11_all30'):
            root=PAIRING_RUNS/('ablation_'+version)/pop
            for scorer in ('frozen','v3'):
                path=root/('new_'+scorer+'.json')
                if not path.exists():continue
                score=read(path)
                for rid,detail in score.get('match_details',{}).items():
                    if rid.startswith(pid+':'):
                        scorelinks.append({'population':pop,'scorer':scorer,'reference_id':rid,'detail':detail,'artifact':str(path)})
        flog=read(folder/'figure_ingestion_log.json');tlog=read(folder/'table_interpretation_flags.json')
        if not chain:
            for figure in flog.get('figures',[]):
                if figure['points']:
                    point=figure['points'][0]
                    chain.append({'side':'excluded_input','artifact_path':figure['path'],'artifact_sha256':sha256(figure['path']),
                        'locator':point['locator'],'raw':dereference(read(figure['path']),point['locator']),
                        'observation':None,'pair_id':None,'binding_status':point['status']})
                    break
            if not chain and tlog.get('tables'):
                table=tlog['tables'][0]
                chain.append({'side':'withheld_table','artifact_path':table.get('artifact_path'),'artifact_sha256':table.get('artifact_sha256'),
                    'locator':table['table_id'],'raw':None,'observation':None,'pair_id':None,'binding_status':table.get('flag') or table['status']})
        supplementary={}
        if pid=='Sc5eb304a94180de2':
            supplementary={'correct_source_note':'F2 is aggregate mean weight diameter, outside target outcomes. F4 is soil water.',
                'repeated_blocks':[p for p in pairs if p.get('timepoint_scope')=='repeated_measures'],
                'forbidden_13_6_vs_8_0_pairs':[p for p in pairs if p['treatment_mean_raw']==13.6 and p['control_mean_raw']==8.0],
                'table5_status':'Raw 13.6/9.0 retained and paired as a candidate; mean and n tiers withheld for unclear_management.'}
        elif pid=='Sef44fa3cc8033931':
            supplementary={'unreadable_count':sum(r.get('mean_status')=='unreadable' for r in core['observations']),
                'decimal_depths':sorted({(r.get('soil_depth_top_cm'),r.get('soil_depth_bottom_cm')) for r in core['observations'] if r.get('unit_reported')=='%'}),
                'unreadable_example':next((r for r in core['observations'] if r.get('mean_status')=='unreadable'),None)}
        elif pid=='Se992460313dc4a39':
            supplementary={'experiments':core['experiments'],'large_plot_pairs':[{'pair_id':p['pair_id'],'n':[p['treatment_n'],p['control_n']],'flags':p['flag_codes']} for p in pairs if p['experiment_id']=='exp_large_plots'],
                'figure_F5_status':'Unresolved composite arm labels are logged before pairing; nitrate is outside target outcomes. No monitoring-well n enters an accepted pair.'}
        elif pid=='Sb51318968ecd4dcb':
            supplementary['subset_observations']=[r for r in core['observations'] if r.get('n_resolution_rule')=='R06_subset_sampled_blocks']
        elif pid=='S68dd3c8c4391f05a':
            supplementary={'normalized_timepoint_rows':[{'id':r['arm_observation_id'],'before':r.get('normalization_original',{}).get('timepoint_within_year'),'after':r.get('timepoint_within_year'),'year':r['measurement_year']} for r in core['observations'] if r.get('normalization_original',{}).get('timepoint_within_year')!=r.get('timepoint_within_year')],
                'year_pair_counts':dict(Counter(p['year'] for p in pairs)),
                'scorer_note':'Per-reference links below separate assembly matches and patched multi-year/uniqueness scoring; neither total added pairs nor all capture gains are attributed solely to the timepoint normalization.'}
        elif pid=='Sdb46928b97acb65d':
            weather=[]
            for fig in flog['figures']:
                item=next((p for p in fig['points'] if p['status']=='WEATHER_CONTEXT_ONLY'),None)
                if item:
                    weather.append({'artifact':fig['path'],'sha256':fig['sha256'],'locator':item['locator'],'raw':dereference(read(fig['path']),item['locator']),'status':item['status'],'observation':None,'pair':None})
            supplementary={'weather_source_examples':weather,'weather_point_count':flog['counts'].get('WEATHER_CONTEXT_ONLY',0),
                'weather_figure_pairs':sum(p['treatment_source_type']=='figure' or p['control_source_type']=='figure' for p in pairs),
                'table_pairs':len(pairs),'contract_contradiction':'The archived paper also has actual table yield. Weather-only means zero weather-derived pairs; the whole-paper zero-pair expectation conflicts with these saved tables.'}
        out.append({'case':len(out)+1,'paper_id':pid,'suite':suite+'_'+version,'title':title,'chains':chain,'pair':pair,
            'status':'withheld' if pair and not pair['mean_tier_pass'] else 'eligible_candidate' if pair else 'unpaired_or_excluded',
            'score_links':scorelinks,'score_status':'Outside Dev-30 benchmark' if not scorelinks and suite.startswith(('cohort2','cohort3')) else 'See saved full scorer graph; no unique captured reference' if not scorelinks else 'Saved matched-reference details',
            'table_log':tlog,'figure_log':flog,'supplementary':supplementary,'source_accuracy_verified':False,'analysis_ready':False})
        if not pair:out[-1]['no_pair_evidence']={'excluded_contrasts':excluded,'unpaired_observations':unpaired}
    write(PAIRING_REPORT/'trace_examples.json',out)
    print('trace cases',len(out),[(r['paper_id'],r['status']) for r in out])

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--version',required=True);trace(p.parse_args().version)
