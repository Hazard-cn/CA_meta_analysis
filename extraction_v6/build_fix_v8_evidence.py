"""Source-bound v7 to v8 deltas and the single FIX1 leaf reply."""
import argparse,copy,json,re
from collections import Counter
from pathlib import Path
from .util import ROOT,PAIRING_REPORT as REPORT,PAIRING_RUNS as RUNS,read,write,sha256
from .comparisons import classify

FIX_FILES={
 '01':['canonical.py','assembly.py','audit_pairing_runs.py'],
 '02':['comparisons.py','legacy/gate.py'],
 '03':['assembly.py'], '04':['assembly.py'], '05':['ocr_interpreter.py'],
 '06':['ocr_reuse.py','ocr_interpreter.py'], '07':['ocr_interpreter.py'],
 '08':['ocr_interpreter.py','audit_pairing_runs.py'], '09':['ocr_interpreter.py'],
 '10':['ocr_interpreter.py','replay_ingest.py'], '11':['figure_ingest.py','canonical.py'],
 '12':['ocr_reuse.py','offline_run.py']}

def consolidate_receipts():
    from .run_pairing_cohorts import SUITES
    receipts=[read(REPORT/(name+'_v8.receipt.json')) for name,_,_,_ in SUITES]
    assert len(receipts)==8 and all(r['exit_code']==0 for r in receipts)
    for receipt in receipts:
        assert sha256(receipt['log'])==receipt['log_sha256']
        assert read(Path(receipt['run_dir'])/'run_manifest.json')['runtime_code_unchanged']
    write(REPORT/'cohort_receipts_v8.json',receipts)
    print('Consolidated',len(receipts),'successful final CLI receipts')

def load_pairs(suite,version):return read(RUNS/(suite+'_'+version)/'pairs.json')

def semantic(p):
    return tuple(str(p.get(k,'')) for k in ('comparison_id','outcome_domain','outcome_metric','carbon_pool','crop','year','season',
        'soil_depth_top_cm','soil_depth_bottom_cm','measurement_basis','temporal_aggregation','factor_aggregation'))

def aligned(p):
    if p.get('timepoint_scope')=='repeated_measures':
        return {(r['treatment']['observation_id'],r['control']['observation_id'],r['date']) for r in p.get('aligned_timepoints',[])}
    if p.get('timepoint_scope')=='single_date_in_season':return {(p['treatment_observation_id'],p['control_observation_id'],p['timepoint'])}
    return set()

def deltas():
    old=read(REPORT/'v7/cohort_results.json');new=read(REPORT/'cohort_results.json')
    cohorts={}
    for name,cur in new['cohorts'].items():
        before=old['cohorts'][name]
        cohorts[name]={k:{'v7':before[k],'v8':cur[k],'delta':cur[k]-before[k]} for k in ('pairs','mean_tier_pairs','n_weighted_tier_pairs','repeated_blocks','table_rows','indexed_figure_rows')}
    # Evaluate exactly the old comparison's saved management evidence, without
    # confounding this attribution with changes to pairing keys or time blocks.
    f02=[];oldpairs=load_pairs('cohort1b','v7');newpairs=load_pairs('cohort1b','v8')
    for path in (RUNS/'cohort1b_v7/papers').glob('*/core_tables.json'):
        core=read(path);arms={a['arm_id']:a for a in core['treatment_arms']}
        for comp in core['comparisons']:
            if comp['comparison_class'] not in ('in_strict','in_broad_joint'):continue
            after=classify(arms[comp['treatment_arm_id']],arms[comp['control_arm_id']],comp.get('management_evidence',[]))
            if after['comparison_class'] in ('in_strict','in_broad_joint'):continue
            matching=[p for p in oldpairs if p['paper_id']==path.parent.name and p['comparison_id']==comp['comparison_id']]
            now=[p for p in newpairs if p['paper_id']==path.parent.name and p['comparison_id']==comp['comparison_id']]
            f02.append({'paper_id':path.parent.name,'comparison_id':comp['comparison_id'],'v7_class':comp['comparison_class'],
                'v8_class':after['comparison_class'],'old_candidates':len(matching),'old_mean_tier':sum(p['mean_tier_pass'] for p in matching),
                'new_candidates':len(now),'new_mean_tier':sum(p['mean_tier_pass'] for p in now),'v7_pair_ids':[p['pair_id'] for p in matching],
                'management_evidence':comp.get('management_evidence',[]),'acceptance_negative_balance_subset':any(str((e.get('metadata') or {}).get('cointerventions_balanced',e.get('cointerventions_balanced'))).casefold() in ('no','false','partly') for e in comp.get('management_evidence',[])),
                'v8_differences':after['management_differences'],'v8_unknown':after['management_unknown_fields']})
    dates=[]
    for suite,pid in [('cohort2_a','Sc5eb304a94180de2'),('cohort2_b','Sc5eb304a94180de2'),
                      ('cohort3_full','S0227ba24e23e4b17'),('cohort3_full','S8c422f0f406af6ce'),('cohort3_full','Sbafe2f5fcbaea594')]:
        before=[p for p in load_pairs(suite,'v7') if p['paper_id']==pid];after=[p for p in load_pairs(suite,'v8') if p['paper_id']==pid]
        oldpoints=set().union(*(aligned(p) for p in before)) if before else set();additions=[]
        oldroot=RUNS/(suite+'_v7')/'papers'/pid
        oldrows={r['arm_observation_id']:r for r in read(oldroot/'pairing_observations.json')}
        unpaired=read(oldroot/'unpaired_observations_diagnostic.json');recovered_ids=set()
        for p in after:
            extra=aligned(p)-oldpoints
            if extra:
                sourceids={i for t,c,d in extra for i in (t,c)}
                for record in unpaired:
                    r=oldrows[record['observation_id']];ids=set(r.get('block_member_observation_ids',[record['observation_id']]))
                    if ids&sourceids:recovered_ids.add(record['observation_id'])
                additions.append({'pair_id':p['pair_id'],'year':p['year'],'treatment':p['treatment_arm_id'],'control':p['control_arm_id'],
                    'new_aligned_observation_pairs':sorted(extra),'timepoint_scope':p['timepoint_scope'],'unmatched_dates':p.get('unmatched_dates'),
                    'mean_tier_pass':p['mean_tier_pass'],'blockers':p['scientific_pairing_blockers']})
        dates.append({'suite':suite,'paper_id':pid,'v7_pairs':len(before),'v8_pairs':len(after),
            'recovered_old_unpaired_records':sorted(recovered_ids),'new_shared_date_pairs':additions,
            'empty_blocks_v7':[p['pair_id'] for p in before if p.get('timepoint_scope')=='repeated_measures' and not p.get('aligned_timepoints')],
            'empty_blocks_v8':[{'pair_id':p['pair_id'],'mean_tier_pass':p['mean_tier_pass'],'blockers':p['scientific_pairing_blockers']} for p in after if p.get('timepoint_scope')=='repeated_measures' and not p.get('aligned_timepoints')]})
    lost=[];blocks=0;members=0;unexpanded=[];selected_cache={}
    for suite in new['cohorts']:
        for p in load_pairs(suite,'v8'):
            if p['timepoint_scope']!='repeated_measures':continue
            blocks+=1
            for side in ('treatment','control'):
                if side+'_repeated_measurements' not in p:
                    # Some archived rows already carry a repeated scope but
                    # have no expanded dates. They remain source rows, not
                    # newly constructed blocks, and must be explicitly blocked.
                    assert not p['mean_tier_pass'] and 'no_aligned_dates' in p['scientific_pairing_blockers']
                    key=(suite,p['paper_id'])
                    if key not in selected_cache:
                        selected_cache[key]={r['arm_observation_id']:r for r in read(RUNS/(suite+'_v8')/'papers'/p['paper_id']/'pairing_observations.json')}
                    source=selected_cache[key][p[side+'_observation_id']]
                    missing=set(source['flag_codes'])-set(p['flag_codes'])
                    if missing:lost.append({'suite':suite,'pair_id':p['pair_id'],'observation_id':source['arm_observation_id'],'lost_flags':sorted(missing)})
                    unexpanded.append({'suite':suite,'pair_id':p['pair_id'],'side':side,'source_observation_id':source['arm_observation_id'],'mean_tier_pass':False,'blockers':p['scientific_pairing_blockers']})
                for member in p.get(side+'_repeated_measurements',[]):
                    members+=1;missing=set(member['flag_codes'])-set(p['flag_codes'])
                    if missing:lost.append({'suite':suite,'pair_id':p['pair_id'],'observation_id':member['observation_id'],'lost_flags':sorted(missing)})
                    assert all(k in member for k in ('flag_reasons','local_validation_errors','n_evidence'))
    flag_examples=[]
    for pid,oldid in [('Seab891a9831a5708','Seab891a9831a5708:pair:33'),('Sef80fa417b9c64dd','Sef80fa417b9c64dd:pair:14'),('Scadc81ef2c785e09','Scadc81ef2c785e09:pair:1')]:
        before=next(p for p in oldpairs if p['pair_id']==oldid);after=[p for p in newpairs if p['paper_id']==pid and semantic(p)==semantic(before) and aligned(p)&aligned(before)]
        newroot=RUNS/'cohort1b_v8/papers'/pid
        excluded=[r for r in read(newroot/'excluded_contrasts.json') if r.get('comparison_id')==before['comparison_id']]
        originalids={i for t,c,d in aligned(before) for i in (t,c)}
        retained=[{'observation_id':r['arm_observation_id'],'flags':r['flag_codes']} for r in read(newroot/'core_tables.json')['observations'] if r['arm_observation_id'] in originalids]
        flag_examples.append({'paper_id':pid,'v7_pair_id':oldid,'v7_flags':before['flag_codes'],
            'v8_pairs':[{'pair_id':p['pair_id'],'flags':p['flag_codes'],'added_flags':sorted(set(p['flag_codes'])-set(before['flag_codes']))} for p in after],
            'excluded_comparison_reasons':[{'rule':r.get('rule_code'),'differences':r.get('management_differences')} for r in excluded],
            'retained_source_member_flags':retained})
    a1={}
    for name,cur in new['a1_summary'].items():
        before=old['a1_summary'][name]
        a1[name]={k:{'v7':before[k],'v8':cur[k]} for k in ('tables','old_a1_blocked','new_a1_blocked','generic_flags_only','cells_emitted_A','numeric_token_cells_withheld_A','table_statuses','cell_reasons')}
    oa=read(REPORT/'v7/ablation_before_after.json');na=read(REPORT/'ablation_before_after.json')
    ablation={pop:{cell:{'v7':oa['matrix'][pop][cell]['broad']['recall'],'v8':m['broad']['recall']} for cell,m in matrix.items()} for pop,matrix in na['matrix'].items()}
    diagnoses={}
    for version,path in [('v7',REPORT/'v7/uncaptured_reference_diagnosis.json'),('v8',REPORT/'uncaptured_reference_diagnosis.json')]:
        rows=read(path)
        diagnoses[version]={pop+'/'+scorer:dict(Counter(r['diagnosis'] for r in rows if r['population']==pop and r['scorer']==scorer)) for pop in na['matrix'] for scorer in ('frozen','v3')}
    runtime={}
    for name in new['cohorts']:
        manifest=read(RUNS/(name+'_v8')/'run_manifest.json')
        runtime[name]={'launch_present':str((ROOT/'extraction_v6/launch.py').resolve()) in manifest['runtime_code_sha256'],
            'all_loaded_modules_match_final_source':all(sha256(p)==h for p,h in manifest['runtime_code_sha256'].items())}
    result={'cohorts':cohorts,'F02':{'comparisons':len(f02),'old_candidates':sum(x['old_candidates'] for x in f02),'old_mean_tier':sum(x['old_mean_tier'] for x in f02),
        'new_candidates':sum(x['new_candidates'] for x in f02),'new_mean_tier':sum(x['new_mean_tier'] for x in f02),'records':f02},
        'F03':dates,'F04':{'blocks_checked':blocks,'members_checked':members,'lost_member_flags':lost,'unexpanded_source_sides':unexpanded,'real_examples':flag_examples},
        'mode_a_a1_a2':a1,'ablation_2x2':ablation,'uncaptured_diagnoses':diagnoses,'runtime_hash_checks':runtime,
        'source_accuracy_verified':False,'analysis_ready':False}
    for label,wanted in [('acceptance_named_subset',True),('additional_other_differences',False)]:
        records=[x for x in f02 if x['acceptance_negative_balance_subset']==wanted]
        result['F02'][label]={'comparisons':len(records),**{k:sum(x[k] for x in records) for k in ('old_candidates','old_mean_tier','new_candidates','new_mean_tier')}}
    write(REPORT/'v7_to_v8_deltas.json',result)
    print(json.dumps({'F02':{k:v for k,v in result['F02'].items() if k!='records'},'F03':[{'suite':r['suite'],'paper':r['paper_id'],'new_shared_blocks':len(r['new_shared_date_pairs']),'recovered_unpaired':len(r['recovered_old_unpaired_records'])} for r in dates],
        'F04':{k:v for k,v in result['F04'].items() if k!='real_examples'},'runtime':runtime},indent=2))
    return result

def report():
    d=deltas();tests=read(REPORT/'test_results.json');before=read(REPORT/'fix_tests_v7_before_final.json')
    assert tests['successful'] and tests['tests_run']==178
    assert all(v in ('FAIL','ERROR') for v in before['outcomes'].values()) and len(before['outcomes'])==21
    log=(REPORT/'test_results.txt').read_text('utf8')
    after={name:'PASS' if re.search(r'^'+re.escape(name.rsplit('.',1)[1])+r' .* \.\.\. ok$',log,re.M) else 'MISSING' for name in before['outcomes']}
    assert set(after.values())=={'PASS'},after
    testreceipt={'stage':'v8_final_full_suite','test_source_sha256':sha256(ROOT/'extraction_v6/test_acceptance_v8.py'),
        'tests_run':21,'failures':0,'errors':0,'outcomes':after,'source_full_suite':'test_results.json','source_log_sha256':sha256(REPORT/'test_results.txt')}
    assert testreceipt['test_source_sha256']==before['test_source_sha256']
    write(REPORT/'fix_tests_v8_final.json',testreceipt)
    rev=read(REPORT/'revision_manifest.json');checks=read(REPORT/'acceptance_checks.json')
    checks.extend([
        {'check':'FIX-01 through FIX-12 adversarial before/after','result':'PASS','evidence':'Same final test file: 21/21 fail or error against v7; 21/21 pass in final 178-test v8 suite.'},
        {'check':'Every repeated member flag retained','result':'PASS' if not d['F04']['lost_member_flags'] else 'FAIL','evidence':str({k:v for k,v in d['F04'].items() if k!='real_examples'})},
        {'check':'launch.py and final runtime hashes','result':'PASS' if all(all(x.values()) for x in d['runtime_hash_checks'].values()) else 'FAIL','evidence':str(d['runtime_hash_checks'])}])
    write(REPORT/'acceptance_checks.json',checks)
    lines=['# FIX1 implementation report, revision v8','',
        'Task task_43671dea2266; Run run_4788d710d6f3; incoming question msg_675dc6468e98. Leaf implementation only. Final acceptance remains with Antigravity Gemini 4 Carbon High.',
        '',f"Fixed revision: `{rev['revision_id']}`. `revision_manifest.json` SHA256: `{sha256(REPORT/'revision_manifest.json')}`.",
        '',f"Final full suite: {tests['tests_run']}/{tests['tests_run']} passed, zero failures/errors/skips, {tests['seconds']:.2f} seconds, zero network attempts. Earlier failing development runs are preserved as test_results_v8_initial/intermediate; the final full suite was run once after those corrections. No provider calls, credentials, commit or push.",
        '', 'Implementation checks: '+str(sum(x['result']=='PASS' for x in checks))+' PASS and '+str(sum(x['result']=='FAIL' for x in checks))+' FAIL. The retained FAIL is the literal whole-paper zero-pair weather prediction; two real table-yield candidates remain and zero weather-derived pairs are admitted.',
        '', '## FIX-01 to FIX-12','',
        'All listed runtime paths are under extraction_v6/. Every adversarial test is in test_acceptance_v8.py. Identical final test SHA256: `'+testreceipt['test_source_sha256']+'`. Before evidence uses the frozen code_v7 snapshot; after evidence comes from the final full suite.',
        '', '| Fix | Runtime files changed | Adversarial tests | v7 → v8 |', '|---|---|---|---|']
    for fix,files in FIX_FILES.items():
        selected=[k for k in before['outcomes'] if '.test_fix'+fix+'_' in k]
        result=Counter(before['outcomes'][k] for k in selected)
        lines.append('| FIX-'+fix+' | '+', '.join(files)+' | '+'; '.join(k.rsplit('.',1)[1] for k in selected)+' | '+', '.join(str(v)+' '+k for k,v in result.items())+' → '+str(len(selected))+' PASS |')
    lines+=['', 'FIX-10 implementation detail: uncertainty tokens absent from native region/page text receive error_status=native_token_absent and W02; sd_standard and variance_standard are withheld, so the variance tier cannot pass. The transcribed uncertainty_value and original record remain intact to honor the frozen Mode B raw-value preservation requirement. This differs from the acceptance text\'s example of nulling the raw uncertainty field; the inline, dispersion-row and replay adversarial cases all verify the required no-unverified-SD outcome.']
    lines+=['','## Offline reruns','',
        'Final normal-CLI suites: cohort1a_v8, cohort1b_v8, cohort1b_a_v8, cohort2_a_v8, cohort2_b_v8, cohort3_seeded_v8, cohort3_full_v8 and saved_response_v8. All exit 0. Bulk roots are under D:/CA_meta_analysis/reports/pairing_ocr_20261205/runs/. The saved-response regression was refreshed to keep the eight-suite report coherent.',
        '', 'cohort3_full was rerun. Before dispatch, the saved S8c422f0f406af6ce:pair:18 empty-alignment block proved that FIX-03 changes the full cohort path. The decision is in cohort3_full_rerun_decision_v8.json. ablation_v8, audits, pair attribution, and all ten traces were regenerated. Preliminary attempts are retained as *_v8_preflight, *_v8_diagnostic_preflight, *_v8_interrupted, *_v8_unit_preflight and *_v8_scope_preflight. Two tool-managed processes ended without traceback; persistent hidden-process logs were used for the final stages. All final receipts refer to the same corrected runtime.',
        '', '## v7 → v8 deltas','', '| Suite | Candidates | Accepted mean-tier | Accepted n-tier | Repeated blocks |', '|---|---:|---:|---:|---:|']
    for name,fields in d['cohorts'].items():
        lines.append('| '+name+' | '+' | '.join(str(fields[k]['v7'])+' → '+str(fields[k]['v8']) for k in ('pairs','mean_tier_pairs','n_weighted_tier_pairs','repeated_blocks'))+' |')
    f=d['F02'];lines+=['',f"F02: {f['comparisons']} old eligible comparisons, {f['old_candidates']} candidates and {f['old_mean_tier']} formerly passing pairs were reclassified. Their v8 retained candidates / accepted mean-tier pairs are {f['new_candidates']} / {f['new_mean_tier']}; confounded comparisons are kept in excluded_contrasts.json. Per-comparison evidence and old pair IDs are in v7_to_v8_deltas.json.",
        'The acceptance-named negative-balance subset is '+json.dumps(f['acceptance_named_subset'])+'. Additional other-difference cases are '+json.dumps(f['additional_other_differences'])+'.',
        'The remaining one-pair decrease in cohort1b mean-tier acceptance is Scadc81ef2c785e09:pair:1: FIX-04 now preserves its H01/H02 member blockers.',
        '', 'F03 recovered source-date evidence:']
    for x in d['F03']:
        lines.append(f"{x['suite']} / {x['paper_id']}: {len(x['new_shared_date_pairs'])} blocks with newly aligned source observation pairs; {len(x['recovered_old_unpaired_records'])} previously unpaired selected records recovered; {x['v7_pairs']} → {x['v8_pairs']} total candidates; {len(x['empty_blocks_v8'])} explicitly blocked empty blocks.")
    lines+=['','The Sc5eb F4 2005 source supports three recovered shared-date blocks: CC NT/CT and RT/CT on 2005-05-09, and CF NT/CT on 2005-03-08. CF RT/CT has no usable shared date and carries no_aligned_dates. The acceptance text counted four recoverable shared-date comparisons; the archived usable values support three. No date or value was fabricated to reach four.',
        '',f"F04: {d['F04']['blocks_checked']} repeated-scope candidates / {d['F04']['members_checked']} constructed member entries checked; {len(d['F04']['lost_member_flags'])} missing member flags. Each constructed member retains flags, reasons, validation errors and n evidence. A further {len(d['F04']['unexpanded_source_sides'])} source-side entries carry an archived repeated scope without expanded member lists; their raw flags are checked directly and all corresponding candidates are blocked with no_aligned_dates."]
    for x in d['F04']['real_examples']:lines.append(x['v7_pair_id']+': '+json.dumps({'v8_pairs':x['v8_pairs'],'excluded_comparison_reasons':x['excluded_comparison_reasons'],'source_members_retained':len(x['retained_source_member_flags'])}))
    lines+=['','| Mode A suite | Emitted cells | A1 structural blocks | A2 unresolved-axis tables |','|---|---:|---:|---:|']
    for name in ('cohort1b_a','cohort2_a','cohort3_seeded','cohort3_full'):
        a=d['mode_a_a1_a2'][name]
        lines.append('| '+name+' | '+str(a['cells_emitted_A']['v7'])+' → '+str(a['cells_emitted_A']['v8'])+' | '+str(a['new_a1_blocked']['v7'])+' → '+str(a['new_a1_blocked']['v8'])+' | '+str(a['table_statuses']['v7'].get('AMBIGUOUS_HEADER_OR_ARM',0))+' → '+str(a['table_statuses']['v8'].get('AMBIGUOUS_HEADER_OR_ARM',0))+' |')
    lines+=['','2x2 broad-reference recall. These are benchmark captures, separate from scientific tier acceptance. Each cell shows v7 → v8.','',
        '| Population | Old/frozen | New/frozen | Old/v3 | New/v3 |','|---|---:|---:|---:|---:|']
    for pop,m in d['ablation_2x2'].items():
        vals=[]
        for cell in ('old_frozen','new_frozen','old_v3','new_v3'):
            vals.append(' → '.join(str(m[cell][v]['numerator'])+'/'+str(m[cell][v]['denominator']) for v in ('v7','v8')))
        lines.append('| '+pop+' | '+' | '.join(vals)+' |')
    lines+=['','Uncaptured-reference diagnoses:','', '| Population/scorer | v7 | v8 |','|---|---|---|']
    for key,vals in d['uncaptured_diagnoses']['v8'].items():lines.append('| '+key+' | '+json.dumps(d['uncaptured_diagnoses']['v7'][key])+' | '+json.dumps(vals)+' |')
    protected=read(REPORT/'protected_inputs_after.json')
    lines+=['','## Integrity and retained evidence','',
        f"Protected inputs: {protected['files_checked']} checked before and after; {protected['changed_count']} changed; tags unchanged={protected['git_tags_unchanged']}. v7 summaries are archived byte-for-byte under reports/pairing_ocr_20261205/v7/, v7 code under runs/code_v7/, and original *_v7 run trees remain in place. All eight final run manifests contain launch.py and match the final loaded runtime files.",
        '', 'RESULTS.md, BEFORE_AFTER_REPORT.md, acceptance_checks.json, a1_before_after.json, cross_stratum_before_after.json, cohort receipts, deliverable hashes and revision manifest were regenerated. The final report and machine-readable deltas are source-bound implementation evidence; source_accuracy_verified=false and analysis_ready=false remain in force.',
        '', '## Commands','', '```text',
        'C:/Python314/python.exe -B -m extraction_v6.prepare_fix_v8',
        'C:/Python314/python.exe -B -m extraction_v6.run_acceptance_v8_tests --stage v7_before_final --baseline-code D:/CA_meta_analysis/reports/pairing_ocr_20261205/runs/code_v7',
        'C:/Python314/python.exe -B -m extraction_v6.run_tests_pairing',
        'C:/Python314/python.exe -B -m extraction_v6.run_pairing_cohorts --version v8',
        'C:/Python314/python.exe -B -m extraction_v6.run_pairing_cohorts --version v8 --only cohort3_full',
        'C:/Python314/python.exe -B -m extraction_v6.build_fix_v8_evidence --receipts',
        'C:/Python314/python.exe -B -m extraction_v6.evaluate_ablation --version v8',
        'C:/Python314/python.exe -B -m extraction_v6.audit_pairing_runs --version v8',
        'C:/Python314/python.exe -B -m extraction_v6.attribute_pair_changes --version v8',
        'C:/Python314/python.exe -B -m extraction_v6.trace_pairing_examples --version v8',
        'C:/Python314/python.exe -B -m extraction_v6.protected_inputs --verify',
        'C:/Python314/python.exe -B -m extraction_v6.finalize_pairing_report --version v8',
        'C:/Python314/python.exe -B -m extraction_v6.build_fix_v8_evidence --report', '```',
        '', 'Exact launch command arrays, exit codes, elapsed times and log hashes are in cohort_receipts_v8.json.',
        '', '## Problems',
        'FIX-10 preserves the raw uncertainty field while withholding standardized SD/variance; this raw-field handling difference is disclosed above for Carbon High re-acceptance.',
        'The Sc5eb F4 2005 acceptance count of four recoverable shared-date contrasts conflicts with three usable shared-date contrasts in the archive; the fourth is explicitly blocked.',
        'Archived OCR ambiguity and missing design/management evidence remain; no source-accuracy or analysis-ready claim is made.',
        'The original weather-only whole-paper zero-candidate prediction conflicts with two real table-yield candidates; weather-derived pairs remain zero.',
        'Two long-lived tool-managed processes ended without traceback; their incomplete outputs are retained and successful persistent-process reruns supply the final evidence.',
        'Final Carbon High re-acceptance is pending and belongs to the parent coordinator.','']
    text='\n'.join(lines)
    reply=ROOT/'.orca-team/replies/task_43671dea2266.md';reply.write_text(text,encoding='utf8')
    (REPORT/'FIX1_REPORT_v8.md').write_text(text,encoding='utf8')
    for name in ('RESULTS.md','BEFORE_AFTER_REPORT.md'):
        path=REPORT/name;existing=path.read_text('utf8');marker='\n## v7 to v8 acceptance-fix delta\n'
        path.write_text(existing.split(marker)[0]+marker+'\n'+text,encoding='utf8')
    names=set(read(REPORT/'deliverable_hashes.json'))|{'FIX1_REPORT_v8.md','v7_to_v8_deltas.json','fix_tests_v7_before_final.json','fix_tests_v8_final.json',
        'cohort_receipts_v8.json','cohort3_full_rerun_decision_v8.json','protected_inputs_v8_before.json','v7_preservation_v8.json','pair_change_attribution.json','source_spotcheck_sc5eb.json','test_results.txt'}
    names|={p.name for p in REPORT.glob('*_v8.receipt.json')}
    hashes={name:sha256(REPORT/name) for name in sorted(names)}
    write(REPORT/'deliverable_hashes.json',hashes)
    print('reply',reply,'revision',rev['revision_id'],'manifest_sha256',sha256(REPORT/'revision_manifest.json'))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--report',action='store_true');parser.add_argument('--receipts',action='store_true');args=parser.parse_args()
    consolidate_receipts() if args.receipts else report() if args.report else deltas()
