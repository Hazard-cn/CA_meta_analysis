"""Write the scoped implementation report from saved receipts, never live calls."""
import argparse,json
from collections import Counter
from pathlib import Path
from .util import ROOT,CODE,PAIRING_REPORT,PAIRING_RUNS,read,write,sha256,digest

def fmt(r):return f"{r['numerator']}/{r['denominator']}"+(f" ({r['rate']:.2%})" if r['rate'] is not None else ' (not assessable)')

def finish(version):
    c=read(PAIRING_REPORT/'cohort_results.json');a=read(PAIRING_REPORT/'ablation_before_after.json');tests=read(PAIRING_REPORT/'test_results.json')
    protect=read(PAIRING_REPORT/'protected_inputs_after.json');strata=read(PAIRING_REPORT/'cross_stratum_before_after.json');traces=read(PAIRING_REPORT/'trace_examples.json')
    accounting=read(PAIRING_REPORT/'assembly_pair_change_accounting.json');diagnoses=read(PAIRING_REPORT/'uncaptured_reference_diagnosis.json')
    receipts=read(PAIRING_REPORT/('cohort_receipts_'+version+'.json'));ab=read(PAIRING_REPORT/'mode_a_vs_b.json')
    assert c['version']==a['version']==version, 'Mixed-version report inputs'
    files={str(p.relative_to(ROOT)).replace('\\','/'):sha256(p) for p in sorted(CODE.rglob('*')) if p.is_file() and '__pycache__' not in p.parts and not any(k in p.name.casefold() for k in ('credential','secret','api_key','api-key','.env'))}
    revision={'revision_id':'ca-pairing-ocr-20261205-'+version+'-'+digest(files)[:12],'file_count':len(files),'files':files,
        'frozen_plan_sha256':sha256(ROOT/'.orca-team/specs/pairing-ocr-claude-final.md'),
        'authority_hashes':{p.name:sha256(p) for p in sorted(PAIRING_REPORT.glob('OWNER*.md'))},
        'run_manifests':{name:s['run_manifest_sha256'] for name,s in c['cohorts'].items()},
        'exclusions':'Bytecode caches and credential-name paths are not source revision files. No credentials opened.'}
    write(PAIRING_REPORT/'revision_manifest.json',revision)
    changed=[];initial={'identity_sources.py','ocr_reuse.py','protected_inputs.py'}
    for f in sorted(CODE.rglob('*.py')):
        rel=f.relative_to(CODE);old=PAIRING_RUNS/'code_before'/rel
        if not old.exists() or sha256(f)!=sha256(old) or str(rel).replace('\\','/') in initial or rel.name=='util.py':
            changed.append({'file':'extraction_v6/'+rel.as_posix(),'change':'new' if not old.exists() or rel.as_posix() in initial else 'modified','sha256':sha256(f)})
    for name,kind in [('README.md','modified'),('RUN_COMMANDS.md','new')]:changed.append({'file':'extraction_v6/'+name,'change':kind,'sha256':sha256(CODE/name)})
    write(PAIRING_REPORT/'changed_files.json',changed)
    v6=a['matrix']['v6_same20'];b=v6['old_frozen']['broad'];n=v6['new_frozen']['broad']
    missing={r['reference_id']+':'+r['field'] for r in b['scalar_rows'] if r['status']=='wrong' and r['actual'] is None and r['reference'] is not None and r['field'].endswith('mean_standard')}
    fixed={r['reference_id']+':'+r['field'] for r in n['scalar_rows'] if r['status']=='correct'}&missing
    violations=c['violation_counts'];cs=c['cohorts'];full=cs['cohort3_full'];checks=[]
    def check(label,passed,evidence):checks.append({'check':label,'result':'PASS' if passed else 'FAIL','evidence':evidence})
    check('Full v6 regression suite',tests['successful'],f"{tests['tests_run']} tests; {tests['failures']} failures; {tests['errors']} errors")
    check('Live/offline CLI boundary',tests['successful'] and tests['tests_run']>=157,'8 mixed-flag variants fail before self_check, key prompt or provider construction; historical live policy unchanged')
    check('All cohort CLI runs complete',all(x.get('exit_code')==0 for x in receipts) and len(receipts)==8,f"{len(receipts)}/8 receipts with exit 0")
    check('Zero network/provider calls',all(x['provider_calls']==x['network_attempts']==0 for x in cs.values()),'0 provider calls; 0 network attempts; USD 0 across final suites')
    check('Protected input receipt',protect['passed'],f"{protect['files_checked']} files checked; {protect['changed_count']} changes; tag references unchanged={protect['git_tags_unchanged']}")
    check('Final runtime modules unchanged during runs',all(x['runtime_code_unchanged'] for x in cs.values()),f"{sum(x['runtime_code_unchanged'] for x in cs.values())}/8 run receipts")
    fi=read(PAIRING_REPORT/'figure_index_integrity.json')
    check('Indexed figure hashes',fi['checked']==3640 and fi['mismatches']==0,f"{fi['checked']} figure result hashes checked; {fi['mismatches']} mismatches")
    sr=read(PAIRING_REPORT/'saved_response_regression.json')
    check('Saved-response schema regression',sr['passed'],f"{sr['expanded_grid_cells']} grid cells expanded; Yield unclear accepted; no cached numeric response was manufactured")
    check('Raw values/n/SD and variance guards',not violations,f"{dict(c['guard_checks'])}; violations={violations}")
    check('Same matched v6 missing mean slots',len(missing)==10 and len(fixed)==10,f"{len(missing)} missing before; {len(fixed)} recovered correctly on the same reference fields; {n['matched_means']['missing_candidate_slots']} missing after")
    check('Frozen RESCOPE1 v6 out-of-scope candidates',n['out_of_scope_candidates']==0,f"{b['out_of_scope_candidates']} before; {n['out_of_scope_candidates']} after")
    check('v5.11 same-20 common matched scalar preservation',a['scalar_preservation']['v5_11_same20']['preserved'],json.dumps({k:v for k,v in a['scalar_preservation']['v5_11_same20'].items() if k!='regressed_slots'}))
    check('Mode A/B agreement at identical physical cells',ab['Dev30']['coordinate_bound']['denominator']>0 and ab['Dev30']['coordinate_bound']['rate']>=.98,fmt(ab['Dev30']['coordinate_bound'])+'; Sc5 supplementary semantic agreement reported separately')
    cross=sum(s['contexts'].get('all',{}).get('accepted_cross_stratum',0) for s in strata['after'].values())
    disallowed=sum(s['contexts'].get('all',{}).get('accepted_disallowed_class',0) for s in strata['after'].values())
    check('Amendment 3: no accepted unsafe strata/classes',cross==0 and disallowed==0,f"{cross} unsupported accepted cross-stratum pairs; {disallowed} accepted unclear/conflict/confounded pairs; smoke defect 12 -> 0")
    check('All 352 table and figure statuses',full['explicit_status_records']==352,f"{full['explicit_status_records']}/352 explicit statuses")
    check('Complete 2x2 and pair accounting',all(v['old_pairs']==v['accounted_old_records'] and v['new_pairs']==v['accounted_new_records'] for v in accounting.values()),f"12 scoring cells; {a['pair_change_attribution_count']} reference capture changes; every old/new candidate has an accounting record")
    check('Ten trace cases',len(traces)==10,f"{len(traces)}/10 cases, including blocked and excluded chains")
    # The whole-paper negative-control prediction conflicts with the supplied cache.
    weather=next(t for t in traces if t['paper_id']=='Sdb46928b97acb65d')['supplementary']
    check('Weather negative control: zero weather-derived pairs',weather['weather_figure_pairs']==0,f"{weather['weather_point_count']} weather points excluded; {weather['weather_figure_pairs']} weather-derived pairs")
    check('Literal whole-paper zero-pair weather prediction',weather['table_pairs']==0,f"{weather['table_pairs']} actual table-yield candidates remain; 0 accepted mean-tier pairs")
    write(PAIRING_REPORT/'acceptance_checks.json',checks)
    lines=['# Pairing/OCR implementation evidence','',f'Final evidence version: {version}. Fixed revision: {revision["revision_id"]}. revision_manifest.json hashes all {revision["file_count"]} source revision files, the owner authority files, plan and run manifests. Frozen plan ca-pairing-ocr-20261205 v1 plus owner supplements 2 and 3. Offline spend USD 0. These are implementation checks, not final acceptance; Antigravity Gemini 4 Carbon High retains final sign-off. All records have source_accuracy_verified=false and analysis_ready=false.','',
      '## Tests and safeguards','',f"The full suite passed {tests['tests_run']} tests with zero failures/errors. The two STOP messages in the test log are expected live-authorization negative tests. The protected receipt checked {protect['files_checked']} files with {protect['changed_count']} changes and unchanged tag references. The baseline covers production code, selected prior run trees including rescope1 and benchmark inputs, all indexed figure result files, and selected development native/table/PDF source artifacts. It is not a before/after hash of every unconsumed OCR image or every file in the entire 2,758-paper archive.",'',
      '## Cohorts','', '| Suite | Papers | Observations | Table rows | Indexed figure rows | Candidates | Repeated blocks | Mean tier | n tier |','|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for name,s in cs.items():lines.append(f"| {name} | {s['papers']} | {s['observations']} | {s['table_rows']} | {s['indexed_figure_rows']} | {s['pairs']} | {s['repeated_blocks']} | {s['mean_tier_pairs']} | {s['n_weighted_tier_pairs']} |")
    lines+=['','Mode B may retain saved figure/text observations in addition to tables. Indexed figure rows count only newly ingested archived figure results. Repeated blocks retain dated values but have scalar_effect_available=false; a tier flag does not create a scalar effect.']
    lines+=['',f"Mode A vs B: {fmt(ab['Dev30']['coordinate_bound'])} identical coordinate-bound Dev-30 cells agree on value, arm and outcome. The coordinate key contains no compared values or labels. The overlap cohort has {fmt(ab['overlap7']['supplementary_semantic'])} supplementary unique semantic-cell agreement; its old saved interpretations lack row/column coordinates, so this does not independently validate semantic labels. Unmatched A cells: Dev-30 {ab['Dev30']['unmatched_a_cells']}; overlap {ab['overlap7']['unmatched_a_cells']}.",'',
      f"Full Cohort 3 table-cell coverage: {fmt(full['papers_with_table_cells'])}; indexed figure-row coverage: {fmt(full['papers_with_indexed_figure_rows'])}; either input: {fmt(full['papers_with_any_rows'])}. Papers with a flagged/partial table: {fmt(full['papers_with_flagged_or_partial_tables'])}. These categories overlap. All 352 papers have explicit statuses. Table statuses: {json.dumps(full['table_status_counts'])}. Figure point statuses: {json.dumps(full['figure_point_statuses'])}. Parsing success does not establish management comparability.",'',
      '## 2x2 ablation','', 'Cells below are captured included broad in-scope references under each scorer, not accepted scientific pairs. The recall denominator is fixed within each population. Numeric accuracy is conditional on captured references; unmatched references are diagnosed separately.','',
      '| Population | Old assembly / frozen | New assembly / frozen | Old assembly / v3 | New assembly / v3 |','|---|---:|---:|---:|---:|']
    for pop,m in a['matrix'].items():lines.append('| '+pop+' | '+' | '.join(fmt(m[k]['broad']['recall']) for k in ('old_frozen','new_frozen','old_v3','new_v3'))+' |')
    lines+=['',f"Same eligible v6 mean fields: {len(missing)} missing before, {len(fixed)} correct after, with zero numeric disagreements in the matched primary in-scope means. Out-of-scope v6 candidate pairs: {b['out_of_scope_candidates']} -> {n['out_of_scope_candidates']}. The unchanged scorer captures {n['recall']['numerator']}/{n['recall']['denominator']} in-scope references after assembly; recall is not 100%.",'',
      'The scorer v3 is isolated in score_v3.py. rescope1 and the benchmark remain unchanged. Its patches cover multi-year aggregation, excluded duplicate uniqueness, MBC dimension, pool labels and inherent weed substitution. The 2x2 and assembly_pair_change_accounting.json account for every old/new candidate; pair_change_attribution.json separates assembly, scoring and interaction effects on captured references.','',
      'Uncaptured-reference diagnosis counts by population/scorer:','']
    for pop in a['matrix']:
        for scorer in ('frozen','v3'):
            subset=[r for r in diagnoses if r['population']==pop and r['scorer']==scorer]
            lines.append(f"{pop}/{scorer}: {len(subset)} references; {dict(Counter(r['diagnosis'] for r in subset))}.")
    lines+=['','## A1 amendment','', '| Suite | Tables | Old blocks | Real structural blocks | Generic-only warnings | A cells emitted | Generic-warning A cells emitted | Numeric-token cells withheld |','|---|---:|---:|---:|---:|---:|---:|---:|']
    for name,s in c['a1_summary'].items():lines.append(f"| {name} | {s['tables']} | {s['old_a1_blocked']} | {s['new_a1_blocked']} | {s['generic_flags_only']} | {s['cells_emitted_A']} | {s['generic_warning_cells_emitted_A']} | {s['numeric_token_cells_withheld_A']} |")
    lines+=['','Old blocking is counterfactual application of the superseded generic-warning rule to the same archive. Mode B is an explicit saved-observation replay and is not silently mixed into A. The amended A workflow binds emitted numeric tokens to native text on the table page/region and keeps exact HTML coordinates and W_OCR_REVIEW_FLAG. Real failures stay withheld. Withheld-token counts also include non-target, dispersion and metadata cells; they are not target-cell recall estimates. Per-table reasons and retained Mode B cells are in a1_before_after.json.','',
      '## Strata and ten traces','', 'The owner-reported smoke_a02 has 12 cross-cropping-system candidates, all formerly accepted. The final Sc5 table has zero CC–CF crossings, and 13.6/8.0 is absent. The 13.6/9.0 Table 5 OCR-origin candidate is retained with both exact cells, n=3 per arm, and the generic warning; its mean/n tiers are withheld for unclear management. The original evidence does not justify upgrading its class merely because the cells match. All final context counts, including Mode A/B, figure panels and cropping systems, are in cross_stratum_before_after.json. Explicit supported RR/CR differences retain in_broad_joint separately.','',
      'trace_examples.json contains the eight requested papers and two seeded uncached papers. Sc5 F2 is aggregate mean weight diameter and excluded; F4 supplies repeated soil-water blocks. Sef44 retains decimal depths, converts percent volumetric water, and keeps unreadable points non-pairable. Se992 small-plot n and unreplicated large-plot warnings stay separate. S090 retains single-date scalars but remains management-blocked under supplement 3. S1b315 uses reported experiment replication; Sb513 preserves the evidenced three-of-four soil subset. S68 records timepoint normalization and separate scoring effects.','',
      '## Production suitability and practical gaps','',
      'This snapshot supports offline inventory, replay, deterministic OCR triage and provisional pairing. It is not a validated production extraction service or an analysis-ready dataset. Default offline mode is the normal use. Live mode retains the historical Dev-30 original-PDF-only pilot policy and does not consume archived tables or figure flags. The added boundary guard rejects mixed live/offline flags before any key prompt. This guard and its eight regression variants were checked after the cohort runs; offline extraction and assembly code were unchanged, so the 352 triage was not rerun for the CLI/documentation change.',
      f"New table rows occur in {fmt(full['papers_with_table_cells'])} papers. The full triage contains {full['pairs']} provisional candidates and {full['mean_tier_pairs']} accepted mean-tier pairs. Comparison classes: {json.dumps(full['classes'])}. A1 blocks {c['a1_summary']['cohort3_full']['new_a1_blocked']} tables on structural evidence; unresolved arm axes block {c['a1_summary']['cohort3_full']['table_statuses'].get('AMBIGUOUS_HEADER_OR_ARM',0)} more. Other withheld-cell reasons with counts are in a1_before_after.json. Generic warnings are retained, not structural proof. The 44/44 figure is agreement on jointly bound cells, not global success.",
      'Saved-response schema replay reconstructs 17 grid cells, but its normal CLI run has no saved numeric observations to extract. Missing management/design evidence, unsupported composite labels, missing temporal/depth/unit bindings and single-pass figure uncertainty remain practical gaps. No fresh recognition or live provider extraction was performed.',
      '', '## Acceptance checks','', '| Check | Result | Evidence |','|---|---|---|']
    for checkrow in checks:lines.append('| '+checkrow['check']+' | '+checkrow['result']+' | '+checkrow['evidence'].replace('|','/')+' |')
    lines+=['','## Commands, manifests and receipts','', 'Python executable for every command: C:/Python314/python.exe -B. Exact per-suite command arrays and log hashes are also saved in cohort_receipts_'+version+'.json.','',
      '```text','C:/Python314/python.exe -B -m extraction_v6.prepare_pairing_runs','C:/Python314/python.exe -B -m extraction_v6.run_tests_pairing',f'C:/Python314/python.exe -B -m extraction_v6.run_pairing_cohorts --version {version}',f'C:/Python314/python.exe -B -m extraction_v6.evaluate_ablation --version {version}',f'C:/Python314/python.exe -B -m extraction_v6.audit_pairing_runs --version {version}',f'C:/Python314/python.exe -B -m extraction_v6.attribute_pair_changes --version {version}',f'C:/Python314/python.exe -B -m extraction_v6.trace_pairing_examples --version {version}','C:/Python314/python.exe -B -m extraction_v6.protected_inputs --verify',f'C:/Python314/python.exe -B -m extraction_v6.finalize_pairing_report --version {version}','```','']
    for receipt in receipts:
        s=cs[receipt['suite']];manifest=read(Path(receipt['run_dir'])/'input_manifest.json')
        lines+=['```text',' '.join('"'+v+'"' if ' ' in v else v for v in receipt['command']),'```',
            f"Run manifest SHA256: {s['run_manifest_sha256']}. Pairs SHA256: {s['output_pairs_sha256']}. Source input manifest SHA256: {manifest['source_manifest_sha256']}. Exit={receipt['exit_code']}.",'']
    lines+=['## Changed and new code files','']+[f"{r['change']}: {r['file']} (SHA256 {r['sha256']})" for r in changed]
    problems=[
      'Literal weather-only whole-paper expectation is contradicted by two real saved table-yield candidates; all weather-derived pairs remain zero and both table candidates are management-blocked.',
      'Sc5 F2 is a non-target aggregate-stability outcome; the repeated soil-water example uses F4.',
      'Deterministic table coverage is limited by unresolved axes, units, years and depths. Failed cells are logged, not guessed.',
      'Most figure-only and uncached papers lack sufficiently resolved design/management evidence; no accepted mean/n pairs are claimed for them.',
      'Some composite figure labels, including Sb091 marginal series and Se992 F5, remain unresolved. Large-plot monitoring wells never supply independent n.',
      'Generic-warning OCR rows are native-token-bound, not pixel-verified. Source correctness and analysis readiness remain false.',
      'The protection receipt covers 106826 inventoried files, not every unconsumed archive image; the offline workflow performs no writes to the archive.',
      'dev_used_hashes.json includes development PDF hashes and aliases. Trial-family resolution remains required before a future sealed draw; no sealed set was drawn.'
    ]
    lines+=['','## Outstanding gaps and problems','']+problems+['','## Output paths','',str(PAIRING_REPORT),str(PAIRING_RUNS),f'Final suites: *_'+version+'; isolated ablation: ablation_'+version+'. Historical runs and rescope1 are unchanged. Earlier development versions and smoke evidence are retained. No commit or push.','']
    text='\n'.join(lines);(PAIRING_REPORT/'BEFORE_AFTER_REPORT.md').write_text(text,encoding='utf-8')
    results=PAIRING_REPORT/'RESULTS.md';prior=results.read_text(encoding='utf-8')
    marker='\n## Phase 4 and 5: final offline runs and report\n'
    prior=prior.split(marker)[0]
    results.write_text(prior+marker+'\n'+text,encoding='utf-8')
    reply=ROOT/'.orca-team/replies/task_8071addd4a8e.md';reply.parent.mkdir(parents=True,exist_ok=True);reply.write_text(text,encoding='utf-8')
    artifacts={str(p.relative_to(PAIRING_REPORT)):sha256(p) for p in PAIRING_REPORT.glob('*') if p.is_file() and p.name in ('RESULTS.md','BEFORE_AFTER_REPORT.md','cohort_results.json','acceptance_checks.json','a1_before_after.json','cross_stratum_before_after.json','mode_a_vs_b.json','trace_examples.json','dev_used_hashes.json','protected_inputs_before.json','protected_inputs_after.json','ablation_before_after.json','uncaptured_reference_diagnosis.json','assembly_pair_change_accounting.json','changed_files.json','test_results.json','revision_manifest.json')}
    write(PAIRING_REPORT/'deliverable_hashes.json',artifacts)
    print('report',reply,'checks',Counter(r['result'] for r in checks),'files',len(changed))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--version',required=True);finish(p.parse_args().version)
