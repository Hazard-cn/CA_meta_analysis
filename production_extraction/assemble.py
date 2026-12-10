"""Offline five-table assembly, reproducible accounting and portable reviews."""
import copy,csv,collections,statistics,html,base64,random,math,re
from common import *
from gate import deduplicate,build_pairs,unit_info,compute_tiers
from flag_rules import emit,unmapped_notes
from review_decisions import apply_decisions,review_queue,grouped_review_queue,expand_queue_decisions,default_filter,QUEUE_COLUMNS,RECORD_QUEUE_COLUMNS
from run_failures import collect_run_failures,failure_status,COLUMNS as FAILURE_COLUMNS
from semantics import normalize_row,normalize_unit,validate_locations
from provenance import bind_provenance
from evidence_rules import completeness_warnings,error_definitions,planning_identity_warnings
from inventory_policy import safe_normalize,attach_warnings
from metadata_bd import integrate_metadata,annotate_soc,core_entity

DEST=OUT/'delivery'
def csv_write(path,rows,fields=None):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);fields=fields or list(dict.fromkeys(k for r in rows for k in r))
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    with temporary.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for r in rows:w.writerow({k:packed(v) if isinstance(v,(dict,list)) else v for k,v in r.items()})
    os.replace(temporary,path)

def figure_rows(pid,inv,b):
    folder=OUT/'papers'/pid; frozen=read(folder/'frozen_figure_slots.json') if (folder/'frozen_figure_slots.json').exists() else []
    results=read(folder/'reading_results.json') if (folder/'reading_results.json').exists() else []
    values={(r['job_id'],x['item_id']):(x,r) for r in results if r['status']=='complete' and r['paper_id']==pid for x in r['data']['items']};rows=[]
    arms={a['arm_id']:a for a in inv['treatment_arms']}
    for j in frozen:
        if j['paper_id']!=pid or j['diagnostic']:continue
        panel_arms=collections.defaultdict(set)
        for item in j['items']:panel_arms[item['panel_id']].add(item['arm_id'])
        for item in j['items']:
            v,receipt=values.get((j['job_id'],item['item_id']),({},{}));arm=arms[item['arm_id']]
            site=next((x for x in inv['site_registry'] if x['site_id']==item['site_id']),{})
            stratum=next((x for x in inv['stratum_registry'] if x['stratum_id']==item['stratum_id']),{})
            row={**item,'paper_id':pid,'arm_observation_id':pid+':'+j['job_id']+':'+item['item_id'],'outcome_name_reported':item['outcome_metric'],'site_name_reported':site.get('site_name',''),'stratum_label_reported':stratum.get('stratum_label',''),'mean_value':v.get('mean'),'uncertainty_value':v.get('error'),'uncertainty_type':v.get('error_type','unknown'),'mean_status':'read' if v.get('status')=='read' else 'unreadable','error_status':'read' if v.get('error_status')=='read' else ('not_reported' if v.get('error_status')=='not_reported' else 'ambiguous'),'independent_n':arm.get('independent_n'),'n_unit':arm.get('n_unit','unknown'),'table_figure_id':j['table_figure_id'],'row_context':item['panel_locator'],'column_context':item['x_label'],'visual_locator':v.get('locator',''),'reading_interval_low':v.get('lo'),'reading_interval_high':v.get('hi'),'value_raw':'Terra Standard digitization; not a printed numerical table cell','quality_flags':[] if v.get('status')=='read' else ['unreadable_'+v.get('status','missing_batch_result')],'provenance':copy.deepcopy(j['provenance']),'data_location_type':'figure','source_region_id':j['job_id'],'crop_path':j['crop_path'],'crop_sha256':j['crop_sha256'],'source_pdf_sha256':b['pdf_sha256'],'batch_id':receipt.get('batch_id'),'response_id':receipt.get('response_id'),'extractor':MODEL,'extraction_method':'direct_Terra_Standard_fixed_slots','source_accuracy_verified':False,'analysis_ready':False}
            transport=receipt.get('transport','OpenAI_Batch' if receipt.get('batch_id') else 'unavailable')
            # Separate source panels with multiple treatment series cannot be
            # collapsed solely because their crop/year labels coincide. Single-
            # arm panels retain semantic matching instead of forced panel equality.
            row['source_panel_id']=item['panel_id']
            row['source_panel_pairing_key']=j['job_id']+':'+item['panel_id'] if len(panel_arms[item['panel_id']])>1 else ''
            row.update(vision_transport=transport,extraction_method='direct_Terra_fixed_slots_'+transport,
                       value_raw='Terra figure digitization via '+transport+'; not a printed numerical table cell')
            if not v:row['quality_flags']=['unreadable_missing_vision_result']
            identity_notes=planning_identity_warnings(row,j,arms)
            if identity_notes:row['quality_flags'].append('ambiguous_planned_treatment_identity');row['planning_identity_warnings']=identity_notes
            actual=v.get('actual_unit')
            if actual:
                if normalize_unit(actual)!=normalize_unit(item['unit_reported']):row['quality_flags'].append('ambiguous_unit_between_planning_and_reading')
                row['unit_reported']=actual
            row=safe_normalize(row,inv);bind_provenance(row,b);rows.append(row)
    return rows

def scope_guard(row):
    # The reviewed lookup contains exact metric strings from the archived run.
    config=Path(__file__).resolve().parent/'config/water_input_metrics.json'
    metrics=read(config) if config.exists() else []
    if row.get('outcome_domain')=='WUE' and (normalize_unit(row.get('unit_reported')) in ('mm','cm','m3/ha') or row.get('outcome_metric') in metrics):
        row.update(target_outcome_eligible=False,non_target_exclusion_reason='water_input_not_efficiency')
    # Universal outcome safety checks preserve raw data; they never repair values.
    text=' '.join(str(row.get(k,'')) for k in ('outcome_name_reported','outcome_metric','measurement_basis','crop_name')).casefold()
    if row['outcome_domain']=='Yield' and any(x in text for x in ('silage','straw','whole plant','biomass yield','forage')):
        row.setdefault('quality_flags',[]).append('ambiguous_target_yield_non_grain_or_seed')
    if row['outcome_domain']=='Yield' and row.get('measurement_basis') in ('economic_price_equivalent','relative_change_percent'):
        row['target_outcome_eligible']=False
        row['non_target_exclusion_reason']='non_absolute_grain_yield'
        row.setdefault('quality_flags',[]).append('ambiguous_target_yield_non_absolute_grain')
    if row['outcome_domain']=='SWC':
        local=' '.join(str(row.get(k,'')) for k in ('column_context','outcome_name_reported','timepoint_within_year')).lower()
        if re.search(r'\bsaturated\b|at saturation|saturated[ _-]+water',local):
            row['measurement_scope']='saturation_reference_condition'
            row.setdefault('quality_flags',[]).append('ambiguous_reference_condition_not_field_water_mean')
        if re.search(r'water[ _-]+absorb|absorbed[ _-]+water',local):
            row['measurement_scope']='water_absorption_change_or_process'
            row.setdefault('quality_flags',[]).append('ambiguous_water_absorption_not_absolute_soil_water_mean')
    excluded_metrics={('Yield','straw_yield'):'non_grain_yield',('NUE','nitrogen_harvest_index'):'nitrogen_harvest_index_not_NUE'}
    reason=excluded_metrics.get((row.get('outcome_domain'),row.get('outcome_metric')))
    if row.get('measurement_scope') in ('saturation_reference_condition','water_absorption_change_or_process'):
        reason=row['measurement_scope']
    if reason:row.update(target_outcome_eligible=False,non_target_exclusion_reason=reason)
    return row

CORE=('papers','experiments','treatment_arms','comparisons','observations')
def retained_part_rows(part):
    rows=list(part.get('observations',[]))
    ids={r.get('arm_observation_id') for r in rows if r.get('arm_observation_id')}
    rows.extend(r for r in part.get('quarantined_observations',[]) if not r.get('arm_observation_id') or r['arm_observation_id'] not in ids)
    return rows

def assemble_one(paper,final=True):
    pid=paper['paper_id'];folder=OUT/'papers'/pid;b=read(folder/'source_bundle.json')
    text=read(folder/'text_done.json');vision=read(folder/'vision_done.json') if (folder/'vision_done.json').exists() else {}
    core={k:[] for k in CORE};pairs=[];manager=[];duplicates=[];rows=[]
    inv=read(folder/'inventory.json') if (folder/'inventory.json').exists() else None
    if inv:
        inv['paper']['source_pdf_sha256']=b['pdf_sha256']
        for group in ('experiments','treatment_arms','comparisons','assets','site_registry','stratum_registry','metric_registry','measurement_basis_rules'):
            for record in inv.get(group,[]):bind_provenance(record,b,{a['arm_id']:a for a in inv['treatment_arms']})
        integrate_metadata(inv,b,pid,folder)
        save(folder/'inventory.json',inv)
        leaves=sorted((folder/'text_parts').glob('*.json'))
        rows=[r for p in leaves for r in retained_part_rows(read(p))]
        rows+=figure_rows(pid,inv,b)
        if (folder/'bd_raw.json').exists():rows+=read(folder/'bd_raw.json').get('data',{}).get('observations',[])
        warnings=completeness_warnings(inv,rows,b);save(folder/'completeness_warnings.json',warnings)
        if warnings:text={**text,'status':'partial','errors':text.get('errors',[])+warnings}
        for i,r in enumerate(rows):
            if r.get('supporting_variable')=='bulk_density':
                r.update(target_outcome_eligible=False)
                rows[i]=r
                continue
            r=safe_normalize(r,inv);r=scope_guard(r);annotate_soc(r,inv)
            bind_provenance(r,b)
            arm=next((a for a in inv['treatment_arms'] if a['arm_id']==r.get('arm_id')),{})
            crops=' '.join(arm.get('management',{}).get('crop_sequence',[])).lower()
            target=bool(re.search(r'wheat|maize|corn|rice|barley|rye|sorghum|oat|millet|triticale|bean|pea|lentil|pulse|cereal',crops))
            excluded=bool(re.search(r'pasture|grass|alfalfa|cotton|rapeseed|sugar.?beet|stevia|agave|fruit|peanut',crops))
            r['target_crop_eligible']=False if excluded and not target else True if target else None
            r['observation_scope']='audit_only_non_target_crop' if r['target_crop_eligible'] is False else 'target_or_scope_review'
            rows[i]=r
        rows,duplicates=deduplicate(rows)
        pairs=build_pairs(pid,inv,rows)
        arms={a['arm_id']:a for a in inv['treatment_arms']}
        core['papers']=[{'paper_id':pid,**inv['paper'],'current_data_admission':inv['admission_confirmed'],'current_admission_reason':inv['admission_reason']}]
        for name in ('experiments','treatment_arms','comparisons'):core[name]=[{**core_entity(r),'paper_id':pid} for r in inv[name]]
        for exp in core['experiments']:
            armids={a['arm_id'] for a in inv['treatment_arms'] if a.get('experiment_id')==exp['experiment_id']}
            exp['sites']=[core_entity(s) for s in inv.get('site_registry',[]) if not s.get('arm_ids') or armids.intersection(s['arm_ids'])]
        core['observations']=rows
        manager=[{**p,'treatment_management':arms.get(p['treatment_arm_id'],{}).get('management',{}),'control_management':arms.get(p['control_arm_id'],{}).get('management',{})} for p in pairs]
    else:core['papers']=[dict(paper_id=pid,title=paper['title'],current_data_admission=None)]
    for group in list(core.values())+[pairs,manager]:
        for r in group:r.update(production_id=paper['production_id'],source_pdf_sha256=b['pdf_sha256'],source_accuracy_verified=False,analysis_ready=False)
    records=[r for r in Budget().records() if r['paper']==pid];ds=[r for r in records if r['provider']=='deepseek'];oa=[r for r in records if r['provider']=='openai']
    mean=[p for p in pairs if p['mean_tier_pass']];weighted=[p for p in pairs if p['n_weighted_tier_pass']]
    status='error' if not inv else 'partial' if text['status']!='complete' or vision.get('status')=='partial' else 'complete'
    stat=dict(paper_id=pid,production_id=paper['production_id'],sample_design=paper['sample_design'],status=status if final else 'text_persisted',text_status=text['status'],vision_status=vision.get('status','pending'),current_data_admission=inv['admission_confirmed'] if inv else None,observations=len(rows),candidate_pairs=len(pairs),mean_pairs=len(mean),n_weighted_pairs=len(weighted),var_weighted_pairs=sum(p['var_weighted_tier_pass'] for p in pairs),mean_pair_pass_rate=len(mean)/len(pairs) if pairs else 0,n_weighted_pair_pass_rate=len(weighted)/len(pairs) if pairs else 0,mean_tillage_only=sum(p['contrast_class']=='tillage_only' for p in mean),mean_joint_intervention=sum(p['contrast_class']=='joint_intervention' for p in mean),mean_unclear_management=sum(p['contrast_class']=='unclear' for p in mean),mean_text_table=sum(p['data_location_type']=='table_or_text' for p in mean),mean_figure=sum(p['data_location_type']=='figure' for p in mean),raw_figure_regions=sum(a['kind']=='figure' for a in b['assets']),filtered_target_regions=sum(a['action']=='read_figure' for a in inv['assets']) if inv else 0,planned_full_figures=vision.get('figures',0),planned_points=vision.get('slots',0),read_points=vision.get('read_points',0),deepseek_requests=len(ds),deepseek_cny=sum(r['cost'] or 0 for r in ds),deepseek_1x_cny=sum(ds_cost(json.loads(r['audit']),1) or 0 for r in ds if r['audit']),deepseek_2x_cny=sum(ds_cost(json.loads(r['audit']),2) or 0 for r in ds if r['audit']),openai_plan_usd=sum(r['cost'] or 0 for r in oa if r['phase']=='plan'),openai_read_usd=sum(r['cost'] or 0 for r in oa if r['phase']=='read'),openai_standard_usd=sum(r['cost'] or 0 for r in oa),unknown_requests=sum(r['state']!='settled' for r in records),text_seconds=text['seconds'],vision_seconds=vision.get('seconds',0),remaining_mean_blockers=dict(collections.Counter(v for p in pairs for v in p['mean_blockers'])),remaining_weighting_flags=dict(collections.Counter(v for p in mean for v in p['flag_codes'])),text_errors=text.get('errors',[text.get('error')] if text.get('error') else []),vision_errors=vision.get('errors',[]),zero_reason='' if mean else 'no_shared_observation_key' if not pairs and rows else 'no_target_values' if not rows else 'all_pairs_blocked',source_accuracy_verified=False,analysis_ready=False)
    for name,value in [('merged_observations',rows),('duplicates',duplicates),('pairs',pairs),('core_tables',core),('management_joined',manager)]:save(folder/(name+'.json'),value)
    for name,data in core.items():csv_write(folder/'five_core_tables'/(name+'.csv'),data)
    csv_write(folder/'一级配对.csv',pairs);csv_write(folder/'management_joined.csv',manager)
    # One database transaction commits all five tables for a paper. Raw receipts stay immutable.
    PRODUCTION.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(PRODUCTION/'five_core_tables.sqlite',timeout=120) as db:
        db.execute('PRAGMA journal_mode=WAL');db.execute('BEGIN IMMEDIATE')
        for name,data in core.items():
            db.execute(f'CREATE TABLE IF NOT EXISTS {name} (production_id TEXT,paper_id TEXT,record_id TEXT,payload TEXT,PRIMARY KEY(paper_id,record_id))')
            db.execute(f'DELETE FROM {name} WHERE paper_id=?',(pid,))
            db.executemany(f'INSERT INTO {name} VALUES (?,?,?,?)',[(paper['production_id'],pid,str(i),packed(r)) for i,r in enumerate(data)])
        db.commit()
    db.close()
    save(folder/'paper_summary.json',stat)
    if final:save(folder/'production_done.json',dict(paper_id=pid,utc=utc(),status=status,core_tables_sha256=sha256(folder/'core_tables.json'),pairs_sha256=sha256(folder/'pairs.json'),full_wave_continuation_authorized=False))
    return stat

def aggregate(decisions_folder=None):
    core={k:[] for k in CORE};stats=[];pairs=[];manager=[]
    manifest=read(OUT/'wave_manifest.json')['papers']
    failures=collect_run_failures(OUT,manifest)
    csv_write(DEST/'run_failures.csv',failures,list(FAILURE_COLUMNS))
    for paper in read(OUT/'wave_manifest.json')['papers']:
        folder=OUT/'papers'/paper['paper_id']
        if not (folder/'paper_summary.json').exists():
            stats.append(dict(paper_id=paper['paper_id'],production_id=paper['production_id'],status='failed',observations=0,candidate_pairs=0,mean_pairs=0,n_weighted_pairs=0,var_weighted_pairs=0))
            continue
        stats.append(read(folder/'paper_summary.json'));pairs+=read(folder/'pairs.json');manager+=read(folder/'management_joined.json')
        for name,rows in read(folder/'core_tables.json').items():core[name]+=rows
    inventories={p['paper_id']:read(OUT/'papers'/p['paper_id']/'inventory.json') for p in read(OUT/'wave_manifest.json')['papers'] if (OUT/'papers'/p['paper_id']/'inventory.json').exists()}
    from review_decisions import decision_folder
    decisions_folder=decision_folder(decisions_folder or OUT/'decisions')
    real_decisions=Path(__file__).resolve().parent/'decisions'
    original_decisions={p:sha256(p) for p in real_decisions.glob('*.csv')}
    expand_queue_decisions(DEST,decisions_folder)
    requests=[]
    orphaned=apply_decisions(inventories,core['observations'],pairs,decisions_folder,requests_out=requests)
    entities=[r for inv in inventories.values() for name in ('treatment_arms','site_registry','experiments','comparisons') for r in inv.get(name,[])]
    for name,key in (('treatment_arms','arm_id'),('experiments','experiment_id'),('comparisons','comparison_id')):
        mapped={(r['paper_id'],r[key]):r for inv in inventories.values() for r in inv.get(name,[])}
        for r in core[name]:r.update(core_entity(mapped.get((r['paper_id'],r[key]),{})))
    for pid,inv in inventories.items():save(OUT/'papers'/pid/'inventory.json',inv)
    observations={r['arm_observation_id']:r for r in core['observations']}
    for pair in pairs:
        for key in ('treatment_observation_id','control_observation_id'):
            for code in observations.get(pair.get(key),{}).get('flag_codes',[]):emit(pair,code)
        pair.update(compute_tiers(pair['flag_codes']))
        from flag_rules import FLAGS
        pair['mean_blockers']=[code for code in pair['flag_codes'] if FLAGS[code]['blocks']=='effect']
    for pair in pairs:pair['default_analysis_filter']=default_filter(pair,pairs)
    manager=[]
    PRODUCTION.mkdir(parents=True,exist_ok=True)
    for stat in stats:
        pid=stat['paper_id'];folder=OUT/'papers'/pid
        pp=[p for p in pairs if p['paper_id']==pid]
        cc={name:[r for r in rows if r['paper_id']==pid] for name,rows in core.items()}
        arms={r['arm_id']:r for r in cc['treatment_arms']}
        pm=[{**p,'treatment_management':arms.get(p['treatment_arm_id'],{}).get('management',{}),'control_management':arms.get(p['control_arm_id'],{}).get('management',{})} for p in pp]
        manager+=pm
        stat.update(mean_pairs=sum(p['mean_tier_pass'] for p in pp),n_weighted_pairs=sum(p['n_weighted_tier_pass'] for p in pp),var_weighted_pairs=sum(p['var_weighted_tier_pass'] for p in pp))
        for name,value in [('merged_observations',cc['observations']),('pairs',pp),('core_tables',cc),('management_joined',pm),('paper_summary',stat)]:save(folder/(name+'.json'),value)
        for name,rows in cc.items():csv_write(folder/'five_core_tables'/(name+'.csv'),rows)
        csv_write(folder/'一级配对.csv',pp);csv_write(folder/'management_joined.csv',pm)
        with sqlite3.connect(PRODUCTION/'five_core_tables.sqlite',timeout=120) as db:
            for name,rows in cc.items():
                db.execute(f'CREATE TABLE IF NOT EXISTS {name} (production_id TEXT,paper_id TEXT,record_id TEXT,payload TEXT,PRIMARY KEY(paper_id,record_id))')
                db.executemany(f'UPDATE {name} SET payload=? WHERE paper_id=? AND record_id=?',[(packed(r),pid,str(i)) for i,r in enumerate(rows)])
        db.close()
        stat['status']=failure_status(cc['observations'],[f for f in failures if f['paper_id']==pid],stat['status'])
        save(folder/'paper_summary.json',stat)
        done=read(folder/'production_done.json') if (folder/'production_done.json').exists() else {'paper_id':pid}
        done['status']=stat['status']
        done.update(core_tables_sha256=sha256(folder/'core_tables.json'),pairs_sha256=sha256(folder/'pairs.json'))
        save(folder/'production_done.json',done)
    queue=review_queue(core['observations']+pairs+entities+requests+orphaned)
    from flag_rules import config_error
    changed=[str(p) for p,h in original_decisions.items() if sha256(p)!=h]
    if changed:config_error('Read-only decisions changed: '+str(changed))
    save(OUT/'decision_hash_verification.json',dict(files={str(p):h for p,h in original_decisions.items()},mismatches=changed))
    csv_write(DEST/'review_queue.csv',grouped_review_queue(queue),list(QUEUE_COLUMNS))
    csv_write(DEST/'review_queue_records.csv',queue,list(RECORD_QUEUE_COLUMNS))
    csv_write(DEST/'unmapped_quality_notes.csv',unmapped_notes(core['observations']),['quality_flag','papers','rows','example_record_id'])
    save(DEST/'eligibility_requests.json',requests)
    csv_write(DEST/'level1_pairs.csv',pairs)
    save(DEST/'orphaned_decisions.json',orphaned)
    for name,rows in core.items():csv_write(DEST/'five_core_tables'/(name+'.csv'),rows)
    for name,rows in [('逐篇盘点',stats),('一级配对',pairs),('management_joined',manager)]:csv_write(DEST/(name+'.csv'),rows)
    save(DEST/'paper_summary.json',stats);save(DEST/'pairs.json',pairs)
    summary=dict(papers=len(stats),statuses=dict(collections.Counter(s['status'] for s in stats)),mean_pairs=sum(s['mean_pairs'] for s in stats),n_weighted_pairs=sum(s['n_weighted_pairs'] for s in stats),var_weighted_pairs=sum(s['var_weighted_pairs'] for s in stats),candidate_pairs=len(pairs),papers_with_mean=sum(s['mean_pairs']>0 for s in stats),papers_with_weighted=sum(s['n_weighted_pairs']>0 for s in stats),mean_text_table=sum(p['mean_tier_pass'] and p['data_location_type']=='table_or_text' for p in pairs),mean_figure=sum(p['mean_tier_pass'] and p['data_location_type']=='figure' for p in pairs),remaining_mean_blockers=dict(collections.Counter(v for p in pairs for v in p['mean_blockers'])),remaining_weighting_flags=dict(collections.Counter(v for p in pairs if p['mean_tier_pass'] for v in p['flag_codes'])),source_accuracy_verified=False,analysis_ready=False,remaining_waves_authorized=False,**Budget().totals())
    save(DEST/'combined_summary.json',summary);return stats,summary

