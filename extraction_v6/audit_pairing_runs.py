"""Reproducible, offline evidence audit of completed cohort receipts."""
import argparse,copy,math,re
from collections import Counter,defaultdict
from pathlib import Path
from .util import PAIRING_REPORT,PAIRING_RUNS,read,write,sha256,digest
from .canonical import normalize_row,key_values,stratum_text,broad_projection
from .comparisons import arm_states
from .checks import number
from .ocr_interpreter import structural_gate,parse_cell,value_cell
from .ocr_reuse import prepare_table

SUITES=['cohort1a','saved_response','cohort1b','cohort1b_a','cohort2_b','cohort2_a','cohort3_seeded','cohort3_full']

def ratio(n,d):return {'numerator':n,'denominator':d,'rate':n/d if d else None}

def physical_key(r):
    b=r.get('source_cell_binding') or {};row=r.get('source_row_index') or b.get('row');col=r.get('source_column_index') or b.get('column')
    return (r.get('source_pdf_sha256'),r.get('source_region_id'),row,col) if row is not None and col is not None else None

def agreement(aroot,broot):
    comparisons=[];semantic=[];unmatched=[]
    for f in (aroot/'papers').glob('*/core_tables.json'):
        bf=broot/'papers'/f.parent.name/'core_tables.json'
        if not bf.exists():continue
        aa=read(f)['observations'];bb=read(bf)['observations'];bykey=defaultdict(list)
        for b in bb:
            if b['data_location_type']=='table' and physical_key(b):bykey[physical_key(b)].append(b)
        for a in aa:
            if a.get('input_mode')!='interpret_ocr':continue
            matches=bykey.get(physical_key(a),[]);kind='physical_cell'
            if len(matches)!=1:
                # Supplementary only: legacy interpretations without coordinates.
                # No values enter the identity, and collisions stay unmatched.
                fields=['source_region_id','arm_id','outcome_domain','outcome_metric','carbon_pool','soil_depth_top_cm','soil_depth_bottom_cm']
                matches=[b for b in bb if b['data_location_type']=='table' and all(a.get(k)==b.get(k) for k in fields)]
                kind='unique_semantic_cell_no_coordinate'
                unique=sum(all(a.get(k)==x.get(k) for k in fields) for x in aa if x.get('input_mode')=='interpret_ocr')==1
                if len(matches)!=1 or not unique:unmatched.append(a['arm_observation_id']);continue
            b=matches[0];fields=['mean_value','arm_id','outcome_domain','outcome_metric']
            diffs={k:[a.get(k),b.get(k)] for k in fields if a.get(k)!=b.get(k)}
            record={'paper_id':f.parent.name,'a_id':a['arm_observation_id'],'b_id':b['arm_observation_id'],
                    'cell_key':physical_key(a),'join_method':kind,'differences':diffs,'values_arm_outcome_agree':not diffs,
                    'pool_subtype_agree':a.get('carbon_pool')==b.get('carbon_pool'),'raw_a':a['mean_value'],'raw_b':b['mean_value'],
                    'a_artifact':a.get('source_artifact'),'a_artifact_sha256':a.get('source_artifact_sha256')}
            (comparisons if kind=='physical_cell' else semantic).append(record)
    return {'coordinate_bound':ratio(sum(r['values_arm_outcome_agree'] for r in comparisons),len(comparisons)),
            'supplementary_semantic':ratio(sum(r['values_arm_outcome_agree'] for r in semantic),len(semantic)),
            'unmatched_a_cells':len(unmatched),'unmatched_ids':unmatched,'comparisons':comparisons,'supplementary_comparisons':semantic,
            'definition':'Primary identity uses PDF hash, table region, row and column only. Supplementary semantic joins cannot independently validate arm/outcome identity.'}

def strata_audit(root):
    totals=Counter();contexts=defaultdict(Counter);records=[]
    if not (root/'papers').exists():return {'available':False}
    for f in (root/'papers').glob('*/pairs.json'):
        core=read(f.parent/'core_tables.json');arms={a['arm_id']:a for a in core['treatment_arms']}
        selected=read(f.parent/'pairing_observations.json');rows={r['arm_observation_id']:r for r in selected}
        for p in read(f):
            t=copy.deepcopy(rows[p['treatment_observation_id']]);c=copy.deepcopy(rows[p['control_observation_id']])
            for r in (t,c):normalize_row(r,arms[r['arm_id']])
            tk,ck=key_values(t),key_values(c)
            dims=['canonical_crop','crop_phase','crop_sequence_key','non_tillage_strata','panel_key']
            different=[k for k in dims if tk[k]!=ck[k]];broad=bool(p.get('supported_broad_component_difference'))
            raw_differences={k:[t.get(k),c.get(k)] for k in ('stratum_id','stratum_label_reported','source_panel_id') if t.get(k)!=c.get(k)}
            for field in raw_differences:
                tv,cv=t.get(field,''),c.get(field,'')
                if field!='source_panel_id':
                    tv,cv=stratum_text(tv,t),stratum_text(cv,c)
                    if broad:
                        pt,pc=broad_projection(t,p),broad_projection(c,p)
                        if stratum_text(pt.get(field,''),pt)==stratum_text(pc.get(field,''),pc):continue
                elif t.get('panel_key_role')==c.get('panel_key_role')=='timepoint':continue
                elif t.get('single_tillage_sibling_panel') and c.get('single_tillage_sibling_panel'):
                    from .figure_ingest import panel_residual
                    tv,cv=panel_residual(tv),panel_residual(cv)
                if tv!=cv:
                    key='raw:'+field;different.append(key);tk[key]=tv;ck[key]=cv
            unknown=any(r.get('stratum_identity_status')=='unknown' for r in (t,c))
            labels=['all','input:'+','.join(p.get('input_modes',sorted({t.get('input_mode','unknown'),c.get('input_mode','unknown')}))),
                    'figure_panel' if t['data_location_type']=='figure' or c['data_location_type']=='figure' else 'table_or_text']
            if t.get('crop_sequence_key') or c.get('crop_sequence_key') or any('cropping_system' in r.get('stratum_dimensions',{}) for r in (t,c)):labels.append('cropping_system')
            for label in labels:
                co=contexts[label];co['pairs']+=1;co['cross_stratum']+=bool(different);co['supported_broad']+=bool(different) and broad
                co['unsupported_cross_stratum']+=bool(different) and not broad
                co['accepted_cross_stratum']+=bool(different) and not broad and bool(p.get('mean_tier_pass'))
                co['unknown_stratum']+=unknown;co['accepted_unknown_stratum']+=unknown and bool(p.get('mean_tier_pass'))
                co['accepted_disallowed_class']+=p.get('comparison_class') not in ('in_strict','in_broad_joint') and bool(p.get('mean_tier_pass') or p.get('n_weighted_tier_pass'))
            if different:records.append({'paper_id':p['paper_id'],'pair_id':p['pair_id'],'fields':different,'mean_tier_pass':p.get('mean_tier_pass'),
                    'supported_broad':broad,'raw_differences':raw_differences,'treatment':{k:tk[k] for k in different},'control':{k:ck[k] for k in different}})
    return {'available':True,'contexts':dict(contexts),'crossing_records':records}

def a1_audit(root):
    out=[]
    for f in (root/'papers').glob('*/source_bundle.json'):
        bundle=read(f);logs=read(f.parent/'table_interpretation_flags.json');mode='A' if 'tables' in logs else 'B'
        existing={t['table_id']:t for t in logs.get('tables',[])}
        rows=read(f.parent/'input_observations.json')
        for asset in bundle.get('assets',[]):
            if asset.get('kind')!='table':continue
            if asset['region_id'] in existing:t=copy.deepcopy(existing[asset['region_id']])
            elif not asset.get('html_path'):t={'status':'missing_table_ocr','cells_emitted':0}
            else:
                from bs4 import BeautifulSoup
                src=next(s for s in bundle['sources'] if s.get('source_id')=='table_'+asset['region_id']);markup=src['text']
                native=asset.get('native_region_text') or '\n'.join(s.get('text','') for s in bundle['sources'] if s.get('kind','native_pdf_text')=='native_pdf_text' and s.get('physical_page')==asset['physical_page'])
                t=structural_gate(markup,native,Path(asset['html_path']).parent,asset.get('archive_flags',[]))
                t['raw_numeric_cell_count']=sum(value_cell(c.get_text(' ',strip=True)) for c in BeautifulSoup(markup,'html.parser').find_all(['td','th']))
                try:prepare_table(bundle,asset,{})
                except (ValueError,KeyError,TypeError,IndexError,RuntimeError) as exc:
                    t.update(old_a1_blocked=True,new_a1_blocked=True,generic_flags_only=False,hard_reasons=['span_or_source_binding_error'],detail=str(exc))
                t['status']='replay_A1_audit_only';t['cells_emitted']=0
            t.update(paper_id=f.parent.name,table_id=asset['region_id'],input_mode=mode)
            t['replay_cells_retained']=sum(r.get('source_region_id')==asset['region_id'] and r.get('input_mode')=='replay_observations' for r in rows)
            t['raw_numeric_cells_withheld']=max(0,t.get('raw_numeric_cell_count',0)-t.get('cells_emitted',0)) if mode=='A' else None
            out.append(t)
    summary={'tables':len(out),'old_a1_blocked':sum(bool(t.get('old_a1_blocked')) for t in out),'new_a1_blocked':sum(bool(t.get('new_a1_blocked')) for t in out),
        'generic_flags_only':sum(bool(t.get('generic_flags_only')) for t in out),'cells_emitted_A':sum(t.get('cells_emitted',0) for t in out),
        'generic_warning_cells_emitted_A':sum(t.get('cells_emitted',0) for t in out if t.get('generic_flags_only')),
        'numeric_token_cells_withheld_A':sum(t.get('raw_numeric_cells_withheld') or 0 for t in out),
        'replay_cells_retained_B':sum(t['replay_cells_retained'] for t in out),
        'hard_reasons':dict(Counter(reason for t in out for reason in t.get('hard_reasons',[]))),
        'table_statuses':dict(Counter(t.get('flag') or t['status'] for t in out)),
        'cell_reasons':dict(Counter(c['reason']+(':'+','.join(c['fields']) if c.get('fields') else '') for t in out for c in t.get('cell_flags',[])))}
    return {'summary':summary,'tables':out,'denominator_note':'Numeric-token cells include non-target outcomes, uncertainty, metadata and excluded cells, not an eligible-target recall denominator. Mode B replays saved rows; A1 audit does not alter those inputs.'}

def run(version):
    suites={};a1={};strata={};violations=defaultdict(list);checks=Counter()
    for name in SUITES:
        root=PAIRING_RUNS/(name+'_'+version);manifest=read(root/'run_manifest.json');statuses=read(root/'paper_status_summary.json');pairs=read(root/'pairs.json')
        summary={k:manifest[k] for k in ('papers','observations','pairs','provider_calls','network_attempts','spend_usd','runtime_code_unchanged')}
        summary.update(mean_tier_pairs=sum(bool(p['mean_tier_pass']) for p in pairs),n_weighted_tier_pairs=sum(bool(p['n_weighted_tier_pass']) for p in pairs),
            repeated_blocks=sum(not p['scalar_effect_available'] for p in pairs),classes=dict(Counter(p['comparison_class'] for p in pairs)),
            table_rows=sum(p['table_rows'] for p in statuses),indexed_figure_rows=sum(p['indexed_figure_rows'] for p in statuses),
            papers_with_table_cells=ratio(sum(p['table_rows']>0 for p in statuses),len(statuses)),papers_with_indexed_figure_rows=ratio(sum(p['indexed_figure_rows']>0 for p in statuses),len(statuses)),
            papers_with_any_rows=ratio(sum(p['table_rows']>0 or p['indexed_figure_rows']>0 for p in statuses),len(statuses)),
            papers_with_flagged_or_partial_tables=ratio(sum(any(p['table_status_counts'].get(k,0) for k in ('flagged','partial','missing_table_ocr')) for p in statuses),len(statuses)),
            table_status_counts=dict(sum((Counter(p['table_status_counts']) for p in statuses),Counter())),
            explicit_status_records=sum(bool(p['table_status']) and bool(p['figure_status']) for p in statuses),
            figure_point_statuses=dict(sum((Counter(p['figure_counts']) for p in statuses),Counter())),
            run_manifest_path=str(root/'run_manifest.json'),run_manifest_sha256=sha256(root/'run_manifest.json'),output_pairs_sha256=sha256(root/'pairs.json'))
        suites[name]=summary;a1[name]=a1_audit(root);strata[name]=strata_audit(root)
        for f in (root/'papers').glob('*/core_tables.json'):
            core=read(f);arms={a['arm_id']:a for a in core['treatment_arms']};rs={r['arm_observation_id']:r for r in read(f.parent/'pairing_observations.json')}
            for r in core['observations']:
                original=r.get('replay_original_record')
                if original:
                    checks['replayed_observations']+=1
                    for field in ('mean_value','uncertainty_value','independent_n'):
                        if r.get(field)!=original.get(field):violations['raw_replay_changed'].append([name,r['arm_observation_id'],field])
                    if digest(original)!=r['replay_observation_sha256']:violations['replay_hash_mismatch'].append([name,r['arm_observation_id']])
                if number(r.get('variance_raw')) and number(r.get('unit_conversion_factor')):
                    checks['variance_scaling_checks']+=1
                    if not math.isclose(r['variance_standard'],r['variance_raw']*r['unit_conversion_factor']**2,rel_tol=1e-10,abs_tol=1e-10):violations['variance_scaling'].append([name,r['arm_observation_id']])
                if r.get('input_mode')=='interpret_ocr':
                    checks['ocr_cells']+=1
                    if r.get('independent_n') is not None:violations['imputed_raw_n'].append([name,r['arm_observation_id']])
                    parsed=parse_cell(r.get('value_raw'),r.get('uncertainty_type'))
                    if not parsed or parsed['mean_value']!=r['mean_value']:violations['ocr_raw_mean_changed'].append([name,r['arm_observation_id']])
                    if r.get('uncertainty_value') is not None and not (parsed and parsed['uncertainty_value']==r['uncertainty_value']) and not r.get('uncertainty_source_cell'):violations['unbound_ocr_sd'].append([name,r['arm_observation_id']])
                if r.get('input_mode','').startswith('figure_'):
                    checks['figure_observations']+=1
                    raw=r['source_point_raw'];v=raw.get('value',raw.get('y_value'))
                    if r['mean_value']!=(v if number(v) else None):violations['figure_raw_mean_changed'].append([name,r['arm_observation_id']])
            for p in read(f.parent/'pairs.json'):
                checks['pairs_checked']+=1;t=rs[p['treatment_observation_id']];c=rs[p['control_observation_id']]
                if arm_states(arms[p['control_arm_id']])['tillage']!='CT' or arm_states(arms[p['treatment_arm_id']])['tillage'] not in ('NT','RT'):violations['direction'].append([name,p['pair_id']])
                if (t.get('carbon_pool'),t.get('carbon_pool_label'))!=(c.get('carbon_pool'),c.get('carbon_pool_label')):violations['cross_pool'].append([name,p['pair_id']])
                if 'H10' in p['flag_codes']:violations['H10_pair'].append([name,p['pair_id']])
                if p.get('timepoint_scope')=='single_date_in_season':
                    checks['single_date_pairs']+=1
                    if any(p[side+'_mean_raw']!=r['mean_value'] for side,r in [('treatment',t),('control',c)]):violations['single_date_wipeout'].append([name,p['pair_id']])
                if 'H01' in p['flag_codes'] and any('H12' in str(x) and 'cascade' in str(x).casefold() for x in p.get('flag_reasons',{}).get('H01',[])):violations['H12_H01_cascade'].append([name,p['pair_id']])
                if p['comparison_class'] not in ('in_strict','in_broad_joint') and (p['mean_tier_pass'] or p['n_weighted_tier_pass']):violations['accepted_disallowed_class'].append([name,p['pair_id']])
        print(name,summary['papers'],summary['observations'],summary['pairs'],flush=True)
    before={'smoke_a02':strata_audit(PAIRING_RUNS/'smoke_a02')}
    for name in SUITES:
        prior=PAIRING_RUNS/(name+'_v2')
        if (prior/'papers').exists():before[name+'_v2']=strata_audit(prior)
        if version=='v8':before[name+'_v7']=strata_audit(PAIRING_RUNS/(name+'_v7'))
    comparisons={'Dev30':agreement(PAIRING_RUNS/('cohort1b_a_'+version),PAIRING_RUNS/('cohort1b_'+version)),
                 'overlap7':agreement(PAIRING_RUNS/('cohort2_a_'+version),PAIRING_RUNS/('cohort2_b_'+version))}
    report={'version':version,'cohorts':suites,'guard_checks':dict(checks),'violations':dict(violations),'violation_counts':{k:len(v) for k,v in violations.items()},
            'mode_agreement':{k:{kk:vv for kk,vv in v.items() if kk not in ('comparisons','supplementary_comparisons','unmatched_ids')} for k,v in comparisons.items()},
            'a1_summary':{k:v['summary'] for k,v in a1.items()},'source_accuracy_verified':False,'analysis_ready':False}
    write(PAIRING_REPORT/'cohort_results.json',report);write(PAIRING_REPORT/'a1_before_after.json',a1)
    write(PAIRING_REPORT/'cross_stratum_before_after.json',{'before':before,'after':strata,'note':'Counts are generated candidates; accepted crossings additionally require mean_tier. Before v2 files may be partial and are identified by their run receipts. Smoke_a02 is the owner-reported defect.'})
    write(PAIRING_REPORT/'mode_a_vs_b.json',comparisons)
    print('violations',report['violation_counts']);print('agreement',report['mode_agreement'])

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--version',required=True);run(p.parse_args().version)
