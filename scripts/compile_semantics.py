"""Expand source-reviewed semantic mappings into canonical tables locally.

The model supplies meanings and explicit source cell selections, not 740 repeated
CSV rows or code. No paper ID, table coordinates, values or gold answers are built
into this compiler. Strict full validation remains a separate, unchanged gate.
"""
from __future__ import annotations
from pathlib import Path
import argparse,csv,json,re,hashlib,itertools,collections,copy
from decimal import Decimal,InvalidOperation
from datetime import datetime,timezone
from evidence_contract import RELEASE_VERSION
from source_uncertainty import POLICY as UNCERTAINTY_POLICY, binding_for, read_binding
from external_table_sources import load_packet, validate_evidence as external_evidence
PACKAGE=Path(__file__).resolve().parents[1]
NUM=re.compile(r'^([+\-−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?)([a-zA-Z*†]*)$')
CORE=('papers','experiments','treatment_arms','comparisons','arm_observations')
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def text(v):return '' if v is None else str(v)
def header(name):
    f=PACKAGE/('codebook' if name in CORE else 'templates')/(name+'.csv')
    with f.open(encoding='utf-8-sig',newline='') as h:return next(csv.reader(h))
def normalize(s):return re.sub(r'\s+','',s).replace('−','-').replace('–','-').replace('ﬁ','fi').replace('ﬂ','fl')

def candidate_comparisons(pid,experiments,arm_ids,arm_factors):
    """Generate review candidates from explicitly labelled CA factors only.

    Matching is a local identity operation, not evidence of balanced cointerventions
    or a declaration of eligible effect sizes. Fertilizer-only pairs are excluded.
    """
    rows=[]
    for expkey,exp in experiments.items():
        for f in exp['factors']:
            levels=f['levels'];pair=None;component=None
            ct=[l for l in levels if l.get('fields',{}).get('tillage_category')=='CT']
            nt=[l for l in levels if l.get('fields',{}).get('tillage_category')=='NT']
            if len(ct)==len(nt)==1:pair=(nt[0]['code'],ct[0]['code']);component='tillage'
            removed=[l for l in levels if l.get('fields',{}).get('residue_management')=='removed']
            retained=[l for l in levels if l.get('fields',{}).get('residue_management') in ('retained_surface','incorporated') or
                      l.get('fields',{}).get('residue_management')=='mixed' and re.search(r'\bretained\b',l.get('label',''),re.I)]
            if len(removed)==len(retained)==1:pair=(retained[0]['code'],removed[0]['code']);component='residue'
            if not pair:continue
            for a in arm_ids[expkey]:
                if arm_factors[a][f['name']]!=pair[0]:continue
                wanted={**arm_factors[a],f['name']:pair[1]}
                matches=[b for b in arm_ids[expkey] if arm_factors[b]==wanted]
                if len(matches)!=1:raise ValueError('Ambiguous factor-matched candidate')
                rows.append(dict(comparison_id=f'{pid}_C{len(rows)+1:03d}',paper_id=pid,experiment_id=exp['id'],treatment_arm_id=a,control_arm_id=matches[0],
                    contrast_type='reported_management_contrast',components_changed=component,cointerventions_balanced='unclear',comparator_eligible='unclear',
                    multiarm_set_id=exp['id']+'_candidate_factorial',comparison_notes='Unreviewed candidate from explicitly source-labelled factor levels at fixed remaining factors. No effect calculated; management balance and eligibility are not certified.'))
    control_counts=collections.Counter(r['control_arm_id'] for r in rows)
    for r in rows:
        if control_counts[r['control_arm_id']]>1:r['shared_control_id']=r['experiment_id']+'_shared_'+r['control_arm_id']
    return rows

def materialize(paper,plan_path,output):
    paper=Path(paper).resolve();output=Path(output).resolve();plan=load(plan_path)
    if output.exists():raise FileExistsError('Use a fresh materialization directory')
    packet=load_packet(paper,plan)
    if plan.get('packet_sha256')!=digest(paper/'semantic_input/source_lines.json'):raise ValueError('Source packet fingerprint mismatch')
    if digest(packet['pdf'])!=packet['pdf_sha256']:raise ValueError('Original PDF changed')
    pid=load(paper/'task_paths.json')['paper_id'];who='codex_semantic_extraction'
    if plan.get('paper_id')!=pid:raise ValueError('Paper ID mismatch')
    policy=plan.get('uncertainty_policy')
    if not policy and any('sd and se are not reported' in json.dumps(x,ensure_ascii=False).lower() for x in plan.get('source_limitations',[])):
        policy='not_reported_source_declared' # compatibility with the metered first semantic plan
    if policy not in ('not_reported_source_declared',UNCERTAINTY_POLICY):
        raise ValueError('Declare source absence of SD/SE or opt in to source_linked_sd_se with explicit source-cell bindings')
    if plan.get('figure_pages'):
        raise ValueError('Figures require the existing verified digitization route; cannot silently replace them with text cells')
    if sorted(plan.get('viewed_pages',[]))!=list(range(1,packet['pages']+1)):
        raise ValueError('Every PDF page requires an explicit visual review declaration')
    tables={n:[] for n in CORE}
    for n in ('arm_scopes','observation_evidence','observation_result_types','source_inventory','source_result_ledger','metadata_evidence','visual_page_review'):
        tables[n]=[]
    headers={n:header(n) for n in tables};seen_cells=set();metadata_keys=set();raw_facts=[]
    uncertainty_cells=set();uncertainty_bindings=[];numeric_formats=[];pending_table_cells=[];semantic_identities=[]
    def fields(name,d):
        bad=set(d)-set(headers[name])
        if bad:raise ValueError(f'Unknown {name} fields: {sorted(bad)}')
        if name=='arm_observations' and set(d)&{'mean_value','value_raw','n','uncertainty_value','sd_derived','arm_id','arm_observation_id','paper_id','experiment_id','source_pdf_page'}:
            raise ValueError('Source values, independent n, uncertainty and IDs cannot be overridden in fields')
        return {k:text(v) for k,v in d.items()}
    def image(page):
        p=paper/f'source/pages/page_{int(page):04d}.png'
        if not p.exists():raise ValueError('Missing source page image')
        return f'source/pages/page_{int(page):04d}.png'
    def check_evidence(e):
        page=int(e['page']);image(page)
        if not e.get('quote') or not e.get('locator'):raise ValueError('Evidence quote and locator required')
        from v32_body_sources import validate_union
        if validate_union(e):
            for fragment in e['evidence_set']:check_evidence(fragment)
            return page
        if external_evidence(paper,e,packet):return page
        from v32_body_sources import validate as validate_body_evidence
        if validate_body_evidence(paper,e):return page
        if e.get('exact_quote',False):
            txt=(paper/f'source/text/page_{page:04d}.txt').read_text(encoding='utf-8-sig')
            if normalize(e['quote']) not in normalize(txt):
                from v32_source_evidence import exact_quote_in_v32_pdf
                if not exact_quote_in_v32_pdf(paper,page,e['quote']):
                    raise ValueError('Exact source quote not found on claimed page: '+str(page)+' '+e['quote'][:160])
        return page
    def add_meta(table,rid,row,evidences):
        for e in evidences:
            page=check_evidence(e)
            for key in e.get('fields',[]):
                if key not in row or row[key]=='':continue
                mk=(table,rid,key)
                if mk in metadata_keys:continue
                metadata_keys.add(mk)
                tables['metadata_evidence'].append(dict(table=table,record_id=rid,field=key,reported_value=e['quote'],normalized_value=row[key],
                   definition=e.get('interpretation','Explicit source context; original unit and depth retained.'),source_pdf_page=page,
                   source_locator=e['locator'],evidence_image=image(page),review_status='reviewed',reviewer=who))
    paperrow={'peer_reviewed':'unclear',**fields('papers',plan['paper']['fields'])};paperrow['paper_id']=pid
    paperrow.update(source_pdf_sha256=packet['pdf_sha256'],full_text_file=packet['pdf'],extractor_id=who,
        extraction_date=datetime.now(timezone.utc).date().isoformat(),extraction_completeness='incomplete',human_verification_status='not_requested')
    tables['papers'].append(paperrow);add_meta('papers',pid,paperrow,plan['paper'].get('evidence',[]))
    experiments={};arms={};arm_factors={};scope_cache={};source_cache={};sample_keys=set(plan.get('samples',{}))
    for idx,exp in enumerate(plan['experiments'],1):
        key=exp['key'];eid=f'{pid}_E{idx:02d}';exp=copy.deepcopy(exp);exp['id']=eid
        if key in experiments:raise ValueError('Duplicate experiment key')
        erow={'site_id':eid+'_SITE','irrigation_regime':'unclear','repeated_measurement':'unclear',**fields('experiments',exp['fields'])};erow.update(experiment_id=eid,paper_id=pid)
        tables['experiments'].append(erow);experiments[key]=exp;arms[key]=[]
        add_meta('experiments',eid,erow,exp.get('evidence',[]))
        factors=exp['factors'];names=[f['name'] for f in factors]
        if len(set(names))!=len(names):raise ValueError('Duplicate factor names')
        for f in factors:
            codes=[l['code'] for l in f['levels']]
            if len(codes)!=len(set(codes)):raise ValueError('Duplicate factor level')
        for combo in itertools.product(*(f['levels'] for f in factors)):
            aid=f'{eid}_A{len(arms[key])+1:02d}'
            ar={'arm_role_default':'either','arm_ca_status_provisional':'unclear','classification_confidence':'low_confidence',
                'cover_crop_present':'unclear','fallow_present':'unclear','is_default_control':'0',**fields('treatment_arms',exp.get('arm_defaults',{}))};evidence=list(exp.get('arm_evidence',[]))
            for level in combo:
                ar.update(fields('treatment_arms',level.get('fields',{})));evidence.extend(level.get('evidence',[]))
                if level.get('fields',{}).get('tillage_category') and not ar.get('tillage_name_reported'):
                    ar['tillage_name_reported']=level.get('label','')
            ar.update(arm_id=aid,paper_id=pid,experiment_id=eid,arm_label_reported=' + '.join(l.get('label',l['code']) for l in combo))
            tables['treatment_arms'].append(ar);arms[key].append(aid);arm_factors[aid]=dict(zip(names,(l['code'] for l in combo)))
            add_meta('treatment_arms',aid,ar,evidence)
        if exp.get('independent_n'):
            check_evidence(exp['n_evidence'])
            if not str(exp['independent_n']).isdigit() or int(exp['independent_n'])<1:raise ValueError('Independent n must be a positive integer')
    def members(exp,selector,domain):
        factors={f['name']:{l['code'] for l in f['levels']} for f in experiments[exp]['factors']}
        for k,v in {**domain,**selector}.items():
            values=v if isinstance(v,list) else [v]
            if k not in factors or not set(values)<=factors[k]:raise ValueError(f'Unknown factor selection {k}={v}')
        selected=[]
        for aid in arms[exp]:
            if all(arm_factors[aid][k] in (v if isinstance(v,list) else [v]) for k,v in domain.items()) and all(arm_factors[aid][k] in (v if isinstance(v,list) else [v]) for k,v in selector.items()):selected.append(aid)
        if not selected:raise ValueError('Empty treatment scope')
        return selected
    def scope(exp,selector,domain,page,loc,typ='mean',definition=''):
        mem=members(exp,selector,domain)
        if len(mem)==1 and typ!='relative_contrast':return mem[0],'arm_mean',mem
        cache=(exp,tuple(mem),typ,definition if typ=='relative_contrast' or plan.get('v32_semantic_compilation') else '')
        if cache in scope_cache:return scope_cache[cache],('reported_contrast' if typ=='relative_contrast' else 'marginal_mean'),mem
        sid=f'{pid}_S{len(scope_cache)+1:03d}';scope_cache[cache]=sid
        level='reported_contrast' if typ=='relative_contrast' else 'marginal_mean'
        averaged=[f['name'] for f in experiments[exp]['factors'] if f['name'] not in selector or isinstance(selector[f['name']],list)]
        if plan.get('v32_semantic_compilation') and typ=='relative_contrast':averaged=[]
        tables['arm_scopes'].append(dict(scope_id=sid,paper_id=pid,experiment_id=experiments[exp]['id'],scope_type=level,
            scope_label=definition or json.dumps(selector,ensure_ascii=False),member_arm_ids=json.dumps(mem),averaged_over_factors=json.dumps(averaged),statistic_level=level,
            source_definition=definition or f'Explicit source selector {selector}; eligible levels {domain or "all stated levels"}; no weighting inferred.',
            source_pdf_page=page,source_locator=loc,evidence_image=image(page),dependency_group_id=experiments[exp]['id']+'_plots',review_status='reviewed',reviewer=who))
        return sid,level,mem
    def source(page,table,kind):
        key=(page,table,kind)
        if key in source_cache:return source_cache[key]
        sid=f'{pid}_SRC{len(source_cache)+1:03d}';source_cache[key]=sid
        tables['source_inventory'].append(dict(source_id=sid,paper_id=pid,source_pdf_page=page,table_figure_id=table,source_kind=kind,
            outcome_family='multiple',in_scope='yes',review_status='reviewed',coverage_status='partial',expected_observation_count='0',
            arm_observation_ids='',evidence_image=image(page),notes='Semantic source mapping reviewed by extractor; independent/full-source review still pending.'))
        return sid
    def emit(outcome,exp,selector,domain,field_overrides,contexts,page,loc,raw,kind,table,typ='mean',definition='',denominator='',evidences=(),source_cell=None,uncertainty=None,number_format=None,approximate='no'):
        od=plan['outcomes'][outcome];base=fields('arm_observations',od['fields']);evs=list(od.get('evidence',[]));sample=od.get('sample')
        if sample:
            if sample not in sample_keys:raise ValueError('Missing shared sample context '+sample)
            sd=plan['samples'][sample];base.update(fields('arm_observations',sd['fields']));evs+=sd.get('evidence',[])
        for ck in contexts:
            ctx=plan['contexts'][ck];base.update(fields('arm_observations',ctx['fields']));evs+=ctx.get('evidence',[])
        base.update(fields('arm_observations',field_overrides));evs+=list(evidences)
        if not base.get('unit_reported') or not base.get('outcome_name_reported') or not base.get('outcome_metric'):
            raise ValueError('Outcome unit, reported definition and metric required: '+loc)
        if number_format:
            if not source_cell or source_cell.get('origin')!='external_table':raise ValueError('OCR syntax only applies to accepted table cells')
            from v32_ocr_numbers import validate_format
            validate_format(number_format,check_evidence)
        error=read_binding(packet,policy,uncertainty,source_cell,base['unit_reported'],check_evidence,number_format)
        has_error=error is not None and error['mode']!='not_reported'
        if has_error:
            if typ!='mean':raise ValueError('SD/SE bindings currently support reported means only')
            if base.get('uncertainty_type') not in (None,'','none',error['type']):
                raise ValueError('Conflicting uncertainty types in fields and source binding')
            value,suffix=error['mean_value'],error['mean_annotation']
            if error['mode']=='separate_cell':
                error_key=(error['uncertainty_source']['line'],error['uncertainty_source']['index'])
                if error_key in seen_cells or error_key in uncertainty_cells:
                    raise ValueError('Uncertainty cell reused or also mapped as a mean: '+str(error_key))
                uncertainty_cells.add(error_key)
        else:
            if error and base.get('uncertainty_type') not in (None,'','none'):
                raise ValueError('not_reported declaration conflicts with an uncertainty type')
            if source_cell and source_cell.get('origin')=='external_table':
                from numeric_contract import parse_printed_number
                if number_format:
                    from v32_ocr_numbers import parse as parse_ocr
                    parsed=parse_ocr(raw,base['unit_reported'],number_format)
                else:parsed=parse_printed_number(raw,base['unit_reported'])
                if parsed['status']!='parsed' or parsed['approximate'] or parsed['uncertainty'] is not None or (parsed['percent'] and base['unit_reported']!='%'):
                    raise ValueError('External mean needs an unambiguous number and explicit SD/SE binding when reported; use native fallback for unsupported notation: '+loc)
                value=str(parsed['mean']);suffix=parsed['mean_annotation']
            elif kind=='text':
                from numeric_contract import parse_printed_number
                parsed=parse_printed_number(raw,base['unit_reported'])
                if (parsed['status']!='parsed' or parsed['approximate'] or parsed['uncertainty'] is not None or
                        (parsed['percent'] and base['unit_reported']!='%')):
                    raise ValueError(f'Unsupported printed text result: {loc}: {raw}')
                value=str(parsed['mean']);suffix=parsed['mean_annotation']
            else:
                match=NUM.fullmatch(str(raw).replace('−','-'))
                if not match:raise ValueError(f'Not a numeric outcome {loc}: {raw}; ns/LSD/blank must use statistics/pending')
                value=match.group(1);suffix=match.group(2)
        if base.get('unit_conversion_factor') not in (None,'','1'):raise ValueError('This route preserves printed units; conversions require separate explicit evidence')
        sid,level,mem=scope(exp,selector,domain,page,loc,typ,definition)
        oid=f'{pid}_O{len(tables["arm_observations"])+1:04d}';rid=f'{pid}_R{len(tables["source_result_ledger"])+1:04d}'
        semantic={}
        if plan.get('v32_semantic_compilation'):
            from v32_record_semantics import resolve
            semantic=resolve(plan,outcome,table,source_cell,contexts,base,check_evidence,typ)
        independent_n=experiments[exp].get('independent_n') if len(mem)==1 and typ=='mean' else None
        if semantic.get('n_policy')=='withhold':independent_n=None
        if semantic.get('statistic_level'):
            # Preserve the existing treatment-scope dimension and contrast
            # identity. Temporal aggregation is separately retained below.
            if len(mem)==1 and typ=='mean':level=semantic['statistic_level']
            if semantic['statistic_level'] in ('pooled_across_years','marginal_mean'):independent_n=None
        if approximate not in ('yes','no'):raise ValueError('Approximation flag must be yes/no')
        if plan.get('v32_semantic_compilation'):
            semantic=copy.deepcopy(semantic)
            if not independent_n:semantic['n_policy']='withhold'
            semantic_identities.append({'arm_observation_id':oid,'source_semantics':semantic,'treatment_statistic_level':level,'source_cell':source_cell,'source_locator':loc,
                'pairing_dimensions':{'sample_key':sample or '', 'measurement_method':base.get('measurement_method',''), 'depth_basis':base.get('depth_basis','')}})
        # No SD/SE or n is guessed from significance, subsamples or aggregate members.
        defaults=dict(outcome_domain='',higher_is_beneficial='context_dependent',direction_multiplier='',unit_standard=base['unit_reported'],unit_conversion_factor='1',
             uncertainty_type='none',n=text(independent_n),depth_basis=('' if plan.get('v32_semantic_compilation') and sample and str(base.get('outcome_domain','')).startswith('soil') else 'not_applicable'),data_quality_code='Q1',missing_reason='',outlier_flag='no',
             extraction_source_format='original_pdf',parse_status='parsed_ok',human_verification_status='not_requested')
        defaults.update(base);base=defaults
        if plan.get('v32_semantic_compilation') and source_cell and source_cell.get('origin')=='external_table':
            base['extraction_source_format']='converted_markdown'
        if typ=='relative_contrast':
            base.update(outcome_id='',outcome_name_standard='',outcome_metric='ratio',n='',unit_standard=base['unit_reported'])
            if plan.get('v32_semantic_compilation'):
                base['higher_is_beneficial']=field_overrides.get('higher_is_beneficial','context_dependent')
                base['direction_multiplier']=field_overrides.get('direction_multiplier','')
        if typ=='composition_ratio':base['outcome_metric']='ratio'
        if independent_n:base['n']=str(independent_n)
        for k in ('uncertainty_value','sd_derived'):
            if base.get(k):raise ValueError('Uncertainty requires a source-linked uncertainty route, not this mean-only compiler')
        if has_error:
            base.update(uncertainty_type=error['type'],uncertainty_value=error['value'])
        if base.get('soil_depth_top_cm','')!='' or base.get('soil_depth_bottom_cm','')!='':
            try:top,bottom=Decimal(base['soil_depth_top_cm']),Decimal(base['soil_depth_bottom_cm'])
            except (KeyError,InvalidOperation) as e:raise ValueError('Incomplete numeric sample depth') from e
            if not top.is_finite() or not bottom.is_finite() or top<0 or bottom<=top:raise ValueError('Invalid sample depth')
            if not plan.get('v32_semantic_compilation') or not base.get('depth_basis') or base['depth_basis']=='not_applicable':
                base['depth_basis']='fixed_depth'
        eid=experiments[exp]['id'];event=eid+'_'+str(base.get('measurement_year') or 'time_unresolved')+'_'+str(sample or outcome)
        if plan.get('v32_semantic_compilation'):
            times={k:base[k] for k in ('measurement_year','measurement_start_date','measurement_end_date','timepoint_within_year','season_label') if base.get(k)}
            if semantic.get('time_basis'):times['source_time_basis']=semantic['time_basis']
            if times:event=eid+'_T'+hashlib.sha256(json.dumps(times,sort_keys=True).encode()).hexdigest()[:12]+'_'+str(sample or outcome)
        base.update(arm_observation_id=oid,paper_id=pid,experiment_id=eid,arm_id=sid,mean_value=value,value_raw=raw,
            significance_letter=suffix if suffix and suffix.isalpha() else '',data_location_type=kind,source_pdf_page=str(page),table_figure_id=table,
            source_row_or_text=loc,row_context=base.get('row_context') or base['outcome_name_reported'],column_context=base.get('column_context') or json.dumps(selector),
            extraction_method='direct_table' if kind=='table' else 'direct_text',sampling_event_id=event,effect_cluster_id=eid+'_plots')
        tables['arm_observations'].append(base)
        if number_format:
            numeric_formats.append({'arm_observation_id':oid,'packet_sha256':plan['packet_sha256'],
                'package_sha256':plan['external_table_package_sha256'],'line':source_cell['line'],'index':source_cell['index'],
                'raw':raw,'unit':base['unit_reported'],'format':copy.deepcopy(number_format)})
        if error:
            uncertainty_bindings.append({'arm_observation_id':oid,'source_packet_sha256':plan['packet_sha256'],
                                        'table_figure_id':table,'treatment_scope_id':sid,**error})
            if packet.get('external_sources'):
                uncertainty_bindings[-1]['external_table_package_sha256']=packet['external_sources']['package_sha256']
            evidence=copy.deepcopy(error['evidence']);evidence['fields']=['uncertainty_type'];evs.append(evidence)
            if has_error:
                ec=error['uncertainty_source']
                evs.append({'page':ec['page'],'locator':f'{table}; {ec["line"]} c{ec["index"]}; bbox={ec["bbox"]}',
                    'quote':ec['raw'],'fields':['uncertainty_value'],
                    'interpretation':'Original SD/SE from frozen source cell; type from separately cited header/footnote; no conversion.'})
        if independent_n:
            e=copy.deepcopy(experiments[exp]['n_evidence']);e['fields']=['n'];evs.append(e)
        # Explicit table headers/row context and shared method citations expand locally.
        evs.append({'page':page,'locator':loc,'quote':loc,'fields':[k for k in ('crop_name','measurement_year','measurement_start_date','measurement_end_date','soil_depth_top_cm','soil_depth_bottom_cm') if base.get(k)],'interpretation':'Explicit mapped table/header or narrative context; source conflicts remain in limitations.'})
        if plan.get('v32_semantic_compilation') and typ=='relative_contrast':
            evs=copy.deepcopy(evs)
            # Outcome definitions describe absolute measures. A text contrast's
            # own source must support its percentage and ratio identity.
            changed={'unit_reported','unit_standard','outcome_metric','outcome_id','outcome_name_standard'}
            for ev in evs:ev['fields']=[k for k in ev.get('fields',[]) if k not in changed]
            for original in evidences:
                proof=copy.deepcopy(original);proof['fields']=[k for k in changed if base.get(k)]
                evs.append(proof)
        add_meta('arm_observations',oid,base,evs)
        definition=definition or base['outcome_name_reported'];denominator=denominator or ('total dry soil mass' if typ=='composition_ratio' else 'not_applicable: reported treatment mean')
        denominator=semantic.get('denominator') or denominator
        if plan.get('v32_semantic_compilation') and typ=='mean' and od.get('formula',{}).get('denominator'):
            denominator='metric denominator: '+od['formula']['denominator']+'; treatment-comparison denominator: not_applicable; see outcome_formula_evidence'
        defid=pid+'_'+re.sub('[^a-z0-9]+','_',outcome.lower()).strip('_')+('_contrast_'+hashlib.sha256(definition.encode('utf-8')).hexdigest()[:12] if typ=='relative_contrast' else '')
        tables['metadata_evidence'].append(dict(table='arm_observations',record_id=oid,field='definition_id',reported_value=definition,
            normalized_value=defid,definition='Local identifier for the explicit source definition; not an author-reported code.',source_pdf_page=page,
            source_locator=loc,evidence_image=image(page),review_status='reviewed',reviewer=who))
        basis=definition;depth=(base.get('soil_depth_top_cm','')+'–'+base.get('soil_depth_bottom_cm','')) if base.get('depth_basis')=='fixed_depth' else (base.get('depth_basis') or 'unclear' if plan.get('v32_semantic_compilation') else 'not_applicable')
        time_basis=base.get('measurement_year') or 'not reported explicitly; see source limitations'
        if plan.get('v32_semantic_compilation'):
            from v32_record_semantics import time_identity
            time_basis=time_identity(base,semantic,time_basis)
        tables['observation_evidence'].append(dict(arm_observation_id=oid,paper_id=pid,source_kind=kind,source_locator=loc,evidence_image=image(page),
            review_status='reviewed',reviewer=who,value_scale='reported',uncertainty_scale='reported' if has_error else 'none',uncertainty_unit=error['unit'] if has_error else '',n_basis='independent_experimental_units' if independent_n else 'not_reported',
            statistic_level=level,definition_id=defid,measurement_basis=basis,study_setting=od.get('study_setting','field_sampled_lab_analyzed'),study_family_id=eid,sampling_event_id=event,dependency_group_id=eid+'_plots',cross_source_checked='no'))
        tables['observation_result_types'].append(dict(arm_observation_id=oid,result_type=typ,approximate=approximate,denominator=denominator,definition=definition,source_locator=loc,evidence_image=image(page),review_status='reviewed',reviewer=who))
        sourceid=source(page,table,kind)
        tables['source_result_ledger'].append(dict(result_id=rid,source_id=sourceid,paper_id=pid,source_locator=loc,evidence_image=image(page),value_raw=raw,value_reported=value,
            unit_reported=base['unit_reported'],result_type=typ,approximate=approximate,denominator=denominator,definition_id=defid,measurement_basis=basis,measurement_method=base.get('measurement_method',''),
            treatment_scope_id=sid,time_basis=time_basis,depth_basis=depth,statistic_level=level,disposition='core',arm_observation_id=oid,review_status='reviewed',reviewer=who))
        raw_facts.append({'observation_id':oid,'source_cell':source_cell,'page':page,'locator':loc,'outcome':outcome,'sample':sample,'selector':selector,'domain':domain,'raw_value':raw,'independent_n':independent_n})
    source_providers={}
    for group in plan['table_groups']:
        for row in group['rows']:
            line=packet['rows'][row['line']];page=line['page'];table=group['table']
            provider=line.get('origin','native_pdf')
            previous=source_providers.setdefault((page,table),provider)
            if previous!=provider:raise ValueError('Use one source provider per table/page; native fallback must not duplicate external results')
            for col in group['columns']:
                idx=int(col['index']);cellkey=(row['line'],idx)
                if cellkey in seen_cells or cellkey in uncertainty_cells:raise ValueError('Source cell mapped more than once or already used as uncertainty: '+str(cellkey))
                if idx<0 or idx>=len(line['cells']):raise ValueError('Source cell index out of range: '+str(cellkey))
                seen_cells.add(cellkey);cell=line['cells'][idx]
                if cell.get('origin')=='external_table' and cell.get('slot_status')!='anchor':
                    raise ValueError('Covered/missing external cell cannot supply a numeric observation')
                pending_spec=next((s for s in (col,row,group) if s.get('interpretation_resolved') is False),None)
                if plan.get('v32_semantic_compilation') and pending_spec is not None:
                    if not pending_spec.get('pending_reason'):raise ValueError('Unresolved table mapping needs a concrete reason')
                    proof=pending_spec.get('evidence',group.get('evidence',[]));proof=proof if isinstance(proof,list) else [proof]
                    if not proof:raise ValueError('Unresolved table mapping needs source evidence')
                    for e in proof:check_evidence(e)
                    pending_table_cells.append({'table':table,'line':row['line'],'index':idx,'cell':cell,'page':page,
                        'pending_reason':pending_spec['pending_reason'],'group':group,'row':row,'column':col,'numeric_value_discarded':False})
                    continue
                outcome=col.get('outcome',row.get('outcome',group.get('outcome')))
                if outcome not in plan['outcomes']:raise ValueError('Unknown outcome key '+str(outcome))
                selector={**group.get('selector',{}),**row.get('selector',{}),**col.get('selector',{})}
                overrides={**group.get('fields',{}),**row.get('fields',{}),**col.get('fields',{})}
                ctx=group.get('contexts',[])+row.get('contexts',[])+col.get('contexts',[])
                loc=f'{table}; {row["line"]} c{idx}; {line["text"]}; bbox={cell["bbox"]}'
                if cell.get('origin')=='external_table':loc+='; bbox_scope=table_region_not_cell'
                emit(outcome,group['experiment'],selector,group.get('domain',{}),overrides,ctx,page,loc,cell['raw'],'table',table,
                     col.get('result_type',row.get('result_type',group.get('result_type','mean'))),evidences=group.get('evidence',[]),source_cell={'line':row['line'],'index':idx,**cell},uncertainty=binding_for(group,row,col),number_format=col.get('number_format',row.get('number_format',group.get('number_format'))))
    counts=collections.Counter(r['table_figure_id'] for r in tables['arm_observations'])
    if not isinstance(plan.get('table_expected_counts'),dict):raise ValueError('Source-reviewed expected result counts for each table required')
    if dict(counts)!={k:int(v) for k,v in plan['table_expected_counts'].items() if int(v)!=0}:
        raise ValueError(f'Table result coverage disagrees with source-reviewed counts: actual={dict(counts)} expected={plan["table_expected_counts"]}')
    nonmeans=[];pending=[]
    for item in plan.get('text_results',[]):
        page=check_evidence(item);kind=item['result_type']
        if kind in ('mean','composition_ratio','relative_contrast') and item.get('interpretation_resolved',True):
            emit(item['outcome'],item['experiment'],item.get('selector',{}),item.get('domain',{}),item.get('fields',{}),item.get('contexts',[]),page,
                item['locator']+'; '+item['quote'],text(item['value']),'text',item.get('table','Results text'),kind,item.get('definition',''),item.get('denominator',''),[item],uncertainty=item.get('uncertainty'),approximate=item.get('approximate','no'))
        else:
            # Unknown denominator, ranges and absolute differences are preserved,
            # never promoted to invented treatment means merely to fill a table.
            target=pending if not item.get('interpretation_resolved',True) else nonmeans
            target.append(item)
    for page in plan['viewed_pages']:
        note=('Page text/context reading declared by semantic plan. User-accepted external table transcription/layout reused; no repeated table-image inspection or independent certification claimed.' if packet.get('external_sources') else 'Page-image inspection declared by model; no figure declared; not independent human certification.')
        tables['visual_page_review'].append(dict(paper_id=pid,source_pdf_page=page,evidence_image=image(page),review_status='reviewed',reviewer=who,panel_ids='[]',notes=note))
    for s in tables['source_inventory']:
        ids=[r['arm_observation_id'] for r in tables['source_result_ledger'] if r['source_id']==s['source_id']]
        s.update(expected_observation_count=str(len(ids)),arm_observation_ids=';'.join(ids))
    # Comparison candidates are explicit selectors, never inferred solely from IDs.
    for c in plan.get('comparisons',[]):
        exp=c['experiment'];a=members(exp,c['treatment'],{});b=members(exp,c['control'],{})
        if len(a)!=1 or len(b)!=1 or a==b:raise ValueError('Comparison must select two distinct actual arms')
        row=fields('comparisons',c.get('fields',{}));row.update(comparison_id=f'{pid}_C{len(tables["comparisons"])+1:03d}',paper_id=pid,experiment_id=experiments[exp]['id'],treatment_arm_id=a[0],control_arm_id=b[0])
        tables['comparisons'].append(row)
    if not tables['comparisons']:
        tables['comparisons']=candidate_comparisons(pid,experiments,arms,arm_factors)
    # Assemble first, validate references/headers, then write a fresh output only.
    for name,rows in tables.items():
        for row in rows:
            bad=set(row)-set(headers[name])
            if bad:raise ValueError(f'Compiler schema mismatch {name}: {sorted(bad)}')
    auxiliary=[]
    for lineid in sorted({r['line'] for g in plan['table_groups'] for r in g['rows']}):
        line=packet['rows'][lineid]
        for idx,cell in enumerate(line['cells']):
            if (lineid,idx) not in seen_cells and (lineid,idx) not in uncertainty_cells:
                auxiliary.append({'line':lineid,'cell':idx,'page':line['page'],'raw':cell['raw'],'source_text':line['text'],
                    'disposition':'retained_auxiliary_not_treatment_mean','classification':'factor_or_comparison_statistic_requires_context','bbox':cell['bbox']})
    output.mkdir(parents=True)
    for name,rows in tables.items():
        with (output/(name+'.csv')).open('w',encoding='utf-8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=headers[name],lineterminator='\n');w.writeheader();w.writerows(rows)
    for name,data in [('expanded_source_facts.json',raw_facts),('narrative_nonmean_registry.json',nonmeans),('narrative_pending_registry.json',pending),('auxiliary_table_cells.json',auxiliary),('source_limitations.json',plan.get('source_limitations',[]))]:
        (output/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    if numeric_formats:
        (output/'v32_numeric_formats.json').write_text(json.dumps(numeric_formats,ensure_ascii=False,indent=2),encoding='utf-8')
    from v32_record_semantics import binding_fields
    indexed={r['arm_observation_id']:r for r in tables['arm_observations']}
    for record in semantic_identities:record['binding']=binding_fields(indexed[record['arm_observation_id']])
    for name,records in [('v32_pending_table_cells.json',pending_table_cells),('v32_record_identities.json',semantic_identities)]:
        if records:(output/name).write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf8')
    if plan.get('v32_semantic_compilation'):
        pending_counts=collections.Counter(r['table'] for r in pending_table_cells)
        coverage={table:{'compiled_core_cells':counts.get(table,0),'pending_interpretation_cells':pending_counts.get(table,0),
                        'mapped_target_cells_total':counts.get(table,0)+pending_counts.get(table,0),'source_coverage_certified':False}
                  for table in sorted(set(counts)|set(pending_counts))}
        (output/'v32_table_coverage.json').write_text(json.dumps(coverage,ensure_ascii=False,indent=2),encoding='utf8')
    if policy==UNCERTAINTY_POLICY:
        (output/'uncertainty_source_bindings.json').write_text(json.dumps(uncertainty_bindings,ensure_ascii=False,indent=2),encoding='utf-8')
    if packet.get('external_sources'):
        provenance={'external_table_package_sha256':packet['external_sources']['package_sha256'],
            'acceptance':packet['external_sources']['acceptance'],
            'bindings':[{'observation_id':f['observation_id'],'source_cell':f['source_cell']} for f in raw_facts if f['source_cell'] and f['source_cell'].get('origin')=='external_table'],
            'fallback':packet['external_sources']['fallback'],'repeat_visual_review_performed':False,
            'scientific_semantics_and_grades_approved_by_import':False}
        (output/'external_table_source_bindings.json').write_text(json.dumps(provenance,ensure_ascii=False,indent=2),encoding='utf-8')
    result={'release_version':RELEASE_VERSION,'paper_id':pid,'plan_sha256':digest(plan_path),'source_packet_sha256':digest(paper/'semantic_input/source_lines.json'),
        'row_counts':{k:len(v) for k,v in tables.items()},'table_source_cells':len(seen_cells),'narrative_nonmeans':len(nonmeans),'narrative_pending':len(pending),
        'source_accuracy_verified':False,'analysis_ready':False,'materialization_complete':True,'full_contract_complete':False}
    (output/'materialization.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--paper',type=Path,required=True);p.add_argument('--plan',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    try:result=materialize(a.paper,a.plan,a.output)
    except (ValueError,KeyError,IndexError) as exc:
        print(json.dumps({'materialization_complete':False,'actionable_error':str(exc)},ensure_ascii=False));raise SystemExit(2)
    print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
