"""Hash-verified ingestion of three archived figure schemas; no digitization."""
import copy,re
from pathlib import Path
from collections import Counter
from .util import read,sha256,digest
from .checks import number
from .outcomes import canonical_outcome
from .canonical import parse_depth,normalize_row
from .ocr_interpreter import resolve_arm,screening_inventory
from .replay_ingest import default_row
from .rescope_article import norm,label_states

WEATHER=re.compile(r'\brainfall\b|\bprecipitation\b|air temperature|meteorolog|weather|solar radiation|relative humidity|wind speed',re.I)
MODEL=re.compile(r'\bfitted\b|\bmodelled\b|\bmodeled\b|\bsimulated\b|\bregression curve\b|\bmodel prediction\b',re.I)

def scalar_text(value):
    if isinstance(value,str):return value
    if isinstance(value,list) and len(value)==1 and isinstance(value[0],str):return value[0]
    return ''

def iter_points(data):
    prefix='/data' if isinstance(data.get('data'),dict) else '';body=data.get('data',data)
    for pi,panel in enumerate(body.get('panels',[])):
        for si,series in enumerate(panel.get('series',[])):
            for qi,point in enumerate(series.get('points',[])):
                yield panel,series,point,f'{prefix}/panels/{pi}/series/{si}/points/{qi}'

def ingest(paper,bundle,inventory,tier='explicit_mean'):
    inv=copy.deepcopy(inventory) if inventory else screening_inventory(paper,bundle);rows=[];logs=[]
    if tier=='none':return inv,rows,{'status':'disabled','figures':[],'counts':{}}
    indexed=paper['identity']['figures'];counts=Counter()
    for entry in indexed:
        for f in entry['figures']:
            path=Path(f['source_result_path']);actual=sha256(path)
            if actual!=f['sha256']:raise ValueError('Figure result SHA256 mismatch: '+str(path))
            data=read(path);log={'path':str(path),'sha256':actual,'verified_against_index':True,'source_branch':entry['source_branch'],
                                 'category':entry.get('category'),'figure_key':f['figure_key'],'points':[]};logs.append(log)
            for panel,series,point,locator in iter_points(data):
                label=scalar_text(series.get('label',series.get('legend_label_as_printed','')))
                outcome=scalar_text(panel.get('outcome',panel.get('outcome_variable_as_printed','')))
                unit=scalar_text(point.get('unit') or panel.get('unit',panel.get('y_unit_as_printed')) or series.get('unit'))
                statistic=norm(point.get('statistic',series.get('statistic','')))
                value=point.get('value',point.get('y_value'))
                error=point.get('error_type',series.get('error_type'))
                semantic=' '.join(str(x or '') for x in (outcome,label,series.get('treatment_note'),point.get('value_method'),point.get('y_value_method')))
                status='admitted'
                if WEATHER.search(outcome) and not re.search('use efficiency|productivity',outcome,re.I):status='WEATHER_CONTEXT_ONLY'
                elif MODEL.search(semantic):status='FITTED_OR_MODELLED_CURVE'
                elif statistic!='mean':status='legacy_central' if not statistic else 'mean_unconfirmed'
                if status in ('legacy_central','mean_unconfirmed') and tier=='legacy_central':status='admitted_opt_in_unconfirmed'
                if status.startswith('admitted') and (not label or not unit or not outcome or error is None):status='incomplete_binding'
                unreadable=not number(value)
                if status.startswith('admitted') and unreadable:status='unreadable'
                point_log={'locator':locator,'status':status,'series_label':label,'outcome':outcome,'statistic':statistic};log['points'].append(point_log);counts[status]+=1
                if status not in ('admitted','admitted_opt_in_unconfirmed','unreadable'):continue
                panel_label=scalar_text(panel.get('panel_label',''))
                arm=resolve_arm(label,inv,' '.join(str(point.get(k) or '') for k in ('crop_system','crop','site'))+' '+panel_label)
                if arm is None:arm=resolve_arm(panel_label+' '+label,inv)
                if arm is None and inv.get('design_unverified'):
                    state=label_states(label)['tillage']
                    if state:
                        arm={'arm_id':'figure_arm:'+digest(label)[:18],'experiment_id':inv['experiments'][0]['experiment_id'],
                             'arm_label_reported':label,'metadata':{'tillage_category':state,'residue_management':'unclear','rotation_temporal':'unclear'},
                             'arm_estimand_type':'factorial_cell','reference_plot':False,'independent_n':None,'n_unit':'unclear','design_unverified':True}
                        if not any(a['arm_id']==arm['arm_id'] for a in inv['treatment_arms']):inv['treatment_arms'].append(arm)
                if arm is None:
                    point_log['status']='unresolved_arm';counts[status]-=1;counts['unresolved_arm']+=1;continue
                mapped=canonical_outcome(outcome,point.get('measurement_basis',''))
                rid=paper['paper_id']+':figure:'+digest([actual,locator])[:24]
                row=default_row({'arm_observation_id':rid,'cell_id':rid,'arm_id':arm['arm_id'],'experiment_id':arm['experiment_id'],
                    **mapped,'mean_value':value if number(value) else None,'unit_reported':str(unit),
                    'uncertainty_type':error if error in ('SD','SE','SEM') else 'not_reported' if error in ('not_reported','none_shown','none') else 'unclear',
                    'uncertainty_value':point.get('error_value') if number(point.get('error_value')) and error in ('SD','SE','SEM') else None},paper['paper_id'])
                depth=parse_depth(point.get('depth',''));row.update(depth)
                tp=point.get('timepoint') or point.get('date') or ''
                year=str(point.get('year') or '')
                if not year:
                    years=set(re.findall(r'\b(?:19|20)\d{2}\b',str(tp)))
                    if len(years)==1:year=next(iter(years))
                exp=next(e for e in inv['experiments'] if e['experiment_id']==arm['experiment_id'])
                crop=point.get('crop') or ''
                if not crop and len(exp.get('crop_sequence',[]))==1:crop=exp['crop_sequence'][0]
                flags=['R12']
                if status=='admitted_opt_in_unconfirmed':flags+=['R17'];row['target_outcome_eligible']=False;row['scope_exclusion_rule']='UNCONFIRMED_MEAN_OPT_IN_REVIEW'
                if unreadable:flags+=['H02'];row['target_outcome_eligible']=False;row['scope_exclusion_rule']='UNREADABLE_FIGURE_POINT'
                row.update(input_mode='figure_'+tier,extraction_method='archived_digitized_figure',source_pdf_sha256=paper['pdf_sha256'],
                    source_artifact=str(path),source_artifact_sha256=actual,source_point_locator=locator,source_point_raw=copy.deepcopy(point),
                    source_series_raw={k:v for k,v in series.items() if k!='points'},source_panel_raw={k:v for k,v in panel.items() if k!='series'},
                    value_raw=value,visual_locator=str(path)+'#'+locator,cell_binding_checked=True,core_evidence_located=True,source_evidence_located=True,
                    data_location_type='figure',table_figure_id=data.get('figure_key',f['figure_key']),source_id=f['figure_key'],source_panel_id=panel_label,
                    source_panel_pairing_key=panel_label,figure_statistic=statistic,figure_tier=tier,flag_codes=flags,
                    measurement_year=year,timepoint_within_year=str(tp),timepoint_scope='date' if tp else 'seasonal_aggregate',
                    crop_name=crop,season_label=str(point.get('season') or ''),site_id=str(point.get('site') or ''),
                    mean_status='read' if number(value) else 'unreadable',n_as_stated=point.get('n_as_stated'),
                    provenance=[{'source_id':f['figure_key'],'source_pdf_sha256':paper['pdf_sha256'],'source_artifact':str(path),'artifact_sha256':actual,
                                 'json_pointer':locator,'quote':'','location':locator,'quote_match':False}],
                    design_unverified=bool(inv.get('design_unverified')))
                if label_states(panel_label)['tillage'] and not label_states(label)['tillage']:row['single_tillage_sibling_panel']=True
                # Preserve additional explicitly reported strata; no cross-factor joins.
                row['stratum_dimensions']={k:point[k] for k in ('crop_system','n_rate','irrigation','amendment','residue','aggregate_size_mm') if point.get(k) is not None}
                if 'crop_system' in row['stratum_dimensions']:row['stratum_dimensions']['cropping_system']=row['stratum_dimensions'].pop('crop_system')
                if panel_label and not row.get('single_tillage_sibling_panel'):row['stratum_dimensions']['figure_panel']=panel_label
                normalize_row(row,arm);rows.append(row)
    return inv,rows,{'status':'available' if indexed else 'not_indexed','figures':logs,'counts':dict(counts),'emitted_rows':len(rows)}
