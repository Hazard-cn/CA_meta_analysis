"""Bind reviewed source facts to the frozen v3.1 contracts without changing core IDs."""
import csv
import json
import os
import re
import sys
import tempfile
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / 'reports/cc_v31_repair_20261117/package'
sys.path.insert(0, str(PACKAGE / 'scripts'))
import management_contract as management
import source_context_contract as context
from prepare_pdf import prepare_pdf, sha256
from shared_materialize import check_source_evidence, expand_management
from shared_evidence import read_csv
from validate_extraction import validate_paper

COUNT = r'(?:\d+|two|three|four|five|six|seven|eight)'
WORDS = dict(zip('two three four five six seven eight'.split(), range(2, 9)))
PER_TREATMENT = (
    rf'\b({COUNT})\s+(?:independent\s+)?(?:field\s+)?(?:replicates?|replications?|plots?|blocks?)\s+(?:per|for each|of (?:the )?{COUNT})\s+(?:treatments?|tillage)\b',
    rf'\b(?:n\s*=\s*)?({COUNT})\s+per\s+(?:treatment|tillage)\b',
)


def replication_count(value):
    if re.fullmatch(r'\d+(?:\.0+)?', value.strip()):
        return str(int(float(value)))
    matches = {m.group(1).lower() for pattern in PER_TREATMENT for m in re.finditer(pattern, value, re.I)}
    numbers = {str(WORDS.get(s, s)) for s in matches}
    if not numbers:
        m=re.match(rf'^\s*({COUNT})\s+(?:independent\s+)?(?:replications?|replicates|replicate blocks)\b',value,re.I)
        if m:return str(WORDS.get(m[1].lower(),m[1]))
    return numbers.pop() if len(numbers) == 1 else None


def read(path):
    return json.loads(Path(path).read_bytes())


def write(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf8') as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
    os.replace(f.name, path)


def save_csv(path, columns, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def retained_details(work, dest):
    """Keep source wording and ranges addressable even when a v1.7 cell is categorical/scalar."""
    rows=[]
    for name, pk, fields in [('experiments','experiment_id',('design_type','irrigation_regime','replicate_units')),
                             ('treatment_arms','arm_id',('tillage_depth_cm','irrigation_reported','p_basis','k_basis'))]:
        raw=work/'five_tables'/(name+'.csv')
        if not raw.is_file():continue
        final={r[pk]:r for r in read_csv(dest/(name+'.csv'))[1]}
        for row in read_csv(raw)[1]:
            for field in fields:
                value=row.get(field,'')
                if not value or value==final[row[pk]][field]:continue
                entry=dict(table=name,record=row[pk],field=field,first_extraction=value,delivery_value=final[row[pk]][field])
                if field=='tillage_depth_cm':
                    limits=re.fullmatch(r'\s*(\d+(?:\.\d+)?)\s*[-–−]\s*(\d+(?:\.\d+)?)(?:\s*cm)?\s*',value)
                    if limits:entry.update(lower=limits[1],upper=limits[2],unit='cm')
                rows.append(entry)
    if rows:write(dest/'retained_field_details.json',rows)


def prepare_sources(dest, paper):
    manifest_path = dest / 'source/render_manifest.json'
    if not manifest_path.exists():
        manifest=prepare_pdf(paper['source_pdf'], dest / 'source')
        # Sideways tables can interrupt sorted paragraphs mid-word. Retain a second
        # native reading order from the same signed PDF, before the v3.1 quote check.
        import fitz
        from page_quote import normalized
        with fitz.open(paper['source_pdf']) as doc:
            for entry,page in zip(manifest['pages'],doc,strict=True):
                path=dest/'source'/entry['text']
                text=path.read_text(encoding='utf8')+'\n\n'+'\n'.join(normalized(b[4]) for b in page.get_text('blocks'))
                path.write_text(text,encoding='utf8')
                entry.update(text_sha256=sha256(path),text_characters=len(text))
        manifest['text_reading_orders']=['sorted page','native PDF blocks']
        write(manifest_path,manifest)
    manifest = read(manifest_path)
    if manifest['pdf_sha256'] != paper['pdf_sha256'] or sha256(paper['source_pdf']) != paper['pdf_sha256']:
        raise ValueError('Paper and rendered source differ')
    packet = dest / 'semantic_input/source_lines.json'
    if not packet.exists():
        packet.parent.mkdir(exist_ok=True)
        write(packet, dict(pdf=str(Path(paper['source_pdf']).resolve()), pdf_sha256=manifest['pdf_sha256']))
    return manifest


def source_link(dest, manifest, evidence):
    page = check_source_evidence(dest, dict(evidence, exact_quote=True))
    image = 'source/pages/page_%04d.png' % page
    return dict(physical_page=page, source_quote=evidence['quote'], locator=evidence['locator'],
                source_pdf_sha256=manifest['pdf_sha256'], page_image=image, page_image_sha256=sha256(dest / image))


def expand_for_native_ids(dest, pid, rules):
    """Map legacy IDs on an isolated compilation view; restore the original identities on export."""
    from shutil import copyfile
    exp = {}
    arms = read_csv(dest / 'treatment_arms.csv')[1]
    for arm in arms:
        exp.setdefault(arm['experiment_id'], []).append(arm['arm_id'])
    aliases = {}
    experiments = []
    for ei, (eid, ids) in enumerate(exp.items(), 1):
        experiments.append(dict(key=eid, factors=[dict(name='source_arm', levels=[dict(code=k) for k in ids])]))
        aliases.update({k: f'{pid}_E{ei:02d}_A{i:02d}' for i, k in enumerate(ids, 1)})
    original = {v: k for k, v in aliases.items()}
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        view = Path(tmp)
        copyfile(dest / 'papers.csv', view / 'papers.csv')
        for table in ('treatment_arms', 'arm_observations', 'arm_scopes'):
            path = dest / (table + '.csv')
            columns, rows = read_csv(path) if path.exists() else (['scope_id', 'member_arm_ids'], [])
            for r in rows:
                if 'arm_id' in r:
                    r['arm_id'] = aliases.get(r['arm_id'], r['arm_id'])
                if table == 'arm_scopes':
                    key = 'member_arm_ids' if 'member_arm_ids' in r else 'arm_ids'
                    if r.get(key):
                        raw = r[key].strip()
                        ids = json.loads(raw) if raw.startswith('[') else re.split(r'[;|]', raw)
                        r[key] = json.dumps([aliases.get(x.strip(), x.strip()) for x in ids])
            save_csv(view / path.name, columns, rows)
        plan = dict(paper_id=pid, experiments=experiments, management_rules=rules)
        coverage = expand_management(dest, plan, view)
        result = read(view / management.FILE_NAME)
    for record in result['records'] + coverage['missing_rule_slots']:
        record['arm_id'] = original[record['arm_id']]
    return result, coverage


def attach(dest, paper, plan):
    """The input is a PDF-bound review result. Missing judgments remain pending."""
    pid = paper['paper_id']
    if plan and (plan.get('paper_id'), plan.get('pdf_sha256')) != (pid, paper['pdf_sha256']):
        raise ValueError('Field review belongs to another source')
    manifest = prepare_sources(dest, paper)
    reviews = plan.get('sources', {})
    links = {key: source_link(dest, manifest, ev) for key, ev in reviews.items()}
    arm_path = dest / context.FILE_NAME
    content = read(arm_path) if arm_path.exists() else dict(format=context.FORMAT, paper_id=pid)
    for group, table, pk in [('arm_names', 'treatment_arms', 'arm_id'), ('study_designs', 'experiments', 'experiment_id')]:
        records = {r[pk]: r for r in content.get(group, [])}
        core = {r[pk]: r for r in read_csv(dest / (table + '.csv'))[1]}
        for binding in plan.get(group, []):
            row = dict(binding)
            key = row[pk]
            if key not in core:raise ValueError('Unknown reviewed record '+key)
            row['evidence'] = [links[k] for k in row['evidence']]
            if group == 'arm_names':row['label_value'] = core[key]['arm_label_reported']
            if key in records and records[key].get('status')!='source_pending' and records[key]!=row:
                raise ValueError('Previously verified context is locked: '+key)
            records[key] = row
        for key, core_row in core.items():
            pending = dict(status='source_pending', reason='No source binding reviewed for this record', **{pk:key})
            if group=='arm_names':pending['label_value']=core_row['arm_label_reported']
            records.setdefault(key, pending)
        content[group] = list(records.values())
    if not arm_path.exists() or read(arm_path)!=content:write(arm_path, content)

    rules=[]
    for rule in plan.get('management_rules', []):
        rules.append(dict(rule, evidence=dict(reviews[rule['evidence']], exact_quote=True)))
    path = dest / management.FILE_NAME
    existing_coverage=dest/'management_expansion_coverage.json'
    if path.is_file() and existing_coverage.is_file() and not rules:
        return links,read(existing_coverage)
    result, coverage = expand_for_native_ids(dest, pid, rules)
    def slot(row):return (row['arm_id'],tuple(row.get(k,'') for k in management.PERIOD),row['dimension'])
    existing = {slot(r):r for r in read(path)['records']} if path.exists() else {}
    for r in result['records']:
        old=existing.get(slot(r))
        if old and old.get('status')!='source_pending' and old!=r:raise ValueError('Previously reviewed management slot is locked')
        existing[slot(r)]=r
    result['records']=list(existing.values())
    coverage['missing_rule_slots']=[r for r in coverage['missing_rule_slots'] if (r['arm_id'],tuple(r['period']),r['dimension']) not in existing]
    coverage['generated_slots']=len(existing)
    coverage['all_slots_source_disposed']=not (coverage['missing_rule_slots'] or coverage['unresolved_scope_observations'] or any(r['status']=='source_pending' for r in existing.values()))
    result['coverage_status']='complete' if coverage['all_slots_source_disposed'] else 'source_pending'
    write(path,result)
    write(dest / 'management_expansion_coverage.json',coverage)
    return links, coverage


def apply_fields(dest, plan, links):
    """A patch can alter only explicitly named cells with an old value and a reviewed source."""
    allowed={'experiments':('experiment_id',{'design_type','irrigation_regime','replicate_units'}),
             'treatment_arms':('arm_id',set().union(*management.CORE_FIELDS.values()))}
    changes=[]
    prior_edits=dest/'reviewed_field_edits.json'
    locked={(r['table'],r['id'],r['field']):r['new'] for r in read(prior_edits)} if prior_edits.exists() else {}
    seen=set()
    for table,(pk,fields) in allowed.items():
        path=dest/(table+'.csv')
        columns,rows=read_csv(path)
        idx={r[pk]:r for r in rows}
        dirty=False
        for edit in plan.get('field_edits',[]):
            if edit['table']!=table:continue
            key,field=edit['id'],edit['field']
            identity=(table,key,field)
            if identity in seen or (identity in locked and locked[identity]!=edit['new']):
                raise ValueError('Duplicate or previously locked field: '+str(identity))
            seen.add(identity)
            if field not in fields or not edit.get('source') in links:raise ValueError('Unauthorized or unbound field edit')
            old=idx[key][field]
            if old not in (edit['old'],edit['new']):raise ValueError('Field changed after the review: '+key+'/'+field)
            if old!=edit['new']:
                idx[key][field]=edit['new']
                dirty=True
            changes.append(dict(edit,source=links[edit['source']]))
        if dirty:save_csv(path,columns,rows)
    if len(changes)!=len(plan.get('field_edits',[])):raise ValueError('Unknown edit table')
    return changes


def write_state(work, report, tasks):
    conflicts=work/'segment_conflicts.json'
    if conflicts.exists():
        for issue in read(conflicts)['fields']:
            tasks.append(dict(kind='reply_conflict',id=issue['record'],field=issue['field']))
    accepted=report.get('extraction_complete') is True and not tasks
    state='accepted' if accepted else 'fields_pending'
    source=work/'receipts/fulltext.json'
    rec=read(source) if source.exists() else {}
    write(work/'field_retry_targets.json', dict(paper=report['paper_id'],session_id=rec.get('session_id'),
          source_pdf_sha256=rec.get('source_pdf_sha256'),items=tasks))
    write(work/'review_state.json', dict(paper=report['paper_id'],extraction='complete',review=state,
          accepted=accepted,formal_extraction_complete=report.get('extraction_complete'),target_count=len(tasks)))
    return state


def finalize(work, dest, paper, plan):
    old_management=dest/management.FILE_NAME
    def resolved(rows):
        return {(r['arm_id'],tuple(r.get(k,'') for k in management.PERIOD),r['dimension'])
                for r in rows if r['status']!='source_pending'}
    old_slots=resolved(read(old_management)['records']) if old_management.exists() else set()
    links,coverage=attach(dest,paper,plan)
    target_file=work/'field_retry_targets.json'
    if target_file.exists():
        previous=read(target_file)
        if previous['paper']!=paper['paper_id'] or previous.get('source_pdf_sha256') not in (None,paper['pdf_sha256']):
            raise ValueError('Retry targets belong to another paper')
        pending={(r.get('id'),r.get('field')) for r in previous['items']}
        allowed_slots={(r['arm_id'],tuple(r['period']),r['dimension']) for r in previous['items'] if r['kind']=='management'}
        new_slots=resolved(read(old_management)['records'])-old_slots
        if new_slots-allowed_slots:raise ValueError('Management field is outside retained retry targets')
        for edit in plan.get('field_edits',[]):
            if (edit['id'],edit['field']) not in pending:
                path=dest/(edit['table']+'.csv')
                pk={'experiments':'experiment_id','treatment_arms':'arm_id'}[edit['table']]
                if not any(row[pk]==edit['id'] and row.get(edit['field'])==edit['new'] for row in read_csv(path)[1]):
                    raise ValueError('Field is outside retained retry targets')
    changes=apply_fields(dest,plan,links)
    if changes:
        path=dest/'reviewed_field_edits.json'
        previous=read(path) if path.exists() else []
        by_id={(r['table'],r['id'],r['field']):r for r in previous}
        by_id.update({(r['table'],r['id'],r['field']):r for r in changes})
        write(path,list(by_id.values()))
    report=validate_paper(dest,PACKAGE/'codebook')
    for section in ('source_context_validation','management_validation'):
        if plan and report[section]['errors']:
            raise ValueError(section+' rejected the evidence: '+str(report[section]['errors'][:3]))
    write(work/'scientific_validation.json',report)
    context_doc=read(dest/context.FILE_NAME)
    tasks=[dict(kind='source_context',id=r[pk],field=field)
           for group,pk,field in [('arm_names','arm_id','arm_label_reported'),('study_designs','experiment_id','study_design_subtype')]
           for r in context_doc[group] if r['status']=='source_pending']
    tasks.extend(dict(kind='management',**r) for r in coverage['missing_rule_slots'])
    for row in read_csv(dest/'experiments.csv')[1]:
        for field in ('irrigation_regime','design_type','replicate_units'):
            if row.get(field,'') in ('','unknown','unclear'):
                tasks.append(dict(kind='core_field',id=row['experiment_id'],field=field))
    audit_file=work/'source_check.json'
    if audit_file.is_file():
        audit=read(audit_file)
        if audit.get('field')=='试验设计报告的独立重复数' and audit.get('assessed'):
            ids={ref[0]:ref[1] for ref in audit.get('reported',[])}
            for row in read_csv(dest/'experiments.csv')[1]:
                key=row['experiment_id']
                if audit.get('correct') and ids.get(key)==row['replicate_units']:continue
                if key in ids and replication_count(row['replicate_units'])!=str(audit['expected']):
                    tasks.append(dict(kind='replication_review',id=row['experiment_id'],field='replicate_units',
                                      expected=audit['expected'],reported=row['replicate_units'],page=audit['page']))
    for r in read(dest/management.FILE_NAME)['records']:
        if r['status']=='source_pending':
            tasks.append(dict(kind='management',arm_id=r['arm_id'],period=[r.get(k,'') for k in management.PERIOD],dimension=r['dimension']))
    for section in ('source_context_validation','management_validation'):
        # The package is the sole authority for validator errors and blockers.
        for msg in report[section]['errors']:
            tasks.append(dict(kind=section,reason=msg))
    write_state(work,report,tasks)
    return report
