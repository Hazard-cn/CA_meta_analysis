"""Replay saved interpretations; original IDs, numbers and payloads stay intact."""
import copy,json,re
from pathlib import Path
from .util import read,sha256,digest,RUN
from .canonical import normalize_row
from .checks import number,token_present
from production_extraction.region_text import garbled, original_region, repair_table_regions

def inventory_at(folder):
    folder=Path(folder)
    for name in ('frozen_inventory.json','inventory.json','inventory_raw.json'):
        p=folder/name
        if p.exists():
            d=read(p);return d.get('inventory',d),p
    for p in sorted((folder/'requests').glob('*.response.json')):
        response=read(p)
        for output in response.get('output',[]):
            for content in output.get('content',[]):
                text=content.get('text','')
                if not text:continue
                try:d=json.loads(text)
                except (ValueError,TypeError):continue # except-class: probe
                if isinstance(d,dict) and 'treatment_arms' in d and 'experiments' in d:
                    if any('grid' not in s for s in d.get('source_registry',[])):
                        from .compact import expand_inventory
                        d=expand_inventory(d)
                    return d,p
    return None,None

def select_replay(paper):
    if paper.get('replay_folder'):return Path(paper['replay_folder'])
    candidates=[]
    for rec in paper['identity']['replays']:
        if rec.get('observations_file') and rec.get('has_usable_saved_table_observations'):
            p=Path(rec['observations_file']).parent
            # Prefer latest coherent complete interpretation, not a mixture of runs.
            candidates.append((('v5_11' in str(p)),rec.get('all_observation_count',0),str(p),p))
    return max(candidates)[-1] if candidates else None

def default_row(row,pid):
    defaults={'cell_id':row.get('arm_observation_id',''),'outcome_metric':'unclear','carbon_pool':'','carbon_pool_label':'',
              'crop_name':'','crop_phase':'','crop_scope':'unclear','site_id':'','measurement_year':'','season_label':'','timepoint_within_year':'',
              'soil_depth_top_cm':None,'soil_depth_bottom_cm':None,'mean_value':None,'uncertainty_value':None,'unit_reported':'',
              'uncertainty_type':'not_reported','uncertainty_n_scope':'unresolved','n_unit':'unclear','independent_n':None,
              'mean_status':'read','error_status':'not_reported','is_marginal_mean':False,'measurement_basis':'',
              'provenance':[],'flag_codes':[],'quality_flags':[],'data_location_type':'table','table_figure_id':'','cell_binding_checked':False}
    for k,v in defaults.items():row.setdefault(k,v)
    row['paper_id']=pid
    if number(row['uncertainty_value']):row['error_status']='read'
    return row

def refresh_evidence(row,bundle):
    """Recompute the revised numeric/label gate, retaining every prior finding."""
    row['prior_flag_codes']=list(row.get('flag_codes',[]));row['prior_local_validation_errors']=row.get('local_validation_errors',[])
    codes=set(row.get('flag_codes',[]))
    native='\n'.join(s.get('text','') for s in bundle.get('sources',[]) if s.get('kind','native_pdf_text')=='native_pdf_text' and
                     (not row.get('physical_page') or s.get('physical_page')==row['physical_page']))
    assets = {a.get('region_id'): a for a in bundle.get('assets', []) if a.get('region_id')}
    asset = assets.get(original_region(row.get('source_region_id'), assets))
    if asset and not asset.get('native_region_text'):
        asset = None
    if asset:
        if garbled(asset['native_region_text']) and not asset.get('region_text_check'):
            repair_table_regions(bundle)
        native=asset['native_region_text']
        if asset.get('region_text_check'):
            row['region_text_check'] = asset['region_text_check']
    row['native_token_scope']='table_region' if asset else 'page' if row.get('physical_page') else 'document'
    # Native text is evidence for numeric presence, not scientific correctness.
    row['native_text_available']=bool(native.strip())
    numeric_ok=not native.strip() or not number(row.get('mean_value')) or token_present(row['mean_value'],native)
    row['numeric_token_verified']=bool(native.strip()) and numeric_ok
    uncertainty_ok=not native.strip() or not number(row.get('uncertainty_value')) or token_present(row['uncertainty_value'],native)
    row['uncertainty_token_verified']=bool(native.strip()) and number(row.get('uncertainty_value')) and uncertainty_ok
    if row.get('data_location_type')!='figure' and not uncertainty_ok:
        row['uncertainty_native_check']={'raw_value':row['uncertainty_value'],'raw_type':row.get('uncertainty_type'),
            'printed_cell':row.get('uncertainty_source_cell') or row.get('value_raw'),'scope':row['native_token_scope'],'status':'token_absent_withheld'}
        # Keep the transcribed raw value, especially in lossless Mode B. The
        # existing dispersion gate rejects this status before SD conversion.
        row['error_status']='native_token_absent';codes.add('W02')
        row.setdefault('flag_reasons',{}).setdefault('W02',[]).append('Uncertainty token absent from native '+row['native_token_scope']+' text; raw evidence retained')
    if row.get('data_location_type')=='figure':numeric_ok=bool(row.get('visual_locator') or row.get('source_point_locator'))
    codes.discard('H01')
    if not numeric_ok:codes.add('H01')
    errors=[e for e in row.get('local_validation_errors',[]) if e not in ('Frozen row/column labels not found in source region',)]
    if row.get('local_validation_errors') and not errors:codes.discard('H12');codes.add('R02')
    row['local_validation_errors']=errors
    if not native.strip():codes.add('R02')
    row['flag_codes']=sorted(codes);row['cell_binding_checked']=numeric_ok and 'H12' not in codes
    return row

def ingest(paper,bundle):
    folder=select_replay(paper)
    if folder is None:return None,[],{'status':'missing_cached_observations','ocr_available':bool(bundle['assets'])}
    inv,invpath=inventory_at(folder)
    if inv is None:return None,[],{'status':'missing_inventory','path':str(folder)}
    paths=[];raw=[]
    for name in ('core_tables.json','merged_observations.json','observations.json','text_observations.json'):
        p=folder/name
        if p.exists():
            data=read(p);raw=data['observations'] if isinstance(data,dict) and 'observations' in data else data
            if isinstance(raw,list):paths=[p];break
    if not paths:
        for p in sorted((folder/'text_parts').glob('*.json')):
            data=read(p);items=data.get('observations',[]) if isinstance(data,dict) else data
            if isinstance(items,list):raw.extend(items);paths.append(p)
    hashes={str(p):sha256(p) for p in [invpath,*paths]};arms={a['arm_id']:a for a in inv['treatment_arms']};rows=[]
    for original in raw:
        if original.get('arm_id') not in arms:continue
        row=copy.deepcopy(original);row['replay_original_record']=copy.deepcopy(original)
        row.update(input_mode='replay_observations',replay_origin_run=str(folder),replay_observation_sha256=digest(original),replay_artifact_hashes=hashes)
        row.setdefault('arm_observation_id',paper['paper_id']+':replay:'+digest(original)[:20])
        default_row(row,paper['paper_id']);row['source_pdf_sha256']=paper['pdf_sha256']
        # Scope is re-evaluated under this iteration; the old decision remains above.
        for k in ('target_outcome_eligible','target_crop_eligible','scope_exclusion_rule'):row.pop(k,None)
        normalize_row(row,arms[row['arm_id']]);refresh_evidence(row,bundle);rows.append(row)
    return copy.deepcopy(inv),rows,{'status':'replayed' if rows else 'inventory_only','rows':len(rows),'replay_origin_run':str(folder),'artifact_hashes':hashes}
