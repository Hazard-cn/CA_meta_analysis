"""Offline Step 2 preparation and human benchmark scoring.

No draw runs at import. The CLI draw command requires a prepared, explicit
eligibility frame. Pre-scan generation accepts only selection/PDF identity,
never a pipeline directory. Workbook release checks the pre-scan hash first.
"""
import argparse
import csv
import hashlib
import json
import math
import random
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from part_c_common import (SOC_TIER1, TIER1_ARM, equivalent, number, read_csv,
                           read_json, sha256, value_from_csv, write_csv, write_json)
from part_c_score import require, metric, distribution, workbook_reader
from part_c_workbook import append_values, dropdown, format_sheet

BASE = Path(__file__).resolve().parent
PRESCAN_FIELDS = ('paper_id','pdf_path','pdf_sha256','eligibility','experiments_or_sites',
                  'target_tables','target_figures','outcomes','arm_count','expected_pairs',
                  'reviewer','completed_at','minutes')
CORE_VALUES = ('treatment_mean_standard','control_mean_standard','treatment_n','control_n',
               'treatment_sd_standard','control_sd_standard')
CORE_VALUE_CONFIGS = {
    'matched_pair_mean_n_sd': dict(fields=CORE_VALUES,
        definition='Per matched pair: treatment and control mean, n and SD; each checked scalar is one value'),
    'matched_pair_means': dict(fields=CORE_VALUES[:2],
        definition='Per matched pair: treatment and control mean; each checked scalar is one value'),
}
DEFAULT_CORE_VALUE_CONFIG = 'matched_pair_mean_n_sd'
METHOD_CONFIRMATION = 'pending method confirmation at Gate C'
PAIR_KEY = ('paper_id','comparison_id','treatment_observation_id','control_observation_id')
THRESHOLDS = dict(completion=.85,pair_recall=.85,pair_precision=.95,core_value_accuracy=.97,
                  lnrr_within_002=.95,effect_flag_leakage=.02)


def new_output(path, protected=()):
    path = Path(path).resolve()
    require(not path.exists(), 'Output exists; preserve frozen evidence: '+str(path))
    for source in protected:
        source = Path(source).resolve()
        require(path!=source and not path.is_relative_to(source), 'Output overlaps a protected source')
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def draw(frame_path, output, seed, count=30):
    frame = read_json(frame_path)
    require(bool(frame.get('eligibility_provenance')), 'Frame requires eligibility/exclusion provenance')
    papers = frame['papers']
    require(len({p['paper_id'] for p in papers})==len(papers), 'Duplicate frame paper')
    required = ('main_cohort','survey','pilot','wave1','already_audited','high_risk')
    for p in papers:
        require(all(type(p.get(k)) is bool for k in required), 'Every frame paper needs explicit eligibility booleans')
        require(bool(p.get('pdf_path')) and bool(p.get('pdf_sha256')), 'Frame lacks PDF identity')
    pool = sorted((p for p in papers if p['main_cohort'] and not any(p[k] for k in required[1:])), key=lambda p:p['paper_id'])
    require(0<count<=len(pool), 'Draw size exceeds eligible frame')
    selected = random.Random(seed).sample(pool,count)
    result = dict(seed=seed,algorithm='random.Random(seed).sample(sorted eligible paper_id, n)',
                  frame_path=str(Path(frame_path).resolve()),frame_sha256=sha256(frame_path),
                  frame_size=len(papers),eligible_size=len(pool),excluded_size=len(papers)-len(pool),
                  eligibility_provenance=frame['eligibility_provenance'],
                  papers=[{k:p[k] for k in ('paper_id','pdf_path','pdf_sha256')} for p in selected],
                  created_utc=datetime.now(timezone.utc).isoformat(),provider_calls=0,spend=0)
    output = new_output(output,[frame_path])
    write_json(output,result)
    return result


def prescan(selection_path, output):
    selection = read_json(selection_path)
    require(len({p['paper_id'] for p in selection['papers']})==len(selection['papers']), 'Repeated selected paper')
    rows = []
    for paper in selection['papers']:
        require(sha256(paper['pdf_path'])==paper['pdf_sha256'], 'Selected PDF hash changed')
        rows.append({k:paper[k] if k in ('paper_id','pdf_path','pdf_sha256') else '' for k in PRESCAN_FIELDS})
    output = new_output(output,[selection_path])
    write_csv(output,rows,PRESCAN_FIELDS)
    return rows


def prescan_rows(path, selection):
    rows = read_csv(path)
    selected = {p['paper_id']:p for p in selection['papers']}
    require(len(rows)==len(selected) and {r['paper_id'] for r in rows}==set(selected), 'Pre-scan/selection identity mismatch')
    for row in rows:
        p = selected[row['paper_id']]
        require(row['pdf_path']==p['pdf_path'] and row['pdf_sha256']==p['pdf_sha256'], 'Pre-scan PDF identity changed')
        require(row['eligibility'] in ('yes','no','doubt'), 'Pre-scan eligibility missing')
        require(bool(row['reviewer']) and bool(row['completed_at']), 'Pre-scan human completion missing')
        for name in ('experiments_or_sites','arm_count','expected_pairs'):
            value = number(row[name])
            require(value is not None and value>=0 and value.is_integer(), 'Pre-scan requires nonnegative '+name)
        require(number(row['minutes']) is not None and number(row['minutes'])>=0, 'Pre-scan minutes missing')
        for name in ('target_tables','target_figures','outcomes'):
            values = json.loads(row[name])
            require(isinstance(values,list) and all(isinstance(v,str) and v.strip() for v in values), 'Pre-scan lists must be explicit JSON arrays')
    return rows


def lock_prescan(selection_path, prescan_path, output):
    selection = read_json(selection_path)
    rows = prescan_rows(prescan_path,selection)
    result = dict(selection_path=str(Path(selection_path).resolve()),selection_sha256=sha256(selection_path),
        prescan_path=str(Path(prescan_path).resolve()),prescan_sha256=sha256(prescan_path),
        papers=[r['paper_id'] for r in rows], locked_utc=datetime.now(timezone.utc).isoformat(),
        blind_human_prescan=True)
    output = new_output(output,[selection_path,prescan_path])
    write_json(output,result)
    return result


def verify_lock(lock_path):
    lock = read_json(lock_path)
    require(lock.get('blind_human_prescan') is True, 'Blind pre-scan not locked')
    for name in ('selection','prescan'):
        require(sha256(lock[name+'_path'])==lock[name+'_sha256'], 'Locked '+name+' changed')
    selection = read_json(lock['selection_path'])
    scans = prescan_rows(lock['prescan_path'],selection)
    require(lock['papers']==[r['paper_id'] for r in scans], 'Locked paper list changed')
    return lock,selection,scans


def pair_id(pair):
    require(all(pair.get(k) for k in PAIR_KEY), 'Candidate pair lacks its full identity')
    return json.dumps([pair[k] for k in PAIR_KEY],ensure_ascii=False,separators=(',',':'))


def pair_display(pair):
    fields = PAIR_KEY + CORE_VALUES + ('experiment_id','treatment_arm_id','control_arm_id',
        'treatment_arm_label','control_arm_label','outcome_domain','outcome_metric','crop',
        'year','season','timepoint','soil_depth_top_cm','soil_depth_bottom_cm','unit_standard',
        'measurement_basis','is_marginal_mean','flag_codes','mean_tier_pass','n_weighted_tier_pass',
        'var_weighted_tier_pass','table_figure_id','treatment_provenance','control_provenance')
    result = {k:pair.get(k) for k in fields}
    require(len(json.dumps(result,ensure_ascii=False))<32000, 'Candidate display exceeds Excel cell capacity')
    return result


def tier1_groups(inventory, core_tables=None):
    groups = {}
    site_fields = ('country','admin1','latitude','longitude','coordinate_precision')
    schemas = (('treatment_arms','arm_id',TIER1_ARM),('site_registry','site_id',site_fields),
               ('experiments','experiment_id',site_fields),
               ('comparisons','comparison_id',('cointerventions_balanced',)),
               ('metric_registry','metric_id',SOC_TIER1))
    for registry,key,fields in schemas:
        for record in inventory.get(registry,[]):
            if registry=='metric_registry' and record.get('outcome_domain')!='SOC':
                continue
            if registry=='experiments' and inventory.get('site_registry'):
                continue
            source = record.get('metadata',record)
            for field in fields:
                value = record.get(field) if field in ('latitude','longitude','coordinate_precision') else source.get(field)
                signature = json.dumps([registry,field,value],sort_keys=True,ensure_ascii=False)
                group = groups.setdefault(signature,dict(group_id=hashlib.sha256(signature.encode()).hexdigest()[:20],
                    entity=registry,field=field,value=value,members=[]))
                group['members'].append(record[key])
    if any(m.get('outcome_domain')=='SOC' for m in inventory.get('metric_registry',[])):
        require(core_tables is not None, 'SOC verification requires core_tables.json for BD scope')
        for row in core_tables.get('observations',[]):
            if row.get('supporting_variable')!='bulk_density':
                continue
            rid = row.get('arm_observation_id')
            require(bool(rid), 'BD observation lacks identity')
            signature = 'bulk_density:'+rid
            require(signature not in groups, 'Duplicate BD observation')
            groups[signature] = dict(group_id=hashlib.sha256(signature.encode()).hexdigest()[:20],
                entity='arm_observations',field='bulk_density',members=[rid],
                value={k:row.get(k) for k in ('mean_value','unit_reported','arm_id','soil_depth_top_cm','soil_depth_bottom_cm','table_figure_id')})
    return list(groups.values())


def build_verification(lock_path, paper_id, pipeline_folder, output):
    lock,selection,scans = verify_lock(lock_path)
    require(paper_id in lock['papers'], 'Paper outside locked selection')
    paper = next(p for p in selection['papers'] if p['paper_id']==paper_id)
    require(sha256(paper['pdf_path'])==paper['pdf_sha256'], 'Selected PDF changed after pre-scan')
    scan = next(r for r in scans if r['paper_id']==paper_id)
    folder = Path(pipeline_folder)
    input_names = ['pairs.json','inventory.json','source_bundle.json']
    missing_outputs = [n for n in input_names if not (folder/n).is_file()]
    pairs = read_json(folder/'pairs.json') if (folder/'pairs.json').is_file() else []
    inv = read_json(folder/'inventory.json') if (folder/'inventory.json').is_file() else {}
    has_soc = any(m.get('outcome_domain')=='SOC' for m in inv.get('metric_registry',[]))
    if has_soc:
        input_names.append('core_tables.json')
        if not (folder/'core_tables.json').is_file():
            missing_outputs.append('core_tables.json')
    core_tables = read_json(folder/'core_tables.json') if has_soc and (folder/'core_tables.json').is_file() else {}
    groups = tier1_groups(inv,core_tables)
    if (folder/'source_bundle.json').is_file():
        bundle = read_json(folder/'source_bundle.json')
        require(bundle['pdf_sha256']==paper['pdf_sha256'], 'Pipeline uses a different PDF')
    require(all(p['paper_id']==paper_id for p in pairs), 'Pipeline pair paper mismatch')
    require(len({pair_id(p) for p in pairs})==len(pairs), 'Duplicate candidate pair')
    from openpyxl import Workbook
    wb = Workbook()
    try:
        guide = wb.active
        guide.title = 'Instructions'
        for row in [
            ['Human Step 2 verification','Pipeline outputs are immutable; fill only human columns.'],
            ['Paper',paper_id],['PDF',paper['pdf_path']],['Pre-scan lock SHA256',sha256(lock_path)],
            ['Missing extraction outputs',missing_outputs or 'none'],
            ['Candidate judgments','correct / wrong_field / spurious / not_assessed. Check every candidate.'],
            ['Core values','For wrong_field supply JSON reference_values, checked_fields and wrong_fields; null means confirmed missing.'],
            ['Correct','Confirms all six listed core values, including their missingness; effect_defect remains a separate explicit check.'],
            ['Missed pairs','Add every expected pair absent from candidates with a unique reference_pair_id, source page and table/figure.'],
            ['Coverage','Check every pre-scanned table/figure; confirm pair enumeration only after the complete PDF check.'],
            ['Tier1 groups','Judgment covers all members; member_overrides is a JSON object keyed by member ID.'],
            ['Safety','No data or decisions are applied. source_accuracy_verified=false; analysis_ready=false.']]:
            append_values(guide,row)
        format_sheet(guide,1,{'A':30,'B':100})
        meta = wb.create_sheet('Tier1')
        append_values(meta,['group_id','entity','field','members','pipeline_value','human_status','human_correct_value','human_page','human_location','member_overrides'])
        for group in groups:
            append_values(meta,[group['group_id'],group['entity'],group['field'],group['members'],group['value']])
        dropdown(meta,'F',2,meta.max_row,['ok','wrong','not_in_paper','should_be_unclear','not_assessed'])
        format_sheet(meta,1,{'A':25,'B':24,'C':30,'D':55,'E':45,'F':22,'G':45,'H':15,'I':35,'J':60})
        sheet = wb.create_sheet('Candidates')
        headers = ['candidate_id','pipeline_pair','human_status','wrong_fields','reference_values','checked_fields',
                   'reference_pair_id','human_page','human_location','effect_defect','reason']
        append_values(sheet,headers)
        for pair in pairs:
            append_values(sheet,[pair_id(pair),pair_display(pair)])
        dropdown(sheet,'C',2,sheet.max_row,['correct','wrong_field','spurious','not_assessed'])
        dropdown(sheet,'J',2,sheet.max_row,['yes','no','not_assessed'])
        format_sheet(sheet,1,{'A':45,'B':100,'C':24,'D':40,'E':65,'F':50,'G':35,'H':15,'I':35,'J':22,'K':40})
        missing = wb.create_sheet('Missed pairs')
        append_values(missing,['reference_pair_id','reference_values','human_page','human_location','reason'])
        for _ in range(max(10,int(scan['expected_pairs']))):
            append_values(missing,[None,None,None,None,None])
        format_sheet(missing,1,{'A':40,'B':100,'C':16,'D':40,'E':60})
        coverage = wb.create_sheet('Coverage')
        append_values(coverage,['source_unit','present_in_pipeline','human_checked','missing_description'])
        for unit in json.loads(scan['target_tables'])+json.loads(scan['target_figures']):
            append_values(coverage,[unit,None,None,None])
        dropdown(coverage,'B',2,coverage.max_row,['yes','no','partly'])
        dropdown(coverage,'C',2,coverage.max_row,['yes','no'])
        format_sheet(coverage,1,{'A':40,'B':24,'C':24,'D':90})
        review = wb.create_sheet('Review')
        for row in [['field','human_value'],['reviewer',None],['active_minutes',None],
                    ['pair_enumeration_complete',None],['completion_without_crash','no' if missing_outputs else None],
                    ['independent_checker',None],['check_type',None],['cost_cny',None],['cost_usd',None]]:
            append_values(review,row)
        format_sheet(review,1,{'A':40,'B':60})
        snapshot = dict(paper_id=paper_id,pairs=pairs,groups=groups,eligibility=scan['eligibility'],
            missing_outputs=missing_outputs,
            coverage_units=json.loads(scan['target_tables'])+json.loads(scan['target_figures']),
            lock_sha256=sha256(lock_path),pipeline_hashes={n:sha256(folder/n) if (folder/n).is_file() else None for n in input_names})
        hidden = wb.create_sheet('_frozen_input')
        # Split the complete snapshot, even when one pair exceeds Excel cell limits.
        append_values(hidden,['chunk','json'])
        encoded = json.dumps(snapshot,sort_keys=True,ensure_ascii=False)
        for index in range(0,len(encoded),8000):
            append_values(hidden,[index//8000,encoded[index:index+8000]])
        hidden.sheet_state = 'veryHidden'
        output = new_output(output,[folder,lock['prescan_path'],lock['selection_path']])
        wb.save(output)
        write_json(output.with_suffix('.manifest.json'),dict(workbook_sha256=sha256(output),
            frozen_input_sha256=hashlib.sha256(json.dumps(snapshot,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
            lock_path=str(Path(lock_path).resolve()),lock_sha256=sha256(lock_path),
            pipeline_folder=str(folder.resolve()),pipeline_hashes=snapshot['pipeline_hashes']))
        return snapshot
    finally:
        wb.close()


def parse_json_cell(value, default):
    return json.loads(value) if isinstance(value,str) and value else default if value in (None,'') else value


def read_verification(path):
    manifest = read_json(Path(path).with_suffix('.manifest.json'))
    lock,selection,_ = verify_lock(manifest['lock_path'])
    require(sha256(manifest['lock_path'])==manifest['lock_sha256'], 'Workbook lock identity changed')
    folder = Path(manifest['pipeline_folder'])
    require(all((sha256(folder/n) if (folder/n).is_file() else None)==h for n,h in manifest['pipeline_hashes'].items()), 'Pipeline input changed since workbook release')
    with workbook_reader(path) as wb:
        frozen = list(wb['_frozen_input'].values)[1:]
        require([r[0] for r in frozen]==list(range(len(frozen))), 'Frozen snapshot chunks changed')
        snapshot = json.loads(''.join(r[1] for r in frozen))
        pairs,groups = snapshot['pairs'],snapshot['groups']
        identity = snapshot
        require(hashlib.sha256(json.dumps(snapshot,sort_keys=True,ensure_ascii=False).encode()).hexdigest()==manifest['frozen_input_sha256'],
                'Frozen workbook input edited')
        def table(name):
            data = list(wb[name].values)
            return [dict(zip(data[0],r)) for r in data[1:] if any(v is not None for v in r)]
        candidates = table('Candidates')
        require(len(candidates)==len(pairs) and {r['candidate_id'] for r in candidates}=={pair_id(p) for p in pairs},
                'Candidate rows missing, duplicated, or added')
        index = {pair_id(p):p for p in pairs}
        for row in candidates:
            require(parse_json_cell(row['pipeline_pair'],{})==pair_display(index[row['candidate_id']]), 'Displayed pipeline pair changed')
        metadata = table('Tier1')
        require(len(metadata)==len(groups) and {r['group_id'] for r in metadata}=={g['group_id'] for g in groups},
                'Tier1 groups missing or added')
        group_index = {g['group_id']:g for g in groups}
        for row in metadata:
            g = group_index[row['group_id']]
            require(row['entity']==g['entity'] and row['field']==g['field'] and parse_json_cell(row['members'],[])==g['members']
                    and (value_from_csv(row['pipeline_value']) if isinstance(row['pipeline_value'],str) else row['pipeline_value'])==g['value'], 'Displayed Tier1 group changed')
        coverage = table('Coverage')
        require(len(coverage)==len(identity['coverage_units']) and {r['source_unit'] for r in coverage}==set(identity['coverage_units']), 'Coverage rows changed')
        result = dict(paper_id=identity['paper_id'],eligibility=identity.get('eligibility'),pairs=pairs,candidates=candidates,metadata=metadata,
                      selected_paper_ids=lock['papers'],selection_sha256=lock['selection_sha256'],
                      missing_outputs=identity.get('missing_outputs',[]),
                      missed=table('Missed pairs'),coverage=coverage,review={r['field']:r['human_value'] for r in table('Review')})
        require(result['paper_id'] in lock['papers'], 'Workbook paper outside locked selection')
        require(not result['missing_outputs'] or result['review'].get('completion_without_crash')!='yes',
                'Missing extraction outputs cannot be marked complete')
        return result


def counted(values):
    result = metric(values)
    return dict(result, percentage=100*result['rate'] if result['rate'] is not None else None)


def tier1_judgments(paper):
    """Expand groups by stable member identity; preserve unassessed cells."""
    result = {}
    for group in paper['metadata']:
        members = parse_json_cell(group['members'],[])
        overrides = parse_json_cell(group.get('member_overrides'),{})
        require(isinstance(overrides,dict) and set(overrides)<=set(members), 'Invalid Tier1 member overrides')
        value = group.get('pipeline_value')
        value = value_from_csv(value) if isinstance(value,str) else value
        for member in members:
            override = overrides.get(member,{})
            require(isinstance(override,dict), 'Tier1 override must be an object')
            status = override.get('status',group.get('human_status')) or 'not_assessed'
            require(status in ('ok','wrong','not_in_paper','should_be_unclear','not_assessed'), 'Invalid Tier1 judgment')
            final = override.get('correct_value',group.get('human_correct_value')) if status=='wrong' else value
            final = value_from_csv(final) if isinstance(final,str) else final
            correct = status=='ok' or status=='not_in_paper' and value in (None,'') or status=='should_be_unclear' and value in (None,'','unclear')
            key = (group.get('entity',''),str(member),group['field'])
            require(key not in result, 'Duplicate Tier1 member field')
            reference_available = ('correct_value' in override or group.get('human_correct_value') not in (None,''))
            result[key] = dict(status=status,final=final,reference_available=reference_available,
                               correct=correct if status!='not_assessed' else None,
                               group_id=group.get('group_id'),pipeline_value=value)
    return result


def second_checker_agreement(papers, second_papers):
    primary = {p['paper_id']:p for p in papers}
    secondary = {p['paper_id']:p for p in second_papers}
    require(len(secondary)==len(second_papers) and set(secondary)<=set(primary), 'Invalid second-checker paper scope')
    eligible, verdicts, fields, by_field, by_paper = [],[],[],defaultdict(list),{}
    for pid,other in secondary.items():
        first = primary[pid]
        a,b = first.get('eligibility'),other.get('eligibility')
        require(a in (None,'','yes','no','doubt') and b in (None,'','yes','no','doubt'), 'Invalid eligibility judgment')
        eligibility = a==b if a and b else None
        eligible.append(eligibility)
        left = {r['candidate_id']:r for r in first['candidates']}
        right = {r['candidate_id']:r for r in other['candidates']}
        require(len(left)==len(first['candidates']) and len(right)==len(other['candidates']), 'Duplicate checker candidate')
        require({pair_id(p):p for p in first['pairs']}=={pair_id(p):p for p in other['pairs']}, 'Checkers used different pipeline pairs')
        require(set(left)==set(right)=={pair_id(p) for p in first['pairs']}, 'Second-checker candidate scope mismatch')
        local_verdicts = []
        for key in sorted(left.keys() | right.keys()):
            a,b = left.get(key,{}).get('human_status'),right.get(key,{}).get('human_status')
            require(all(v in (None,'','correct','wrong_field','spurious','not_assessed') for v in (a,b)), 'Invalid second-checker pair verdict')
            local_verdicts.append(a==b if a in ('correct','wrong_field','spurious') and b in ('correct','wrong_field','spurious') else None)
        verdicts.extend(local_verdicts)
        left,right = tier1_judgments(first),tier1_judgments(other)
        local_fields = []
        for key in sorted(left.keys() | right.keys()):
            a,b = left.get(key),right.get(key)
            if a is not None and b is not None:
                require(a['pipeline_value']==b['pipeline_value'], 'Checkers used different Tier1 inputs')
            known = a is not None and b is not None and a['correct'] is not None and b['correct'] is not None
            # Wrong without a corrected reference remains unavailable for value agreement.
            known = known and all(v['status']!='wrong' or v['reference_available'] for v in (a,b))
            agrees = (a['status']==b['status'] and equivalent(a['final'],b['final'])) if known else None
            local_fields.append(agrees)
            by_field[key[2]].append(agrees)
        fields.extend(local_fields)
        by_paper[pid] = dict(eligibility=counted([eligibility]),pair_verdicts=counted(local_verdicts),tier1_fields=counted(local_fields))
    return dict(scope='Independent second human files; no model substitution',
        doubly_checked_papers=len(secondary),paper_ids=sorted(secondary),
        not_doubly_checked_papers=len(primary)-len(secondary),
        eligibility=counted(eligible),pair_verdicts=counted(verdicts),tier1_fields=counted(fields),
        tier1_by_field={k:counted(v) for k,v in sorted(by_field.items())},by_paper=by_paper)


def score_benchmark(papers, second_papers=(), core_value_config=DEFAULT_CORE_VALUE_CONFIG):
    require(len({p['paper_id'] for p in papers})==len(papers), 'Duplicate benchmark paper')
    bound = [p for p in papers if 'selected_paper_ids' in p]
    if bound:
        selected = bound[0]['selected_paper_ids']
        require(len(bound)==len(papers) and all(p['selected_paper_ids']==selected and
            p['selection_sha256']==bound[0]['selection_sha256'] for p in bound), 'Primary workbooks use different locked selections')
        require({p['paper_id'] for p in papers}==set(selected), 'Incomplete primary input set: every locked selected paper needs a workbook')
    require(core_value_config in CORE_VALUE_CONFIGS, 'Unknown core-value configuration')
    core_spec = CORE_VALUE_CONFIGS[core_value_config]
    core_fields = core_spec['fields']
    completion, precision, core, lnrr, leakage, tier1, tier1_groups_checked, coverage = [],[],[],[],[],[],[],[]
    field_values, field_by_paper = defaultdict(list), {}
    core_by_field = {k:[] for k in core_fields}
    excluded_missing = {k:0 for k in core_fields}
    unassessed_candidate_pairs = 0
    matched = missed_count = 0
    recall_pending = []
    times,cost_cny,cost_usd = [],[],[]
    details = []
    from flag_rules import FLAGS
    for paper in papers:
        pid = paper['paper_id']
        review = paper['review']
        complete = review.get('completion_without_crash')
        require(complete in (None,'','yes','no','not_assessed'), 'Invalid completion judgment')
        require(not paper.get('missing_outputs') or complete!='yes', 'Missing extraction outputs cannot be marked complete')
        completion.append(True if complete=='yes' else False if complete=='no' else None)
        times.append(review.get('active_minutes'))
        cost_cny.append(review.get('cost_cny'))
        cost_usd.append(review.get('cost_usd'))
        index = {pair_id(p):p for p in paper['pairs']}
        require(len(index)==len(paper['pairs']) and len(paper['candidates'])==len(index), 'Candidate scope mismatch')
        seen_candidates, references = set(), set()
        local_match = 0
        for row in paper['candidates']:
            iid = row['candidate_id']
            require(iid in index and iid not in seen_candidates, 'Unknown or repeated candidate')
            seen_candidates.add(iid)
            pair = index[iid]
            status = row.get('human_status') or 'not_assessed'
            require(status in ('correct','wrong_field','spurious','not_assessed'), 'Invalid candidate judgment')
            if status=='not_assessed':
                precision.append(None)
                unassessed_candidate_pairs += 1
                lnrr.append(None)
                leakage.append(None)
                continue
            require(number(row.get('human_page')) is not None and bool(row.get('human_location')), 'Candidate source location missing')
            precision.append(status!='spurious')
            defect = row.get('effect_defect')
            require(defect in (None,'','yes','no','not_assessed'), 'Invalid effect-defect judgment')
            effect_flag = any(FLAGS.get(c,{}).get('blocks')=='effect' for c in pair.get('flag_codes',[]))
            leakage.append((defect=='yes' and not effect_flag) if defect in ('yes','no') else None)
            if status=='spurious':
                continue
            rid = row.get('reference_pair_id')
            require(bool(rid) and rid not in references, 'Matched pair needs unique human reference_pair_id')
            references.add(rid)
            matched += 1
            local_match += 1
            if status=='correct':
                values = {k:pair.get(k) for k in CORE_VALUES}
                checked = set(CORE_VALUES)
            else:
                values = parse_json_cell(row.get('reference_values'),{})
                checked = set(parse_json_cell(row.get('checked_fields'),[]))
                wrong = parse_json_cell(row.get('wrong_fields'),[])
                require(isinstance(values,dict) and checked<=set(CORE_VALUES) and checked<=set(values)
                        and isinstance(wrong,list) and bool(wrong), 'Wrong-field row lacks explicit fields and reference values')
            for field in CORE_VALUES:
                expected = values.get(field)
                old = pair.get(field)
                if field not in core_fields:
                    continue
                if field in checked and old in (None,'') and expected in (None,''):
                    excluded_missing[field] += 1
                    continue
                value = equivalent(old,expected,'number') if field in checked else None
                core.append(value)
                core_by_field[field].append(value)
            means = ('treatment_mean_standard','control_mean_standard')
            nums = [number(d.get(k)) for d in (pair,values) for k in means]
            if set(means)<=checked and all(v is not None and v>0 for v in nums):
                delta = abs(math.log(nums[0]/nums[1])-math.log(nums[2]/nums[3]))
                lnrr.append(delta<=.02+1e-12)
            else:
                delta = None
                lnrr.append(None)
            details.append(dict(paper_id=pid,candidate_id=iid,reference_pair_id=rid,absolute_delta_lnrr=delta))
        for row in paper['missed']:
            rid = row.get('reference_pair_id')
            require(bool(rid) and rid not in references, 'Missed pair must be unique and not matched already')
            require(number(row.get('human_page')) is not None and bool(row.get('human_location')) and bool(parse_json_cell(row.get('reference_values'),{})),
                    'Missed pair requires reference fields and source')
            references.add(rid)
            missed_count += 1
        units_checked = True
        for row in paper['coverage']:
            value = row.get('present_in_pipeline')
            assessed = row.get('human_checked')=='yes' and value in ('yes','no','partly')
            coverage.append(value=='yes' if assessed else None)
            units_checked = units_checked and assessed
        if review.get('pair_enumeration_complete')!='yes' or not units_checked or any((r.get('human_status') or 'not_assessed')=='not_assessed' for r in paper['candidates']):
            recall_pending.append(pid)
        local_fields, local_groups = defaultdict(list),defaultdict(list)
        for key,judgment in tier1_judgments(paper).items():
            value = judgment['correct']
            tier1.append(value)
            field_values[key[2]].append(value)
            local_fields[key[2]].append(value)
            local_groups[judgment['group_id']].append(value)
        field_by_paper[pid] = {k:counted(v) for k,v in sorted(local_fields.items())}
        tier1_groups_checked.extend(all(v) if v and all(x is not None for x in v) else None for v in local_groups.values())
    recall_denominator = matched+missed_count
    recall = dict(numerator=matched,denominator=recall_denominator,
                  rate=matched/recall_denominator if recall_denominator and not recall_pending else None,
                  conditional_observed_rate=matched/recall_denominator if recall_denominator else None,
                  missed_pairs=missed_count,not_assessed_papers=len(recall_pending),scope_papers=len(papers),
                  not_assessed_share=len(recall_pending)/len(papers) if papers else None,pending_paper_ids=recall_pending)
    completion_metric = metric(completion)
    completion_metric.update(assessed_papers=completion_metric['denominator'], denominator=len(papers),
        rate=completion_metric['numerator']/len(papers) if papers else None,
        scope_binding='full_locked_selection' if bound else 'unlocked_input_not_a_sample_claim',
        missing_output_paper_ids=[p['paper_id'] for p in papers if p.get('missing_outputs')])
    result = dict(completion=completion_metric,pair_precision=metric(precision),pair_recall=recall,
                  core_value_accuracy=dict(counted(core),fields=list(core_fields),configuration=core_value_config,
                      definition=core_spec['definition'],method_status=METHOD_CONFIRMATION,
                      denominator_definition='Assessed scalar values on matched pairs, excluding confirmed missing in both pipeline and reference',
                      matched_pairs=matched,configured_value_slots=matched*len(core_fields),
                      excluded_both_missing=sum(excluded_missing.values()),excluded_both_missing_by_field=excluded_missing,
                      unassessed_candidate_pairs=unassessed_candidate_pairs,
                      by_field={k:counted(v) for k,v in core_by_field.items()}),
                  lnrr_within_002=metric(lnrr),effect_flag_leakage=metric(leakage),
                  tier1_field_agreement=dict(counted(tier1),by_field={k:counted(v) for k,v in sorted(field_values.items())},
                      by_paper=field_by_paper,scope='Workbook Tier1 metadata member fields, coordinates and SOC bulk-density observations; pair core values reported separately'),
                  tier1_group_agreement=metric(tier1_groups_checked),
                  coverage=metric(coverage),minutes=distribution(times),cost_cny=distribution(cost_cny),
                  cost_usd=distribution(cost_usd),pair_comparisons=details,
                  checker_agreement=second_checker_agreement(papers,second_papers),
                  source_accuracy_verified=False,analysis_ready=False)
    result['thresholds'] = {k:dict(threshold=v,direction='maximum' if k=='effect_flag_leakage' else 'minimum',
        status='not_assessed' if result[k]['rate'] is None else
               'met' if (result[k]['rate']<=v if k=='effect_flag_leakage' else result[k]['rate']>=v) else 'missed')
        for k,v in THRESHOLDS.items()}
    if not bound or completion_metric['not_assessed']:
        result['thresholds']['completion']['status'] = 'not_assessed'
    return result


def export_scores(workbooks, output, second_workbooks=(), core_value_config=DEFAULT_CORE_VALUE_CONFIG):
    output = new_output(output)
    papers = [read_verification(p) for p in workbooks]
    require(bool(papers) and all('selected_paper_ids' in p for p in papers), 'Score export requires the locked primary selection')
    result = score_benchmark(papers,[read_verification(p) for p in second_workbooks],core_value_config)
    write_json(output/'scores.json',result)
    core = result['core_value_accuracy']
    agreement = result['checker_agreement']
    lines = ['# Step 2 score report','',
        'Synthetic or human accuracy depends on the supplied workbooks; this tool does not verify PDF evidence.',
        '',f"Core-value configuration: {core['configuration']}.",core['definition']+'.',
        core['method_status']+'.',core['denominator_definition']+'.',
        f"Correct/assessed: {core['numerator']}/{core['denominator']}; percent: {core['percentage']}; "
        f"not assessed: {core['not_assessed']}; both missing and excluded: {core['excluded_both_missing']}; "
        f"matched-pair slots: {core['configured_value_slots']}; unassessed candidate pairs: {core['unassessed_candidate_pairs']}.",
        '',f"Second-human agreement on {agreement['doubly_checked_papers']} papers:"]
    for name in ('eligibility','pair_verdicts','tier1_fields'):
        value = agreement[name]
        lines.append(f"{name}: {value['numerator']}/{value['denominator']} ({value['percentage']}%); not assessed {value['not_assessed']}.")
    lines.extend(['','Tier-1 agreement with the primary human, per field:'])
    for name,value in result['tier1_field_agreement']['by_field'].items():
        lines.append(f"{name}: {value['numerator']}/{value['denominator']} ({value['percentage']}%); not assessed {value['not_assessed']}.")
    lines.extend(['','source_accuracy_verified=false; analysis_ready=false.'])
    (output/'SCORE_REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    verified,log = [],[]
    for paper in papers:
        for row in paper['candidates']:
            log.append(dict(paper_id=paper['paper_id'],**row))
            if row.get('human_status') in ('correct','wrong_field'):
                pair = next(p for p in paper['pairs'] if pair_id(p)==row['candidate_id'])
                reference = dict(pair)
                if row['human_status']=='wrong_field':
                    reference.update(parse_json_cell(row.get('reference_values'),{}))
                verified.append(dict(reference,source='matched',reference_pair_id=row['reference_pair_id'],
                    human_page=row['human_page'],human_location=row['human_location']))
        for row in paper['missed']:
            verified.append(dict(parse_json_cell(row['reference_values'],{}),paper_id=paper['paper_id'],source='missed',
                reference_pair_id=row['reference_pair_id'],human_page=row['human_page'],human_location=row['human_location']))
    def csv_rows(path, rows):
        fields = list(dict.fromkeys(k for r in rows for k in r)) or ['paper_id']
        write_csv(path,[{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in rows],fields)
    csv_rows(output/'verified_pairs.csv',verified)
    csv_rows(output/'verification_log.csv',log)
    write_json(output/'score_manifest.json',dict(workbooks={str(p):sha256(p) for p in workbooks},
        second_workbooks={str(p):sha256(p) for p in second_workbooks},core_value_config=core_value_config,
        outputs={str(p.relative_to(output)):sha256(p) for p in output.rglob('*') if p.is_file()},
        frozen_reference=False,freeze_requires_gate_D=True))
    return result


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command',required=True)
    p = sub.add_parser('draw')
    p.add_argument('--frame',required=True,type=Path)
    p.add_argument('--output',type=Path,default=BASE/'benchmarks/selection.json')
    p.add_argument('--seed',required=True,type=int)
    p.add_argument('--count',type=int,default=30)
    p = sub.add_parser('prescan')
    p.add_argument('--selection',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path)
    p = sub.add_parser('lock')
    p.add_argument('--selection',required=True,type=Path)
    p.add_argument('--prescan',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path)
    p = sub.add_parser('workbook')
    p.add_argument('--lock',required=True,type=Path)
    p.add_argument('--paper-id',required=True)
    p.add_argument('--pipeline-folder',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path)
    p = sub.add_parser('score')
    p.add_argument('--workbooks',required=True,nargs='+',type=Path)
    p.add_argument('--second-workbooks',nargs='*',type=Path,default=[])
    p.add_argument('--core-value-config',choices=sorted(CORE_VALUE_CONFIGS),default=DEFAULT_CORE_VALUE_CONFIG)
    p.add_argument('--output',required=True,type=Path)
    args = parser.parse_args()
    if args.command=='draw':
        draw(args.frame,args.output,args.seed,args.count)
    elif args.command=='prescan':
        prescan(args.selection,args.output)
    elif args.command=='lock':
        lock_prescan(args.selection,args.prescan,args.output)
    elif args.command=='workbook':
        build_verification(args.lock,args.paper_id,args.pipeline_folder,args.output)
    else:
        export_scores(args.workbooks,args.output,args.second_workbooks,args.core_value_config)
