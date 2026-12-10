"""Prepare the local five-table delivery, keeping receipts and unresolved source claims intact."""
from datetime import date
from pathlib import Path
import csv,json,re,sys,unicodedata
from collections import Counter

ROOT=Path(__file__).resolve().parents[2]
BOOK=ROOT/'reports/cc_v31_repair_20261117/package'
def load(p):return json.loads(p.read_text('utf-8-sig'))
def dump(p,v):p.write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
def csvrows(p):
    with p.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def save_csv(p,cols,rows):
    with p.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=cols,extrasaction='ignore');w.writeheader();w.writerows(rows)
def norm(x):return re.sub('[^a-z0-9]','',unicodedata.normalize('NFKC',str(x)).casefold())
CODE=csvrows(BOOK/'codebook/variable_codebook.csv')
ONTO={r['outcome_id']:r for r in csvrows(BOOK/'codebook/outcome_ontology.csv')}
SCHEMA=load(ROOT/'config/schema_v1_7.json')
ALIAS={'arm_role_default':{'treatment':'intervention','control':'comparator'},
 'tillage_category':{'notillage':'NT','notill':'NT','zerotillage':'NT','conventionaltillage':'CT','reducedtillage':'RT'},
 'tillage_name_standard':{'notillage':'no_till','conventionaltillage':'conventional_till','mouldboardploughing':'moldboard_plow'},
 'crop_diversity_category':{'monocropping':'monoculture','croprotation':'rotation'},
 'design_type':{'randomizedcompleteblockdesign':'RCBD','randomizedcompleteblock':'RCBD','splitplotdesign':'split_plot'},
 'data_location_type':{'graph':'figure','maintext':'text'},
 'human_verification_status':{'pending':'not_requested','notverified':'not_requested'},
 'uncertainty_type':{'standarderror':'SE','standarddeviation':'SD'}}
def enrich_observation(r,context):
    outcome=r.get('outcome_id','')
    if not outcome:
        text=r['outcome_name_reported']
        ids=set(re.findall(r'\b[A-Z]{2}\d{2}\b',text))
        if len(ids)==1:
            value=next(iter(ids))
            if value in ONTO:outcome=value
        elif re.search(r'\bgrain yield\b',text,re.I) and not re.search('equivalent|scaled|relative|ratio|difference|change',text,re.I):outcome='FP01'
    if outcome in ONTO:
        r['outcome_id']=outcome
        for col in ('outcome_domain','outcome_name_standard','outcome_metric','higher_is_beneficial'):
            if not r.get(col) or col in ('outcome_domain','outcome_name_standard'):r[col]=ONTO[outcome][col]
    if context:
        q,g=context;s=' '.join(str(q.get(n,'')) for n in ('panel','outcome','series','position'))
        r['source_pdf_page']=q['page'];r['data_location_type']='figure'
        r['extraction_method']='digitized_figure';r['extraction_source_format']='original_pdf'
        if g.get('mean_status')!='read' or g.get('mean_flag'):r['mean_value']=''
        if g.get('error_status')!='read' or g.get('error_flag') or (q['error'] in ('SD','SE') and q['error']!=g.get('error_type')):r['uncertainty_value']=''
        r['value_raw']=str(r.get('mean_value',''))
        r['parse_status']='parsed_with_warning'
        r['human_verification_status']='not_requested'
        r['data_quality_code']='Q4' if r.get('mean_value')!='' else ''
        dates=list(dict.fromkeys(re.findall(r'\b(?:19|20)\d{2}\b',q['position'])))
        if len(dates)==1:r['measurement_year']=dates[0]
        if dates:r['season_label']=q['position']
        crops=[c for c in ('maize','wheat','rice','sunflower','cotton','soybean','corn','barley') if re.search(r'\b'+c+r'\b',s,re.I)]
        if len(crops)==1:r['crop_name']=crops[0]
        depth=re.search(r'(?<!\d)(\d+(?:\.\d+)?)\s*[-–−]\s*(\d+(?:\.\d+)?)\s*cm\b',s,re.I)
        if depth:r['soil_depth_top_cm'],r['soil_depth_bottom_cm']=depth.groups()
        if r.get('arm_id') and r.get('experiment_id'):
            r['effect_cluster_id']=r['experiment_id']
            r['sampling_event_id']=r['experiment_id']+'|'+q['position']
        if not r['source_row_or_text']:r['source_row_or_text']=s
        if not r['mean_value']:r['missing_reason']='Original graph field unresolved; see paper-scoped receipts.'
    elif r.get('data_location_type') in ('table','text'):
        r['extraction_method']='direct_'+r['data_location_type']
        r['extraction_source_format']='original_pdf'
        if r.get('mean_value') and not r.get('data_quality_code'):
            r['data_quality_code']='Q1' if r['data_location_type']=='table' else 'Q3'
        if r.get('parse_status') not in ('parsed_ok','parsed_with_warning','parse_failed_needs_review'):
            r['parse_status']='parsed_with_warning'
    if r.get('mean_value') and not r.get('value_raw'):r['value_raw']=r['mean_value']

def normalize_review_fields(table,row):
    if table=='papers':
        if re.search('article',row['publication_type'],re.I):row['publication_type']='journal_article'
        if 'not suppl' in row['supplement_status'].lower() and re.search('online|supplementary data are',row['supplement_status'],re.I):
            row['supplement_status']='available_not_used'
    if table=='experiments':
        from delivery_evidence import replication_count
        count=replication_count(row.get('replicate_units',''))
        if count is not None:row['replicate_units']=count
        # Only classify an unambiguous leading design; retain the full text separately.
        design=row.get('design_type','').lower()
        for pattern,code in ((r'^randomi[sz]ed complete block\b','RCBD'),
                             (r'^completely randomi[sz]ed design\b','CRD'),
                             (r'^(?:blocked )?split[- ]plot\b','split_plot')):
            if re.match(pattern,design):
                row['design_type']=code
                break
        if row.get('climate_source') not in ('reported','externally_matched','calculated','unknown'):
            row['climate_source']='reported' if re.search('table|site description|reported (?:in|by)|article',row['climate_source'],re.I) else 'unknown'
        if row.get('coordinate_precision') not in ('exact','site_centroid','locality_centroid','geocoded','unknown'):
            row['coordinate_precision']='unknown'
        if 'field' in row.get('measurement_context','').lower() and 'lab' in row['measurement_context'].lower():
            row['measurement_context']='mixed'
    if table=='treatment_arms':
        if not row.get('classification_confidence') or row['classification_confidence'].lower() in ('medium','moderate'):
            row['classification_confidence']='provisional'
        if row['tillage_depth_cm'] and re.search(r'[–−]|\d-\d',row['tillage_depth_cm']):
            row['arm_notes']=(row['arm_notes']+'; reported tillage depth: '+row['tillage_depth_cm']).strip('; ')
            row['tillage_depth_cm']=''
    if table=='comparisons':
        if row.get('contrast_type') and row['contrast_type'] not in ('tillage_only','residue_only','diversity_only','multi_component','whole_system','reported_management_contrast'):
            row['comparison_notes']=(row['comparison_notes']+'; originally described contrast: '+row['contrast_type']).strip('; ')
            row['contrast_type']='reported_management_contrast'

def provenance(dest,work,allrows,p):
    inv=load(work/'frozen_inventory.json');qs=load(work/'frozen_fields.json');pid=p['paper_id']
    family_by_exp={r['experiment_id']:r['experiment_family_id'] for r in allrows['experiments'] if r['paper_id']==pid}
    source={a['key']:a for a in inv['assets']};srows=[];observations=allrows['arm_observations'];ev=[]
    figfield={q['id']:q for q in qs if q['kind']=='figure'}
    def template(name,rows):
        with (BOOK/'templates'/(name+'.csv')).open(encoding='utf-8-sig') as f:cols=next(csv.reader(f))
        save_csv(dest/(name+'.csv'),cols,rows)
    def identifiable(a,r):
        if str(a['page'])!=str(r['source_pdf_page']):return False
        fid=r['arm_observation_id'].removeprefix(pid+'_FIG_')
        if fid in figfield:return a['key']==figfield[fid]['asset']
        if a['kind']!='table' or r['data_location_type']!='table':return False
        nums=lambda s:re.search(r'\bTab(?:le)?\.?\s*(\d+)(?!\d)',s,re.I)
        left,right=nums(a['locator']),nums(r['table_figure_id'])
        return bool(left and right and left[1]==right[1])
    for key,a in source.items():
        linked=[r for r in observations if identifiable(a,r)]
        n=sum(q['asset']==key for q in qs)
        source_kind=a['kind']
        unresolved_scope=str(a.get('disposition','')).startswith('in_scope') and not n
        if source_kind=='figure':
            source_kind=('figure_digitized' if any(r.get('mean_value') for r in linked) else 'figure_pending') if n or unresolved_scope else 'figure_reference'
        srows.append(dict(source_id=key,paper_id=pid,source_pdf_page=a['page'],table_figure_id=a['locator'],
            source_kind=source_kind,
            outcome_family=' | '.join(str(g['outcome']) for g in a.get('groups',[])),in_scope='yes' if n or unresolved_scope else 'no' if 'out_of_scope' in a.get('disposition','') else 'unclear',
            expected_observation_count='' if unresolved_scope else n,arm_observation_ids=';'.join(r['arm_observation_id'] for r in linked),
            coverage_status='partial' if linked else 'unextracted' if n or unresolved_scope else 'out_of_scope' if 'out_of_scope' in a.get('disposition','') else 'qualitative_only',
            review_status='pending',notes=a.get('reason','')))
    for a in inv.get('unlocated_assets',[]):
        pending=str(a.get('disposition','')).startswith('in_scope')
        srows.append(dict(source_id=a['key'],paper_id=pid,source_pdf_page='',table_figure_id=a.get('locator',''),
            source_kind=a.get('kind','text'),in_scope='yes' if pending else 'unclear',expected_observation_count='',
            coverage_status='unextracted' if pending else 'qualitative_only',review_status='pending',
            notes='Physical source page unresolved. '+str(a.get('caption',''))+' '+str(a.get('reason',''))))
    for r in observations:
        k=r['data_location_type'];fig=k=='figure';fid=r['arm_observation_id'].removeprefix(pid+'_FIG_')
        ev.append(dict(arm_observation_id=r['arm_observation_id'],paper_id=pid,
            source_kind=('figure_digitized' if r.get('mean_value') else 'figure_pending') if fig else k,
            source_locator=' | '.join(str(x) for x in (r['source_pdf_page'],r['table_figure_id'],r['source_row_or_text'])),
            value_scale='reported',uncertainty_scale='reported' if r.get('uncertainty_value') else 'none',
            uncertainty_unit=r.get('unit_reported','') if r.get('uncertainty_value') else '',
            n_basis='unclear' if r.get('n') else 'not_reported',statistic_level='unclear',study_setting='unclear',
            study_family_id=family_by_exp.get(r.get('experiment_id',''),''),sampling_event_id=r.get('sampling_event_id',''),dependency_group_id=r.get('effect_cluster_id',''),
            review_status='pending',cross_source_checked='no',digitization_id=figfield[fid]['asset'] if fid in figfield else '',
            missing_reason_standard='figure_not_digitized' if fig and not r.get('mean_value') else ''))
    template('source_inventory',srows);template('observation_evidence',ev)
    dlogs=[]
    for key,a in source.items():
        if a['kind']!='figure' or not a.get('groups'):continue
        ids=[r['arm_observation_id'] for r in observations if identifiable(a,r)]
        dlogs.append(dict(digitization_id=key,paper_id=pid,arm_observation_ids=';'.join(ids),tool='OpenAI Responses image input',
            tool_version='gpt-6.1-terra medium',source_pdf_page=a['page'],table_figure_id=a['locator'],data_file=str(work/'final_figures.json'),
            error_bar_type='/'.join(dict.fromkeys(str(g['error']) for g in a['groups'])),error_bar_notes=a.get('caption',''),
            first_reader='gpt-6.1-terra medium',review_status='pending',independent_review_status='pending'))
    template('digitization_log',dlogs)
    paper_review=load(BOOK/'templates/paper_review.json')
    paper_review.update(paper_id=pid,pdf_page_count=p['pages'],review_status='pending',reviewed_pdf_pages=[
        i['page'] for i in inv.get('pages',[]) if isinstance(i,dict) and isinstance(i.get('page'),int)],
        pending_items=['Full source and design crosscheck remains open. See scientific_validation.json and the separate audited figure sample.'])
    dump(dest/'paper_review.json',paper_review)

def deliver(work,p):
    """Build once, then apply only explicit source-bound edits in a staged copy."""
    import shutil,tempfile
    from delivery_evidence import finalize,write
    from prepare_pdf import sha256
    if not (work/'done.json').exists():return
    dest=work/'delivery'/p['paper_id']
    plan_path=work/'phase_a_bindings.json'
    plan=load(plan_path) if plan_path.is_file() else {}
    reply=work/'field_patch_reply.json'
    patch_status=work/'field_patch_status.json'
    processed=load(patch_status) if patch_status.is_file() else {}
    state_path=work/'review_state.json'
    current_state=load(state_path) if state_path.is_file() else {}
    if reply.is_file():
        if plan:raise ValueError('Ambiguous local review and session patch')
        response=load(reply)
        if processed.get('reply_sha256')==sha256(reply) or current_state.get('committed_reply')==sha256(reply):
            return load(work/'scientific_validation.json')
        queue=work/'field_retry_targets.json'
        request=current_state.get('original_request') if current_state.get('publishing_reply')==sha256(reply) else None
        if request is None and (not queue.is_file() or response.get('target_sha256')!=sha256(queue)):
            raise ValueError('Stale or unknown field repair targets')
        if request is None:request=load(queue)
        if (not request.get('session_id') or response.get('session_id')!=request['session_id']
                or request.get('source_pdf_sha256')!=p['pdf_sha256'] or request.get('paper')!=p['paper_id']):
            raise ValueError('Wrong field repair session or source')
        plan=response['bindings']
    previous_report=work/'scientific_validation.json'
    if previous_report.is_file() and load(previous_report).get('extraction_complete') is True and not (work/'review_state.json').exists():
        if plan:raise ValueError('Archived accepted delivery is locked')
        report=load(previous_report)
        if report.get('paper_id')!=p['paper_id']:raise ValueError('Wrong acceptance receipt')
        write(work/'review_state.json',dict(paper=p['paper_id'],extraction='complete',review='accepted',accepted=True,target_count=0))
        return report
    if not (dest/'paper_review.json').exists():
        _initial_delivery(work,p)
    if state_path.exists() and load(state_path).get('accepted'):
        if plan.get('field_edits'):raise ValueError('Accepted paper is locked')
        return load(work/'scientific_validation.json')
    # Validation and source binding can fail. Publish only a fully built revision.
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage=Path(tmp)
        output=stage/'delivery'/p['paper_id']
        shutil.copytree(dest,output)
        if (work/'segment_conflicts.json').exists():shutil.copyfile(work/'segment_conflicts.json',stage/'segment_conflicts.json')
        if (work/'field_retry_targets.json').exists():shutil.copyfile(work/'field_retry_targets.json',stage/'field_retry_targets.json')
        for relative in ('receipts/fulltext.json','source_check.json'):
            if (work/relative).is_file():
                (stage/relative).parent.mkdir(exist_ok=True)
                shutil.copyfile(work/relative,stage/relative)
        report=finalize(stage,output,p,plan)
        report['input_dir']=str(dest.resolve())
        write(stage/'scientific_validation.json',report)
        from delivery_evidence import retained_details
        retained_details(work,output)
        publishing=dict(paper=p['paper_id'],extraction='complete',review='publishing',accepted=False)
        if reply.is_file():
            publishing.update(publishing_reply=sha256(reply),original_request=request)
            committed=load(stage/'review_state.json')
            committed['committed_reply']=sha256(reply)
            write(stage/'review_state.json',committed)
        write(state_path,publishing)
        # Files are replaced atomically; the final state is the commit marker.
        import os
        for path in sorted(output.rglob('*')):
            if path.is_file():
                target=dest/path.relative_to(output)
                target.parent.mkdir(parents=True,exist_ok=True)
                if not target.exists() or path.read_bytes()!=target.read_bytes():os.replace(path,target)
        for name in ('scientific_validation.json','field_retry_targets.json','review_state.json'):
            os.replace(stage/name,work/name)
        if reply.is_file():
            next_queue=load(work/'field_retry_targets.json')
            before={json.dumps(t,sort_keys=True) for t in request['items']}
            after={json.dumps(t,sort_keys=True) for t in next_queue['items']}
            write(patch_status,dict(reply_sha256=sha256(reply),target_sha256=response['target_sha256'],
                  session_id=request['session_id'],closed_items=len(before-after),
                  disposition='applied' if before-after else 'no_progress_hold'))
    return report

def _initial_delivery(work,p):
    if not (work/'done.json').exists():return
    pid=p['paper_id'];dest=work/'delivery'/pid;dest.mkdir(parents=True,exist_ok=True)
    fields={q['id']:q for q in load(work/'frozen_fields.json') if q['kind']=='figure'}
    figs=load(work/'final_figures.json')
    inventory=load(work/'frozen_inventory.json')['assets']
    def table_key(page,locator):
        n=re.match(r'^\s*Table\s+([A-Z]?\d+)\b',str(locator),re.I)
        return (str(page),n[1].upper()) if n else None
    table_sources=Counter(table_key(a['page'],a['locator']) for a in inventory if a['kind']=='table')
    full_receipt=load(work/'receipts/fulltext.json')
    extractor=full_receipt['model']+'-'+full_receipt['effort']
    changes=[];allrows={}
    for table,columns in SCHEMA.items():
        records=csvrows(work/'five_tables'/(table+'.csv'));allrows[table]=records
        rules=[rule for rule in CODE if rule['table']==table and '|' in rule['allowed_values_or_range'] and rule['data_type']=='categorical']
        for row in records:
            orig=dict(row)
            if table=='papers':
                row.update(data_source='article',source_pdf_sha256=p['pdf_sha256'],full_text_file=p['source_pdf'],extractor_id=extractor,
                           extraction_date=date.fromtimestamp(load(work/'start.json')['epoch']).isoformat(),extraction_completeness='incomplete',human_verification_status='not_requested')
                if str(row['authors']).startswith('['):
                    try:row['authors']='; '.join(json.loads(row['authors']))
                    except (ValueError,TypeError):pass
            if table=='arm_observations':
                fid=row['arm_observation_id'].removeprefix(pid+'_FIG_')
                identifier=table_key(row['source_pdf_page'],row['table_figure_id'])
                if not row['data_location_type'] and identifier and table_sources[identifier]==1:
                    row['data_location_type']='table'
                enrich_observation(row,(fields[fid],figs.get(fid,{})) if fid in fields else None)
            normalize_review_fields(table,row)
            for rule in rules:
                col=rule['variable'];raw=row.get(col,'');choices=rule['allowed_values_or_range'].split('|')
                if raw in choices:continue
                opts={norm(v):v for v in choices};v=norm(raw)
                mapped=opts.get(v) or ALIAS.get(col,{}).get(v)
                if mapped not in choices:mapped=None
                if not mapped and v in ('true','false'):
                    mapped=('yes' if v=='true' else 'no') if 'yes' in choices else ('1' if v=='true' else '0') if '1' in choices else None
                if not mapped and 'unclear' in choices and (raw or rule['required']=='yes'):mapped='unclear'
                if mapped:row[col]=mapped
            if any(str(row.get(k,''))!=str(v) for k,v in orig.items()):
                for k,v in orig.items():
                    if str(row.get(k,''))!=str(v):changes.append(dict(table=table,id=next(iter(orig.values())),field=k,old=v,new=row.get(k,'')))
        save_csv(dest/(table+'.csv'),columns,records)
    provenance(dest,work,allrows,p)
    from contract_alignment import align
    align(dest,work/'five_tables')
    dump(work/'format_changes.json',changes)
