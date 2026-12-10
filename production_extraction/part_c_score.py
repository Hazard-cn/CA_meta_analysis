"""Offline Part C export and scoring; human judgments and consensus stay separate.

CLI requires the frozen packet containing CROSSWALK.csv, the original sheet
folder, routing.json, spot_check.json and the filled workbook. It never reads
checker answer/lock folders, writes canonical decisions, or applies corrections.
A typed human "wrong" judgment confirms a human correction. Optional approved-rule
resolutions and model adjudications remain separately labelled, including pending
hard cases. Neither path applies corrections to the source data.
"""
import argparse
import csv
import json
import math
from contextlib import contextmanager
from collections import Counter, defaultdict
from pathlib import Path
from part_c_common import (CHECKERS, STATUSES, TIER1_ARM, SOC_TIER1, equivalent,
    load_packets, number, read_csv, read_json, sha256, value_from_csv, write_csv, write_json)
from part_c_check import ACCEPTED_LABELS, answer_agrees, confirms, correction_errors, escalated_items

RESOLUTION_PROVENANCE = ('rule_resolved', 'user_batch_accepted_correction', 'model_adjudicated')
RESOLUTION_LABELS = RESOLUTION_PROVENANCE + ('model_adjudicated_pending_user',)
COMPOSITE_LABELS = ACCEPTED_LABELS + RESOLUTION_LABELS


def require(condition, message):
    if not condition:
        raise ValueError(message)  # raise-class: input_integrity


@contextmanager
def workbook_reader(path, read_only=True):
    """Own the OS stream too: interrupted lazy row iterators can retain ZIP handles."""
    from openpyxl import load_workbook
    with Path(path).open('rb') as stream:
        workbook = load_workbook(stream, data_only=False, read_only=read_only)
        try:
            yield workbook
        finally:
            workbook.close()


def metric(values, total=None):
    known = [v for v in values if v is not None]
    n = len(known)
    total = len(values) if total is None else total
    require(total >= n, 'Metric total is smaller than assessed denominator')
    return dict(numerator=sum(bool(v) for v in known), denominator=n,
                rate=sum(bool(v) for v in known)/n if n else None,
                scope_total=total, not_assessed=total-n,
                not_assessed_share=(total-n)/total if total else None)


def quantile(values, p):
    values = sorted(values)
    if not values:
        return None
    index = (len(values)-1)*p
    low = int(index)
    return values[low] + (values[min(low+1, len(values)-1)]-values[low])*(index-low)


def distribution(values):
    values = [float(v) for v in values if number(v) is not None]
    q1, q3 = quantile(values, .25), quantile(values, .75)
    return dict(n=len(values), median=quantile(values, .5), q1=q1, q3=q3,
                iqr=q3-q1 if q1 is not None else None, quantile_method='linear (n-1)*p')


def error_bound(errors, assessed):
    """One-sided exact binomial 95% upper bound; assumptions stated in output."""
    if not assessed:
        return None
    if errors == assessed:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(70):
        mid = (lo+hi)/2
        cdf = sum(math.comb(assessed, k)*mid**k*(1-mid)**(assessed-k) for k in range(errors+1))
        if cdf > .05:
            lo = mid
        else:
            hi = mid
    return (lo+hi)/2


def distance_km(left, right):
    values = [number(v.get(k)) for v in (left, right) for k in ('latitude','longitude')]
    if any(v is None for v in values):
        return None
    a,b,c,d = map(math.radians, values)
    h = math.sin((c-a)/2)**2 + math.cos(a)*math.cos(c)*math.sin((d-b)/2)**2
    return 6371.0088*2*math.asin(math.sqrt(min(1, max(0, h))))


# Fixed historical evidence, not an inference from model agreement. Repeated in
# each diagnostic table with its provenance; never counted as human judgments.
PART_B_TECHNICAL_EVIDENCE = dict(requests=14, finish_reason_stop=14,
    unrecovered_truncations=0, accepted_unknown_ids=0,
    source='reports/v5_11_20261129/part_B_delivery/PART_B_REPORT.md; T2b frozen contract')


def diagnostic(value, threshold, direction='minimum'):
    rate = value['rate']
    return dict(value, threshold=threshold, direction=direction, diagnostic_only=True,
        status='not_assessed' if rate is None else 'met' if
        (rate >= threshold if direction=='minimum' else rate <= threshold) else 'missed')


def task9_diagnostics(table, coordinates, bd_recall, technical):
    """Historical Task 9 is retired: these observations never operate a gate."""
    def tiers(groups):
        # Provenance breakdowns are not rate metrics for Task 9 diagnostics.
        return {key:{weight:diagnostic(measures[weight],.95) for weight in ('row_weighted','group_weighted')}
                for key,measures in groups.items()}
    return dict(diagnostic_only=True, automatic_gate=False,
        tier1_by_field=tiers(table['tier1_by_field']),
        tier1_by_paper=tiers(table['tier1_by_paper']),
        tier1_by_paper_and_field={p:tiers(fields) for p,fields in table['tier1_by_paper_and_field'].items()},
        printed_coordinate_exact_conversion=diagnostic(coordinates,1.0),
        no_unrecovered_truncation=dict(status='met' if technical['unrecovered_truncations']==0 else 'missed',
            threshold=0, observed=technical['unrecovered_truncations'], evidence=technical,
            evidence_scope='shared Part B technical evidence; not a source-accuracy judgment', diagnostic_only=True),
        no_accepted_unknown_id=dict(status='met' if technical['accepted_unknown_ids']==0 else 'missed',
            threshold=0, observed=technical['accepted_unknown_ids'], evidence=technical,
            evidence_scope='shared Part B technical evidence; not a source-accuracy judgment', diagnostic_only=True),
        bd_table_recall=diagnostic(bd_recall,.90))


def workbook_answers(path, items):
    with workbook_reader(path) as wb:
        by_id = {i['item_id']: i for i in items}
        answers, minutes, decisions = {}, {}, []
        for sheet in wb:
            if sheet.title in ('Instructions', 'Decisions'):
                continue
            require(sheet.title in {i['paper_id'] for i in items}, 'Unknown paper tab: '+sheet.title)
            raw_minutes = sheet['F3'].value
            minutes[sheet.title] = number(raw_minutes)
            require(raw_minutes in ('', None) or minutes[sheet.title] is not None and minutes[sheet.title]>=0, 'Invalid active minutes')
            headers = [c.value for c in sheet[5]]
            require('item_id' in headers and 'human_status' in headers, 'Missing human workbook columns')
            for cells in sheet.iter_rows(min_row=6):
                row = {key:cell.value for key,cell in zip(headers, cells) if key}
                iid = row.get('item_id')
                if not iid:
                    continue
                require(iid in by_id and iid not in answers, 'Unknown or duplicate human item: '+str(iid))
                require(by_id[iid]['paper_id']==sheet.title, 'Human item moved to another paper')
                status = row.get('human_status') or 'pending'
                require(status in STATUSES+('pending',), 'Invalid human status')
                answer = dict(item_id=iid, status=status, physical_page=row.get('human_page'),
                              location=row.get('human_location'), quote=row.get('human_quote'))
                if status == 'wrong':
                    value = row.get('human_correct_value')
                    require(value is not None, 'Wrong requires an explicit value (use JSON null for missing)')
                    answer['correct_value'] = value_from_csv(value) if isinstance(value,str) else value
                overrides = row.get('human_member_overrides')
                answer['member_overrides'] = value_from_csv(overrides) if overrides else []
                require(isinstance(answer['member_overrides'], list), 'Member overrides must be a JSON list')
                known = {m['entity_id'] for m in by_id[iid]['members']}
                seen = set()
                for override in answer['member_overrides']:
                    require(isinstance(override,dict) and override.get('entity_id') in known and override['entity_id'] not in seen,
                            'Unknown or repeated member override')
                    seen.add(override['entity_id'])
                    validate_human(override, by_id[iid])
                validate_human(answer, by_id[iid])
                answers[iid] = answer
        if 'Decisions' in wb.sheetnames:
            sheet = wb['Decisions']
            headers = [c.value for c in sheet[2]]
            for cells in sheet.iter_rows(min_row=3):
                row = {key:cell.value for key,cell in zip(headers,cells) if key}
                if not row.get('decision_id'):
                    continue
                choice = row.get('human_decision') or 'pending'
                require(choice in [v.strip() for v in row['options'].split('|')], 'Decision outside supplied options')
                checked = row.get('source/crop check performed')
                if choice == 'verify_all':
                    require(checked in ('yes', 'true', True, '已核对', '是'), 'verify_all requires the human crop check')
                options = {v.strip() for v in row['options'].split('|')}
                target = 'eligibility_decisions.csv' if {'include','exclude','secondary'}<=options else 'record_decisions.csv'
                decisions.append(dict(decision_id=row['decision_id'], paper_id=row['paper_id'], decision=choice,
                    reason=row.get('human_reason') or '', human_source_check=checked or '',
                    canonical_file=target, scope='', target_id='', record_id='', fingerprint='', flag_codes='',
                    canonical_binding_status='pending_T3_target_and_fingerprint_binding',
                    origin='human_workbook', canonical_write_authorized=False))
        return answers, minutes, decisions


def validate_human(answer, item):
    status = answer.get('status')
    require(status in STATUSES+('pending',), 'Invalid human answer status')
    if status in ('pending','cannot_tell'):
        return
    page = number(answer.get('physical_page'))
    require(page is not None and page>0 and page.is_integer(), 'Human judgment requires a physical PDF page')
    require(bool(answer.get('location')) and bool(answer.get('quote')), 'Human judgment requires a location and quote')
    if status == 'wrong':
        require('correct_value' in answer, 'Human correction lacks a value')
        require(not correction_errors(answer['correct_value'], item), 'Invalid human correction shape or vocabulary')


def item_result(answer, item, entity_id=None):
    if not answer:
        return None, None
    selected = next((m for m in answer.get('member_overrides',[]) if m['entity_id']==entity_id), answer)
    if selected.get('status') in ('pending','cannot_tell'):
        return None, selected
    return confirms(selected, item), selected


def coordinate_result(item, answer, entity_id, consensus=False):
    correct, effective = item_result(answer, item, entity_id)
    reference = None
    if effective and correct is not None:
        if effective['status'] == 'ok':
            reference = item['extracted_value']
        elif effective['status'] == 'wrong':
            reference = effective.get('correct_value')
    elif consensus:
        reference = item['extracted_value']
    old = item['extracted_value']
    usable = isinstance(reference, dict) and all(number(reference.get(k)) is not None for k in ('latitude','longitude'))
    deltas = [abs(number(old[k])-number(reference[k])) for k in ('latitude','longitude')
              if usable and number(old.get(k)) is not None]
    exact = tolerance = None
    if not old.get('printed_string'):
        state = 'not_applicable_no_printed_point'
    elif usable and reference.get('coordinate_precision') != 'exact':
        state = 'not_applicable_reference_requires_geocoding'
    elif usable:
        state = 'assessed'
        same_precision = old.get('coordinate_precision') == reference.get('coordinate_precision')
        exact = len(deltas) == 2 and same_precision and all(d <= 1e-12 for d in deltas)
        tolerance = len(deltas) == 2 and same_precision and all(d <= .001 + 1e-12 for d in deltas)
    else:
        state = 'not_assessed'
    return dict(item_id=item['item_id'], entity_id=entity_id, status=state, exact=exact,
                agreement_within_0_001_degrees=tolerance,
                error_km=distance_km(old,reference) if usable else None)


def bd_presence_result(item, answer, items):
    """Presence asks whether this source table has additional unextracted BD."""
    by_id = {i['item_id']:i for i in items}
    source, region = item['source_id'], item['table_region_id']
    extracted = any(i['category']=='bd_values' and i['paper_id']==item['paper_id']
                    and i.get('source_id')==source and i.get('bd_table')==source+'/'+region for i in items)
    for row in item.get('extracted_bd_rows', []):
        if not isinstance(row, dict):
            continue
        linked = by_id.get(row.get('item_id'), {})
        row_source = row.get('source_id', linked.get('source_id', source))
        extracted = extracted or (row_source==source and row.get('source_region_id')==region)
    effective = [item_result(answer,item,m['entity_id'])[1] for m in item['members']]
    statuses = {a.get('status') for a in effective if a}
    assessed = bool(effective) and all(a and (a.get('status') in ('ok','not_in_paper') or
                    a.get('status')=='wrong' and a.get('correct_value') in ('yes','no')) for a in effective)
    positive = assessed and ('ok' in statuses and extracted or
                any(a.get('status')=='wrong' and (a.get('correct_value')=='yes' or extracted) for a in effective))
    return dict(item_id=item['item_id'], assessed=assessed, human_marked=assessed,
                positive=bool(positive), found=bool(positive and extracted))


def read_resolutions(path):
    if Path(path).suffix.lower() == '.csv':
        rows = read_csv(path)
        for row in rows:
            for key in ('final_value', 'member_overrides', 'physical_page'):
                if key in row:
                    row[key] = value_from_csv(row[key])
        return rows
    data = read_json(path)
    return data.get('resolutions', data.get('items')) if isinstance(data, dict) else data


def resolution_answers(resolutions, items, route):
    """Validate provenance independently of human workbook answers."""
    require(isinstance(resolutions, list), 'Resolutions must be a list')
    result = {}
    for row in resolutions:
        require(isinstance(row, dict), 'Resolution must be an object')
        iid = row.get('item_id')
        require(iid in items and iid not in result, 'Unknown or duplicate resolution item')
        require(route[iid]['label']=='to_user', 'Resolution must concern a routed item')
        provenance = row.get('provenance')
        require(provenance in RESOLUTION_PROVENANCE, 'Invalid resolution provenance')
        decision = row.get('user_decision') or ''
        require(decision in ('', 'accept', 'reject'), 'Invalid hard-case user decision')
        require(provenance=='model_adjudicated' or not decision, 'User decision is only for hard cases')
        label = provenance
        if provenance=='model_adjudicated':
            label = {'':'model_adjudicated_pending_user', 'accept':provenance, 'reject':'not_assessed'}[decision]
        def convert(part):
            status = part.get('final_status')
            require(status in ('ok', 'wrong', 'unresolved'), 'Invalid resolution final status')
            require('final_value' in part, 'Resolution lacks final value')
            answer = dict(status='cannot_tell' if status=='unresolved' else status,
                physical_page=part.get('physical_page'), location=part.get('location'), quote=part.get('quote'),
                missing_reason=part.get('missing_reason', ''), rationale=part.get('rationale', ''))
            if status=='wrong':
                answer['correct_value'] = part['final_value']
            validate_human(answer, items[iid])  # Shared shape checks do not confer human provenance.
            return answer
        answer = dict(convert(row), item_id=iid, member_overrides=[])
        known = {m['entity_id'] for m in items[iid]['members']}
        seen = set()
        require(isinstance(row.get('member_overrides', []), list), 'Invalid resolution overrides')
        for part in row.get('member_overrides', []):
            require(isinstance(part, dict), 'Resolution override must be an object')
            entity = part.get('entity_id')
            require(entity in known and entity not in seen, 'Unknown or duplicate resolution member')
            seen.add(entity)
            answer['member_overrides'].append(dict(convert(part), entity_id=entity))
        result[iid] = dict(answer=answer, label=label, provenance=provenance, user_decision=decision)
    return result


def score(crosswalk, items, routing, sample, human, minutes, originals, technical_evidence=None, resolutions=None):
    by_id = {i['item_id']: i for i in items}
    route = {r['item_id']:r for r in routing['items']}
    require(len(by_id)==len(items) and set(route)==set(by_id), 'Routing/item identity mismatch')
    require(set(human)<=set(by_id), 'Unknown human answer')
    resolved = resolution_answers(resolutions or [], by_id, route)
    for iid, answer in human.items():
        validate_human(answer, by_id[iid])
    blind = set(sample['item_ids'])
    require(len(blind)==len(sample['item_ids']) and blind<=set(by_id), 'Invalid spot-check IDs')
    require(all(route[i]['label'] in ACCEPTED_LABELS for i in blind), 'Spot-check must come from accepted items')
    def group_correct(iid):
        item = by_id[iid]
        results = [item_result(human.get(iid),item,m['entity_id'])[0] for m in item['members']]
        return all(results) if results and all(v is not None for v in results) else None
    wrong_blind = sorted(i for i in blind if any(
        item_result(human.get(i),by_id[i],m['entity_id'])[0] is False for m in by_id[i]['members']))
    escalated = set(escalated_items(items, routing, wrong_blind, sample))
    rows, corrections = [], []
    for cross in crosswalk:
        original = originals[cross['sheet']][int(cross['data_row'])-1]
        item = by_id.get(cross['item_id'])
        correct, answer = item_result(human.get(cross['item_id']),item,cross['entity_id']) if item else (None,None)
        human_answer = answer
        resolution = resolved.get(cross['item_id'])
        if cross['category']=='entity_missing':
            label = 'entity_missing'
            correct = None
        elif cross['category']=='not_applicable':
            label = 'not_applicable'
            correct = None
        elif correct is not None:
            label = 'human_adjudicated'
        elif cross['item_id'] in escalated or cross['item_id'] in blind or answer and answer.get('status')=='cannot_tell':
            label = 'not_assessed'
        elif resolution:
            label = resolution['label']
            correct, answer = item_result(resolution['answer'], item, cross['entity_id'])
            if label=='not_assessed':
                correct = None
        elif cross['item_id'] in human:
            label = 'not_assessed'
        elif item and route[item['item_id']]['label'] in ACCEPTED_LABELS:
            label = route[item['item_id']]['label']
            correct = True
        else:
            label = 'not_assessed'
        row = dict(cross, label=label, correct=correct,
                   human_status=human_answer.get('status','') if human_answer else '',
                   human_page=human_answer.get('physical_page') if human_answer else None,
                   human_location=human_answer.get('location') if human_answer else None,
                   human_quote=human_answer.get('quote') if human_answer else None,
                   human_correct_value=human_answer.get('correct_value') if human_answer else None,
                   resolution_provenance=resolution['provenance'] if resolution else '',
                   user_decision=resolution['user_decision'] if resolution else '',
                   effective_answer=answer if label=='human_adjudicated' or label in RESOLUTION_LABELS else None)
        rows.append(row)
        if (label=='human_adjudicated' or label in RESOLUTION_LABELS) and answer['status']=='wrong':
            value = answer['correct_value']
            changes = value if isinstance(value,dict) and cross['category'] in ('coordinates','bd_values') else {
                cross['field'] or ('mean_value' if cross['category']=='bd_values' else item['field']):value}
            for field,new in changes.items():
                old = original.get('value') if cross['field']==field else original.get(field)
                # Composite coordinate answers include unchanged fields too.
                if label in RESOLUTION_LABELS and equivalent(value_from_csv(old) if isinstance(old,str) else old,new):
                    continue
                corrections.append(dict(source_version=cross['sheet'], record_id=cross['entity_id'], field=field,
                    old_value=value_from_csv(old) if isinstance(old,str) else old, new_value=new,
                    page=answer['physical_page'], table_or_figure=answer['location'],
                    reason=answer.get('rationale') or answer['quote'], review_status='human_confirmed' if label=='human_adjudicated' else label,
                    quote=answer['quote'], missing_reason=answer.get('missing_reason',''),
                    resolution_provenance=resolution['provenance'] if resolution and label!='human_adjudicated' else '',
                    user_decision=resolution['user_decision'] if resolution and label!='human_adjudicated' else '',
                    row_id=cross['row_id'], paper_id=cross['paper_id']))
    def table(subset, human_only):
        def chosen(r):
            return r['correct'] if r['label']=='human_adjudicated' or not human_only and r['label'] in COMPOSITE_LABELS else None
        roster = defaultdict(list)
        for r in subset:
            if r['item_id']:
                roster[r['item_id']].append(chosen(r))
        def summarize(group_rows):
            # A provenance filter selects groups, never removes their unknown members.
            groups = {r['item_id']:roster[r['item_id']] for r in group_rows if r['item_id']}
            return dict(row_weighted=metric([chosen(r) for r in group_rows]),
                        group_weighted=metric([all(g) if all(v is not None for v in g) else None for g in groups.values()]))
        result = summarize(subset)
        if not human_only:
            result['by_label'] = {label:summarize([r for r in subset if r['label']==label])
                                  for label in ('human_adjudicated',) + COMPOSITE_LABELS}
        return result
    tier1 = [r for r in rows if r['category']=='tier1']
    missing_tier1 = [r for r in rows if r['category']=='entity_missing' and r['field'] in TIER1_ARM]
    tables = {}
    for human_only,name in ((True,'human_verified'),(False,'composite')):
        result = dict(all=table(rows,human_only), tier1_conditional=table(tier1,human_only),
            tier1_by_field={k:table([r for r in tier1 if r['field']==k],human_only) for k in sorted({r['field'] for r in tier1})},
            tier1_by_paper={k:table([r for r in tier1 if r['paper_id']==k],human_only) for k in sorted({r['paper_id'] for r in tier1})},
            tier1_by_paper_and_field={p:{f:table([r for r in tier1 if r['paper_id']==p and r['field']==f],human_only)
                for f in sorted({r['field'] for r in tier1 if r['paper_id']==p})}
                for p in sorted({r['paper_id'] for r in tier1})})
        numerator = result['tier1_conditional']['row_weighted']['numerator']
        total = len(tier1)+len(missing_tier1)
        result['tier1_unconditional_confirmed_correct_share'] = dict(numerator=numerator, denominator=total,
            rate=numerator/total if total else None, missing_entity_rows=len(missing_tier1),
            interpretation='Confirmed-correct coverage, not accuracy among assessed rows')
        tables[name] = result
    # The same predeclared items are scored twice, without pooling provenance.
    by_item_rows = defaultdict(list)
    for row in rows:
        by_item_rows[row['item_id']].append(row)
    for name in ('human_verified','composite'):
        coordinate_values, coordinate_items, bd_values, marked_tables = [], [], [], []
        for item in items:
            iid = item['item_id']
            correct = group_correct(iid)
            answer = human.get(iid)
            if name=='composite' and iid in resolved:
                # Build the effective per-member answer, preserving human precedence,
                # rejection and escalation exactly as in the main row table.
                effective = {r['entity_id']:r['effective_answer'] for r in by_item_rows[iid]}
                answer = dict(status='pending', member_overrides=[dict(
                    effective.get(m['entity_id']) or {'status':'pending'}, entity_id=m['entity_id']) for m in item['members']])
                values = [item_result(answer,item,m['entity_id'])[0] for m in item['members']]
                correct = all(values) if values and all(v is not None for v in values) else None
            consensus = (name=='composite' and correct is None and bool(by_item_rows[iid])
                         and all(r['label'] in ACCEPTED_LABELS for r in by_item_rows[iid]))
            if item['category']=='coordinates':
                for member in item['members']:
                    point = coordinate_result(item,answer,member['entity_id'],consensus)
                    coordinate_items.append(point)
                    if not point['status'].startswith('not_applicable'):
                        coordinate_values.append(point['exact'])
            elif item['category']=='bd_values':
                bd_values.append(correct if correct is not None else True if consensus else None)
            elif item['category']=='soc_presence':
                # As for consensus labels, model-only presence cannot establish
                # the human-marked BD recall denominator.
                marked_tables.append(bd_presence_result(item,human.get(iid),items))
        coordinate_metric = dict(metric(coordinate_values),items=coordinate_items,
            not_applicable=sum(r['status'].startswith('not_applicable') for r in coordinate_items),
            definition='Valid printed points: decimal-degree equality within 1e-12 numerical roundoff, exact precision class; no 0.001-degree routing tolerance')
        recall = dict(metric([t['found'] for t in marked_tables if t['positive']]),
            scope='BD-positive tables explicitly marked by the human; model-only presence excluded',
            presence_checks=len(marked_tables),not_assessed_tables=sum(not t['human_marked'] for t in marked_tables),
            human_marked_tables=sum(t['human_marked'] for t in marked_tables),tables=marked_tables)
        tables[name]['coordinates'] = dict(exact_conversion=coordinate_metric)
        tables[name]['bd'] = dict(agreement=metric(bd_values),table_recall=recall)
        tables[name]['directive_task9'] = dict(table_label=name,
            **task9_diagnostics(tables[name],coordinate_metric,recall,
                               PART_B_TECHNICAL_EVIDENCE if technical_evidence is None else technical_evidence))
    disagreements = {}
    for checker in CHECKERS:
        values = []
        for item in items:
            iid = item['item_id']
            current = route[iid]['answers'][checker]
            if group_correct(iid) is None or not current['valid'] or current['answer'].get('status')=='cannot_tell':
                values.append(None)
            else:
                values.append(not answer_agrees(current['answer'],human[iid],item))
        disagreements[checker] = metric(values)
    coordinates, bd, presence = [], [], []
    for item in items:
        iid = item['item_id']
        answer = human.get(iid)
        correctness = group_correct(iid)
        if item['category']=='coordinates':
            coordinates.extend(coordinate_result(item,answer,m['entity_id']) for m in item['members'])
        elif item['category']=='bd_values':
            bd.append(correctness)
        elif item['category']=='soc_presence':
            presence.append(bd_presence_result(item,answer,items))
    arm_counts = defaultdict(set)
    returned_arms = defaultdict(set)
    for r in rows:
        if r['entity']=='arms':
            arm_counts[r['paper_id']].add(r['entity_id'])
            if r['category']!='entity_missing':
                returned_arms[r['paper_id']].add(r['entity_id'])
    weighted = {'numerator':0.,'denominator':0.,'scope_weight':0.}
    for r in rows:
        if r['category']=='tier2_sample':
            weight = len(returned_arms[r['paper_id']])
            weighted['scope_weight'] += weight
            if r['label']=='human_adjudicated':
                weighted['denominator'] += weight
                weighted['numerator'] += weight*bool(r['correct'])
    weighted.update(rate=weighted['numerator']/weighted['denominator'] if weighted['denominator'] else None,
                    weighting='returned arms per paper; descriptive only; one sampled arm and SOC metric',
                    not_assessed_weight=weighted['scope_weight']-weighted['denominator'])
    weighted['not_assessed_share'] = weighted['not_assessed_weight']/weighted['scope_weight'] if weighted['scope_weight'] else None
    soc = {i['paper_id'] for i in items if i['category'] in ('soc_presence','bd_values') or i['entity']=='soc_metrics'}
    time_summary = {}
    for name,pids in (('all',set(minutes)),('soc',set(minutes)&soc),('non_soc',set(minutes)-soc)):
        time_summary[name] = dict(distribution([minutes[p] for p in pids]), papers=len(pids),
                                  not_assessed=sum(minutes[p] is None for p in pids))
    spot_values = [group_correct(i) for i in sorted(blind)]
    spot = metric([None if v is None else not v for v in spot_values])
    spot.update(error_rate_upper_95=error_bound(spot['numerator'],spot['denominator']),
                shared_error_rate='not_assessed' if not spot['denominator'] else spot['rate'],
                bound_assumption='Binomial independent common-error model; stratified spread design is not a simple random sample',
                waived=bool(sample.get('waived',False)),
                wrong_item_ids=wrong_blind, escalated_item_ids=sorted(escalated),
                escalation_pending=sorted(i for i in escalated if group_correct(i) is None))
    positive = [p['found'] for p in presence if p['positive']]
    labels = Counter(r['label'] for r in rows)
    summary = dict(**tables, row_labels=dict(labels), rows=len(rows),
        label_shares={k:labels[k]/len(rows) if rows else None for k in ('human_adjudicated',)+COMPOSITE_LABELS+('not_assessed','entity_missing','not_applicable')},
        entity_completeness=dict(numerator=sum(map(len,returned_arms.values())),denominator=sum(map(len,arm_counts.values()))),
        spot_check=spot, checker_disagreement_against_human=disagreements, minutes_per_paper=time_summary,
        coordinates=dict(exact_conversion=tables['human_verified']['coordinates']['exact_conversion'],
                         error_km=distribution([c['error_km'] for c in coordinates]), items=coordinates),
        bd=dict(agreement=metric(bd), table_recall=metric(positive),
                presence_checks=len(presence), not_assessed_tables=sum(not p['assessed'] for p in presence), tables=presence),
        tier2_arm_weighted_descriptive=weighted, source_accuracy_verified=False, analysis_ready=False)
    return rows, corrections, summary


def export(workbook, packet, routing_path, spot_path, sheets, output, expected_scope=(1986,30), resolutions_path=None):
    packet, sheets, output = Path(packet), Path(sheets), Path(output).resolve()
    require(not output.exists(), 'Export output must be a new directory')
    # A new direct child may hold reports beside the packet; existing input trees
    # and any descendants remain protected by the new-directory requirement.
    protected = (sheets.resolve(),Path(__file__).resolve().parent/'decisions')
    require(not any(output==p or output.is_relative_to(p) for p in protected), 'Output overlaps protected inputs')
    require(not output.is_relative_to(packet.resolve()) or output.parent==packet.resolve(), 'Output overlaps protected packet tree')
    packets, items = load_packets(packet)
    crosswalk = read_csv(packet/'CROSSWALK.csv')
    routing, sample = read_json(routing_path), read_json(spot_path)
    require(routing['packet_manifest_sha256']==sha256(packet/'PACKET_MANIFEST.json'), 'Routing packet hash mismatch')
    filenames = sorted({r['sheet'] for r in crosswalk})
    require((len(crosswalk),len(filenames))==expected_scope, 'Frozen row / sheet scope mismatch')
    require(all(Path(n).name==n for n in filenames), 'Unsafe original sheet path')
    originals = {name:read_csv(sheets/name) for name in filenames}
    expected_hashes = read_json(packet/'PACKET_INPUTS.json')['hashes']
    for name in filenames:
        recorded = [h for p,h in expected_hashes.items() if Path(p).name==name]
        require(len(recorded)==1 and sha256(sheets/name)==recorded[0], 'Original sheet differs from frozen packet: '+name)
    require(sum(map(len,originals.values()))==len(crosswalk), 'Original row count mismatch')
    require(len({(r['sheet'],int(r['data_row'])) for r in crosswalk})==len(crosswalk), 'Repeated crosswalk row')
    for r in crosswalk:
        require(1<=int(r['data_row'])<=len(originals[r['sheet']]), 'Crosswalk outside original rows')
    human, minutes, decisions = workbook_answers(workbook,items)
    resolutions = read_resolutions(resolutions_path) if resolutions_path else []
    rows, corrections, summary = score(crosswalk,items,routing,sample,human,minutes,originals,resolutions=resolutions)
    hashes = {str(p):sha256(p) for p in [Path(workbook),Path(routing_path),Path(spot_path),packet/'CROSSWALK.csv']+[sheets/n for n in filenames]}
    if resolutions_path:
        hashes[str(Path(resolutions_path))] = sha256(resolutions_path)
    additions = ('evaluation_label','status','correct_value','note','human_page','human_location','human_quote',
                 'resolution_provenance','user_decision','resolution_status','resolution_value','resolution_page',
                 'resolution_location','resolution_quote','missing_reason')
    for name, source_rows in originals.items():
        filled = [dict(r) for r in source_rows]
        for row in (r for r in rows if r['sheet']==name):
            target = filled[int(row['data_row'])-1]
            target.update(evaluation_label=row['label'],status=row['human_status'],
                correct_value=json.dumps(row['human_correct_value'],ensure_ascii=False) if row['human_status']=='wrong' else '',
                note='Human judgment' if row['label']=='human_adjudicated' else row['label'],
                human_page=row['human_page'],human_location=row['human_location'],human_quote=row['human_quote'])
            answer = row['effective_answer'] if row['label'] in RESOLUTION_LABELS else None
            target.update(resolution_provenance=row['resolution_provenance'],user_decision=row['user_decision'],
                resolution_status=answer['status'] if answer else '',
                resolution_value=json.dumps(answer.get('correct_value'),ensure_ascii=False) if answer and answer['status']=='wrong' else '',
                resolution_page=answer.get('physical_page') if answer else '',
                resolution_location=answer.get('location') if answer else '',
                resolution_quote=answer.get('quote') if answer else '',missing_reason=answer.get('missing_reason','') if answer else '')
        with (sheets/name).open(encoding='utf-8-sig',newline='') as stream:
            fields = next(csv.reader(stream))
        write_csv(output/'filled_csv'/name,filled,list(dict.fromkeys(fields+list(additions))))
    for correction in corrections:
        correction['source_version'] += '@sha256:'+hashes[str(sheets/correction['source_version'])]
    write_csv(output/'corrections.csv',[{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(dict,list)) else v for k,v in r.items()} for r in corrections],
        ['source_version','record_id','field','old_value','new_value','page','table_or_figure','reason','review_status','row_id','paper_id',
         'quote','missing_reason','resolution_provenance','user_decision'])
    write_json(output/'decision_rows_staging.json', decisions)
    write_json(output/'row_labels.json',rows)
    write_json(output/'scores.json',summary)
    require(all(sha256(p)==h for p,h in hashes.items()), 'Input changed during export')
    write_json(output/'export_manifest.json',dict(inputs=hashes,source_accuracy_verified=False,analysis_ready=False,
        outputs={str(p.relative_to(output)):sha256(p) for p in output.rglob('*') if p.is_file()}))
    return summary


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('workbook','packet','routing','spot-check','sheets','output'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--resolutions',type=Path)
    args = parser.parse_args()
    export(args.workbook,args.packet,args.routing,args.spot_check,args.sheets,args.output,resolutions_path=args.resolutions)
