"""Read-only risk rescan. Never dispatch, repair values, or claim source accuracy."""
import re,collections
from common import *
from table_context import prepare_table
from evidence_rules import error_definitions,sampling_year_candidates,subgroup_dimensions
from assemble import csv_write

def scan():
    excluded={p['paper_id'] for p in read(OUT/'wave_manifest.json')['papers']};result=[];details=[]
    for p in read(WAVE/'wave_manifest.json')['papers']:
        pid=p['paper_id']
        if pid in excluded:continue
        folder=WAVE/'papers'/pid;b=read(folder/'source_bundle.json')
        inv=read(folder/'inventory.json') if (folder/'inventory.json').exists() else {'assets':[]}
        obs=read(folder/'merged_observations.json') if (folder/'merged_observations.json').exists() else []
        splits=read(folder/'split_audit.json') if (folder/'split_audit.json').exists() else []
        flags=[];at_risk=set();scope=[]
        for ia in inv['assets']:
            if ia['action']!='extract_table':continue
            asset=next((a for a in b['assets'] if a['region_id']==ia['region_id']),None)
            if not asset:continue
            try:t=prepare_table(b,asset,ia)
            except Exception as e:
                flags.append('table_parser_needs_review');details.append(dict(production_id=p['production_id'],paper_id=pid,category='table_parser_needs_review',region_id=ia['region_id'],evidence=type(e).__name__+': '+str(e)));continue
            actual_split=any(str(s['source']).startswith(ia['region_id']) for s in splits)
            sem=any(r['role']=='dispersion' and error_definitions(r['cells'][0]) for r in t['rows'])
            complex_table=t['span_count']>0 or t['header_row_count']>1 or sem
            structural='split_context_loss_risk' if actual_split and complex_table else 'unsplit_span_context_risk' if complex_table else None
            if structural:
                flags.append(structural);scope.append(ia['region_id']);details.append(dict(production_id=p['production_id'],paper_id=pid,category=structural,region_id=ia['region_id'],physical_page=asset['physical_page'],evidence=dict(actual_split=actual_split,merged_spans=t['span_count'],header_layers=t['header_row_count'],separate_dispersion_rows=sem),source_accuracy_verified=False))
            definitions=error_definitions(' '.join([t['caption'],*t['context_notes']]))
            affected=[r for r in obs if str(r.get('source_region_id','')).startswith(ia['region_id']) and r.get('uncertainty_value') is not None and r.get('uncertainty_type')=='unknown']
            if definitions and affected:
                flags.append('known_error_marked_unknown');at_risk.update(r['arm_observation_id'] for r in affected)
                details.append(dict(production_id=p['production_id'],paper_id=pid,category='known_error_marked_unknown',region_id=ia['region_id'],physical_page=asset['physical_page'],observation_ids=[r['arm_observation_id'] for r in affected],evidence=dict(definitions=definitions,caption=t['caption'],notes=t['context_notes']),source_accuracy_verified=False))
        text=' '.join(s['text'] for s in b['sources'] if 'table' not in s['kind'])
        moisture=re.findall(r'.{0,75}(?:moisture[ -]?adjusted|adjusted.{0,35}moisture|moisture.{0,35}adjusted).{0,75}',text,re.I)
        economic=[r for r in obs if r.get('outcome_domain')=='Yield' and ('economic' in str(r.get('outcome_metric','')) or r.get('yield_basis')=='economic_adjusted')]
        explicit=re.findall(r'.{0,60}(?:price.{0,40}(?:equivalent|yield)|(?:economic|monetary).{0,35}yield|equivalent yield).{0,60}',text,re.I)
        if economic and moisture:
            flag='moisture_economic_misclassification_suspected' if not explicit else 'mixed_yield_basis_needs_scope_review';flags.append(flag);at_risk.update(r['arm_observation_id'] for r in economic)
            details.append(dict(production_id=p['production_id'],paper_id=pid,category=flag,observation_ids=[r['arm_observation_id'] for r in economic],evidence=dict(moisture=moisture,economic=explicit),source_accuracy_verified=False))
        years=sampling_year_candidates(b['sources'])
        if obs and years and not any(r.get('measurement_year') for r in obs):
            flags.append('sampling_year_missing');details.append(dict(production_id=p['production_id'],paper_id=pid,category='sampling_year_missing',evidence=years))
        subgroup=[r for r in obs if r.get('data_location_type')=='figure' and subgroup_dimensions(r) and not r.get('stratum_dimensions') and not all(v in str(r.get('stratum_label_reported','')).replace('–','-').replace(' ','') for v in subgroup_dimensions(r).values())]
        if subgroup:
            flags.append('independent_subgroup_key_risk');details.append(dict(production_id=p['production_id'],paper_id=pid,category='independent_subgroup_key_risk',observation_ids=[r['arm_observation_id'] for r in subgroup],evidence='Independent figure axis dimension not explicitly represented in old pairing stratum. Automated risk flag, requires source review.'))
        main=any(x in flags for x in ('split_context_loss_risk','known_error_marked_unknown','moisture_economic_misclassification_suspected','mixed_yield_basis_needs_scope_review','table_parser_needs_review'))
        result.append(dict(production_id=p['production_id'],paper_id=pid,title=p['title'],priority='reextract_affected_blocks' if main else 'review_before_release' if flags else 'no_rule_trigger_not_source_verified',flags=sorted(set(flags)),affected_unknown_or_yield_rows=len(at_risk),table_regions=sorted(set(scope)),source_accuracy_verified=False,paid_reprocessing_started=False))
    assert len(result)==97
    summary=dict(papers=97,priorities=dict(collections.Counter(r['priority'] for r in result)),flag_papers=dict(collections.Counter(f for r in result for f in r['flags'])),api_calls=0,source_accuracy_verified=False)
    for name,value in [('remaining97_scan',result),('remaining97_details',details),('remaining97_summary',summary)]:save(OUT/'delivery'/(name+'.json'),value)
    csv_write(OUT/'delivery'/'剩余97篇回炉风险清单.csv',result);csv_write(OUT/'delivery'/'剩余97篇逐项证据.csv',details)
    print(packed(summary))
if __name__=='__main__':scan()
