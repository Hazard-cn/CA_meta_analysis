"""Complete P0-P4 paper workflow with two blind reads and one bounded repair."""
import copy
import time
from pathlib import Path
from . import schema, prompts
from .packet import full_text, page_text, source_pages, validate_source_pages, prepare_source_views, view_images, validate_packet_input
from .transport import message, continuation
from .checks import grid_coverage, inventory_diff, diff_cells, check_cell, locked_rework, standardized
from .assembly import assemble, block_key
from .legacy.assembly_io import csv_write
from .legacy.provenance import quote_match
from .util import PROVISIONAL, packed, digest, write, sha256, allowed
from .compact import expand_inventory, OUTPUT_CEILING

def missing_cell(cell,source):
    return dict(cell_id=cell['cell_id'],value_raw='',mean_value=None,uncertainty_type='unknown',uncertainty_value=None,
        unit_reported=cell['unit_reported'],independent_n=None,n_unit='unknown',uncertainty_n_scope='unresolved',
        uncertainty_n_quote='',status='not_extractable',missing_reason='model_omitted_frozen_cell',physical_page=source['physical_page'],
        location='',quote='',visual_locator='',reading_interval_low=None,reading_interval_high=None,is_change_score=None,is_baseline_zero=None)

def paper_pipeline(packet,transport,folder):
    validate_packet_input(packet)
    folder=allowed(folder); folder.mkdir(parents=True,exist_ok=True)
    pid=packet['paper_id']; start=time.monotonic(); review=[]; rules=prompts.rules()
    context={'paper_id':pid,'pages':[{k:p.get(k) for k in ('physical_page','width','height','dpi','native_text_present','image_only_evidence')} for p in packet['pages']],
             'full_text':full_text(packet)}
    first_history=[message(packed(context),[p['image_path'] for p in packet['pages']])]
    compact=transport.call('inventory',rules+'\n'+prompts.INVENTORY,first_history,schema.COMPACT_INV,OUTPUT_CEILING)
    inv=expand_inventory(compact)
    blind_history=[message(packed(context),[p['image_path'] for p in packet['pages']])]
    blind=transport.call('inventory_blind',rules+'\n'+prompts.BLIND,blind_history,schema.BLIND,32768)
    discrepancies=inventory_diff(inv,blind)
    write(folder/'inventory_first.json',{'data':compact,'wire_format':'compact_dimensions','expanded_data':inv,**PROVISIONAL});write(folder/'inventory_blind.json',{'data':blind,**PROVISIONAL})
    if discrepancies:
        history=continuation(first_history,compact,'Reconcile this independent census once. Return the entire corrected compact inventory; keep unresolved scope explicit.\n'+packed({'discrepancies':discrepancies,'blind':blind}))
        compact=transport.call('inventory_reconcile',rules+'\n'+prompts.INVENTORY,history,schema.COMPACT_INV,OUTPUT_CEILING)
        inv=expand_inventory(compact)
    remaining=inventory_diff(inv,blind)
    review.extend({'stage':'P1','source_id':'','cell_id':'','detail':packed(d),'code':d['code'],'fields':[]} for d in remaining)
    for arm in inv['treatment_arms']:
        if arm['independent_n'] is not None and not arm['independent_n_quote']:
            review.append({'stage':'P1','source_id':'','cell_id':'','code':'R06','fields':['independent_n'],
                'detail':'Independent n has no source quote for arm '+arm['arm_id']})
    # Only the model's registry supplies source locations and page spans.
    for source in inv['source_registry']:
        validate_source_pages(packet,source)
    frozen={'inventory':inv,'inventory_sha256':digest(inv),**PROVISIONAL}
    write(folder/'compact_inventory.json',{'inventory':compact,'expansion':'deterministic dimension product minus explicit exclusions',**PROVISIONAL})
    write(folder/'frozen_inventory.json',frozen)
    (folder/'frozen_inventory.sha256').write_text(sha256(folder/'frozen_inventory.json')+'\n','utf8')
    write(folder/'inventory_diff.json',{'first':discrepancies,'remaining':remaining,**PROVISIONAL})
    rows=[]; source_times=[];source_views={}
    coverage=[dict(grid_coverage(s['grid'],[]),source_id=s['source_id'],first_pass_returned_cells=0,
        blind_returned_cells=0,accepted_repairs=0,explicit_missing_or_unreadable=0,
        synthesized_placeholders=0,readable=0,not_extractable=0)
        for s in inv['source_registry'] if s['include']]
    # Persist all frozen denominators before the first value call, including
    # sources in papers that later stop partway through extraction.
    write(folder/'grid_coverage.json',{'sources':coverage,**PROVISIONAL})
    for source in inv['source_registry']:
        if not source['include']:
            continue
        source_start=time.monotonic()
        views=prepare_source_views(packet,source,folder)
        source_views[source['source_id']]=views
        write(folder/'source_page_views.json',{'source_registry_origin':'P1_model_answer_only','sources':source_views,**PROVISIONAL})
        images=view_images(views)
        natives={v['physical_page']:v['native_text'] for v in views}
        def native_for(cell):return natives.get(cell['physical_page'],'')
        source_cells=[]; returned_ids=set(); blind_ids=set(); repaired_ids=set(); real_ids=set()
        for offset in range(0,len(source['grid']),60):
            grid=source['grid'][offset:offset+60]
            phase=source['source_id']+'_'+str(offset//60)
            payload={'source':{k:v for k,v in source.items() if k!='grid'},'grid':grid,
                     'page_native_text':[{'physical_page':p,'text':natives[p],
                         'image_only_evidence':not natives[p],
                         'native_text_scope':next(v['native_text_scope'] for v in views if v['physical_page']==p)} for p in source_pages(source)],
                     'image_order':[{'physical_page':v['physical_page'],'image_path':path,'role':'full_page' if path==v['full_page_path'] else 'padded_model_crop'}
                         for v in views for path in dict.fromkeys((v['image_path'],v['full_page_path']))],
                     'design':{k:inv[k] for k in ('paper','experiments','treatment_arms','comparisons')},
                     'inventory_sha256':digest(inv)}
            history=[message(packed(payload),images)]
            effort='high' if source['kind']=='figure' and len(source['grid'])>60 else 'medium'
            first=transport.call('extract_'+phase,rules+'\n'+prompts.EXTRACT,history,schema.EXTRACT,16384,effort)
            check=transport.call('verify_'+phase,rules+'\n'+prompts.VERIFY,
                [message(packed(payload),images)],schema.EXTRACT,16384,effort)
            first_cov=grid_coverage(grid,first['cells']); blind_cov=grid_coverage(grid,check['cells'])
            if first_cov['duplicates'] or first_cov['extra'] or blind_cov['duplicates'] or blind_cov['extra']:
                raise ValueError('Model returned duplicate or foreign cell identities')
            returned_ids.update(c['cell_id'] for c in first['cells'])
            blind_ids.update(c['cell_id'] for c in check['cells'])
            byid={c['cell_id']:c for c in check['cells']}
            byid.update({c['cell_id']:c for c in first['cells']})
            real_ids.update(byid)
            cells=[byid.get(g['cell_id'],missing_cell(g,source)) for g in grid]
            findings=diff_cells(cells,check['cells'],source['kind']=='figure')
            for g in grid:
                if g['cell_id'] not in returned_ids:
                    findings.append({'cell_id':g['cell_id'],'code':'H12','fields':list(cells[0]),
                                     'detail':'First reader omitted frozen cell'})
            for g,c in zip(grid,cells):
                errors,_=check_cell(g,c,source,native_for(c),native_for(c));findings.extend(errors)
            write(folder/'sources'/(phase+'.first.json'),{'data':first,**PROVISIONAL})
            write(folder/'sources'/(phase+'.blind.json'),{'data':check,**PROVISIONAL})
            if findings:
                retry=continuation(history,{'cells':cells},prompts.REWORK+'\n'+packed({'located_findings':findings,'independent_reading':check}))
                revised=transport.call('rework_'+phase,rules+'\n'+prompts.EXTRACT,retry,schema.EXTRACT,16384,effort)
                try:
                    cells=locked_rework(cells,revised['cells'],findings)
                    repaired_ids.update(c['cell_id'] for c in cells if c['missing_reason']!='model_omitted_frozen_cell')
                    real_ids.update(repaired_ids)
                except ValueError as exc:
                    review.append({'stage':'P3','source_id':source['source_id'],'cell_id':'','code':'H12','fields':[],
                                   'detail':str(exc)+'; entire repair rejected, original readings retained'})
                write(folder/'sources'/(phase+'.rework.json'),{'data':revised,**PROVISIONAL})
            final_findings=diff_cells(cells,check['cells'],source['kind']=='figure')
            for g,c in zip(grid,cells):
                assert g['cell_id']==c['cell_id'], 'Frozen grid/value cell ID mismatch before merge'
                native=native_for(c)
                errors,std=check_cell(g,c,source,native,native);final_findings.extend(errors)
                cell_findings=[f for f in final_findings if f['cell_id']==g['cell_id']]
                view=next((v for v in views if v['physical_page']==c['physical_page']),views[0])
                image_only=view['image_only_evidence'] or c['physical_page'] not in natives
                proven=bool(c['quote'] and native.strip() and quote_match(c['quote'],native)[0])
                located=proven or bool(image_only and c['visual_locator'] and c['location'])
                verification=('not_verified' if g['cell_id'] not in returned_ids or g['cell_id'] not in blind_ids
                              else 'disagreed' if any(f['code']=='R14' for f in cell_findings) else 'agreed')
                row={**g,**c,**std,'paper_id':pid,'arm_observation_id':pid+':'+g['cell_id'],
                    'outcome_name_reported':g['outcome_metric'],'table_figure_id':source['table_figure_id'],
                    'mean_status':'read' if c['status']=='read' else 'unreadable','error_status':'read' if c['uncertainty_value'] is not None else 'not_reported',
                    'data_location_type':source['kind'],'source_id':source['source_id'],
                    'source_pdf_sha256':packet['pdf_sha256'],'crop_path':view['image_path'],'crop_sha256':view['image_sha256'],
                    'image_only_evidence':image_only,
                    'source_scope_checked':view['source_scope_checked'],'native_text_scope':view['native_text_scope'],
                    'provenance':[{'source_id':source['source_id'],'quote':c['quote'],'location':c['location'],
                                   'physical_page':c['physical_page'],'quote_match':proven,'image_only_evidence':image_only}],
                    'core_evidence_located':located,'source_evidence_located':located,'quality_flags':[],
                    'flag_codes':sorted({f['code'] for f in cell_findings}),
                    'local_validation_errors':[f['detail'] for f in cell_findings if f['code']=='H12'],
                    'cell_binding_checked':not any(f['code'] in ('H01','H12') for f in cell_findings),
                    'independent_verification_checked':g['cell_id'] in {x['cell_id'] for x in check['cells']},
                    'independent_verification_status':verification,
                    'independent_verification_agreed':verification=='agreed',
                    **{k:v for k,v in PROVISIONAL.items() if k!='defaults'}}
                source_cells.append(row)
            row_by_id={r['cell_id']:r for r in source_cells}
            review.extend({'stage':'P3','source_id':source['source_id'],**f,
                'crop_path':row_by_id.get(f['cell_id'],{}).get('crop_path',views[0]['image_path'])} for f in final_findings)
            count=next(s for s in coverage if s['source_id']==source['source_id'])
            count.update(grid_coverage(source['grid'],[{'cell_id':cid} for cid in sorted(real_ids)]))
            count.update(first_pass_returned_cells=len(returned_ids),blind_returned_cells=len(blind_ids),
                accepted_repairs=len(repaired_ids),explicit_missing_or_unreadable=sum(
                    r['cell_id'] in real_ids and r['status']!='read' for r in source_cells),
                synthesized_placeholders=sum(r['cell_id'] not in real_ids for r in source_cells),
                readable=sum(r['cell_id'] in real_ids and r['status']=='read' for r in source_cells),
                not_extractable=sum(r['cell_id'] in real_ids and r['status']=='not_extractable' for r in source_cells))
            write(folder/'grid_coverage.json',{'sources':coverage,**PROVISIONAL})
        rows.extend(source_cells)
        source_times.append({'source_id':source['source_id'],'seconds':time.monotonic()-source_start})
    # Cross-source conflicts operate on scientific identity, never row IDs.
    seen={}
    for row in rows:
        key=block_key(row)+(row['timepoint_scope'],row['timepoint_within_year'])
        previous=seen.get(key)
        if previous and previous['source_id']!=row['source_id'] and (previous['mean_standard'],previous['sd_standard'])!=(row['mean_standard'],row['sd_standard']):
            previous['value_conflict']=row['value_conflict']=True
            review.append({'stage':'P3','source_id':row['source_id'],'cell_id':row['cell_id'],'code':'H05',
                'fields':['mean_value','uncertainty_value'],'detail':'Cross-source conflict with '+previous['cell_id'],'crop_path':row['crop_path']})
        else: seen[key]=row
    core,pairs=assemble(pid,inv,rows,folder)
    # Ensure inherited v5.11 blockers and missingness flags also enter the review queue.
    existing={(r.get('cell_id'),r['code']) for r in review}
    for row in rows:
        for code in row.get('flag_codes',[]):
            if (row['cell_id'],code) not in existing:
                review.append({'stage':'P4','source_id':row['source_id'],'cell_id':row['cell_id'],'code':code,
                    'fields':[],'detail':'Deterministic gate flag','crop_path':row['crop_path']})
    for pair in pairs:
        for code in pair.get('flag_codes',[]):
            review.append({'stage':'P4','source_id':'','cell_id':'','pair_id':pair['pair_id'],'code':code,
                'fields':[],'detail':'Pair-level gate flag; '+packed(pair.get('flag_reasons',{}).get(code,[]))})
    for r in review: r.update(paper_id=pid,scope_status='provisional',source_accuracy_verified=False,analysis_ready=False)
    csv_write(allowed(folder/'review_queue.csv'),review,fields=None if review else ['paper_id','stage','source_id','cell_id','code','fields','detail','scope_status'])
    write(folder/'review_queue.json',review)
    write(folder/'grid_coverage.json',{'sources':coverage,**PROVISIONAL})
    calls=transport.calls
    ledger={'paper_id':pid,'status':'completed','first_pass_seconds':sum(c['seconds'] for c in calls if not c['rework']),
            'rework_seconds':sum(c['seconds'] for c in calls if c['rework']),'wall_seconds':time.monotonic()-start,
            'cost_usd':sum(c['cost_usd'] for c in calls),'provider_calls':sum(not c.get('mock',False) for c in calls),
            'mock_calls':sum(c.get('mock',False) for c in calls),'calls':calls,'source_times':source_times,
            'scope':{'expected_cells':sum(s['expected'] for s in coverage),'extracted_cells':sum(s['extracted'] for s in coverage),
                     'synthesized_placeholders':sum(s['synthesized_placeholders'] for s in coverage),
                     'independently_checked':sum(r['independent_verification_checked'] for r in rows),
                     'native_token_checkable':sum(not r['image_only_evidence'] for r in rows),
                     'image_only_evidence_cells':sum(r['image_only_evidence'] for r in rows),
                     'image_only_evidence_sources':sum(any(v['image_only_evidence'] for v in vs) for vs in source_views.values()),
                     'image_only_evidence_source_regions':sum(v['image_only_evidence'] for vs in source_views.values() for v in vs),
                     'source_scope_unchecked_regions':sum(not v['source_scope_checked'] for vs in source_views.values() for v in vs),
                     'image_only_evidence_pages':len({v['physical_page'] for vs in source_views.values() for v in vs if v['image_only_evidence']}),
                     'fully_image_only_pdf_pages':sum(not p['native_text_present'] for p in packet['pages']),
                     'unchecked_cells':[r['cell_id'] for r in rows if not r['independent_verification_checked']],
                     'review_queue_records':len(review),'inventory_unresolved':len(remaining),
                     'human_source_checked':0},**PROVISIONAL}
    write(folder/'ledger.json',ledger)
    return {'paper_id':pid,'pairs':len(pairs),'observations':len(rows),'review_queue_records':len(review),'ledger':ledger}
