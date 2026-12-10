"""Deterministic archived OCR interpretation with table and cell fail-closed gates."""
import copy,re,unicodedata
from collections import Counter
from .ocr_reuse import prepare_table,expand_html,table_guard,dispersion_kind
from .outcomes import canonical_outcome
from .canonical import parse_depth,normalize_row
from .checks import token_present,number
from .comparisons import arm_states
from .rescope_article import norm,label_states,tillage
from .replay_ingest import default_row,refresh_evidence
from .util import sha256,digest,read
from production_extraction.region_text import repair_table_regions

NUM=r'[+−-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
TARGETS={'Yield','SOC','MBC','SWC','CE/SCE/CO2','Cost','NUE','WUE','Runoff'}

def clean(text):
    text=unicodedata.normalize('NFKC',str(text or '')).replace('−','-').replace('–','-')
    text=re.sub(r'\$|\\(?:mathrm|text|operatorname)|[{}]','',text)
    text=re.sub(r'\^\s*([a-zA-Z]+)',r'\1',text)
    return re.sub(r'\s+',' ',text).strip()

def parse_cell(text,error_type=None):
    s=clean(text)
    if re.search(r'[<>≤≥/]|\b(?:ns|anova|cv|f[- ]?test)\b',s,re.I):return None
    # Thousands separators only; decimal comma remains ambiguous.
    s=re.sub(r'(?<=\d),(?=\d{3}(?:\D|$))','',s)
    match=re.fullmatch(r'('+NUM+r')\s*(?:±|\+/-)\s*('+NUM+r')\s*([a-zA-Z*†‡]*)',s)
    if match:
        return {'mean_value':float(match[1]),'uncertainty_value':float(match[2]),'uncertainty_type':error_type or 'unclear','significance_letter':match[3]}
    match=re.fullmatch(r'('+NUM+r')\s*\(\s*('+NUM+r')\s*\)\s*([a-zA-Z*†‡]*)',s)
    if match:
        if error_type not in ('SD','SE'):return None
        return {'mean_value':float(match[1]),'uncertainty_value':float(match[2]),'uncertainty_type':error_type,'significance_letter':match[3]}
    match=re.fullmatch(r'('+NUM+r')\s*([a-zA-Z*†‡\s]*)',s)
    if not match:return None
    return {'mean_value':float(match[1]),'uncertainty_value':None,'uncertainty_type':'not_reported','significance_letter':match[2]}

def unit_from(text):
    # Interpret formatting commands as printed notation, retaining the full
    # original header in unit_printed_context. Protect the exact micro glyph
    # from NFKC so µ and μ remain distinguishable in the matched unit.
    raw=clean(str(text or '').replace('µ','\ue000')).replace('\ue000','µ').replace('^','');chars=[];positions=[]
    for i,char in enumerate(raw):
        normalized=unicodedata.normalize('NFKC',char).replace('^','').replace('⁻','-').replace('·',' ').replace('−','-')
        chars.extend(normalized);positions.extend([i]*len(normalized))
    s=''.join(chars)
    boundary=r'(?<![A-Za-zµμ])'
    patterns=(boundary+r'(?:kg|g)\s*(?:grain\s*)?(?:ha\s*-?1|/ha)\s*(?:mm\s*-?1|/mm)',
              boundary+r'(?:µg|μg|ug|mg|g|kg|Mg|t)\s*(?:C\s*)?(?:m\s*-?2|/m2)\s*(?:h\s*-?1|/h)',
              boundary+r'(?:µg|μg|ug|mg|g|kg|Mg|t|cm3|m3)\s*(?:C\s*)?(?:ha\s*-?1|/ha|kg\s*-?1|/kg|g\s*-?1|/g|m3\s*-?1|/m3|cm\s*-?3|/cm3|m\s*-?2|/m2|m\s*-?3)',
              r'%',r'\bmm\b')
    for pattern in patterns:
        found=list(dict.fromkeys(raw[positions[m.start()]:positions[m.end()-1]+1].strip() for m in re.finditer(pattern,s)))
        if len(found)==1:return found[0]
        if len(found)>1:return None
    return None

def resolve_arm(label,inv,context=''):
    key=norm(clean(label));matches=[]
    if not key:return None
    for arm in inv.get('treatment_arms',[]):
        aliases=[arm.get('arm_label_reported',''),*arm.get('label_aliases',[])]
        if any(norm(clean(a))==key for a in aliases if a):matches.append(arm)
    if not matches:
        def signature(text):
            # Parentheses can repeat a printed code's definition. Retain all
            # factor words and signs outside parentheses, including negation.
            text=norm(clean(text))
            generic=r'(?:nt|zt|ct|rt|mt|no[- ]?till(?:age)?|zero[- ]?till(?:age)?|conventional tillage|reduced tillage|minimum tillage)'
            outer=re.sub(r'\([^)]*\)','',text).strip()
            def parenthetical(m):
                inner=m[1].strip()
                return '' if re.fullmatch(generic,outer) and re.fullmatch(generic,inner) and label_states(outer)['tillage']==label_states(inner)['tillage'] else m.group()
            text=re.sub(r'\(([^)]*)\)',parenthetical,text).strip()
            if re.fullmatch(generic,text):text=label_states(text)['tillage'] or text
            return tuple(sorted(re.findall(r'[\w]+|[+\-]',re.sub(r'\bapplied\b','',text))))
        matches=[a for a in inv.get('treatment_arms',[]) if signature(a.get('arm_label_reported',''))==signature(label)]
    if len(matches)==1:return matches[0]
    if matches and context:
        tokens=[t for t in re.findall(r'\b[A-Z][A-Z0-9]{1,8}\b',context) if t not in ('NT','CT','RT','ZT','MT','SD','SE')]
        narrowed=[a for a in matches if tokens and all(re.search(r'\b'+re.escape(t)+r'\b',' '.join(p.get('quote','') for p in a.get('provenance',[]))) for t in tokens)]
        if len(narrowed)==1:return narrowed[0]
    if matches:return None
    state=label_states(key)['tillage']
    # Only a bare generic tillage label can use a unique category. A composite
    # label with a fertilizer/residue/rotation level never loses that factor.
    simple=bool(re.fullmatch(r'(nt|zt|ct|rt|mt|no[- ]?till(?:age)?|zero[- ]?till(?:age)?|conventional tillage|reduced tillage|minimum tillage)',key))
    if state and simple:
        matches=[a for a in inv.get('treatment_arms',[]) if arm_states(a)['tillage']==state]
        if len(matches)==1:return matches[0]
    return None

def screening_inventory(paper,bundle):
    decision=bundle.get('screening_decision',{});pid=paper['paper_id'];exp='screening_experiment_unverified'
    inv={'paper':{'title':paper['identity']['pool'][0].get('title','') if paper['identity']['pool'] else '',
                  'study_design_class':decision.get('study_design_class','unclear')},
         'experiments':[{'experiment_id':exp,'experiment_family_id':None,'crop_sequence':decision.get('study_crops',[]),
                         'experimental_unit':'unclear','n_scope':'unclear','replicates_per_treatment':None,'metadata':{},'design_unverified':True}],
         'treatment_arms':[],'comparisons':[],'site_registry':[],'metric_registry':[],'design_unverified':True}
    for definition in decision.get('tillage_definitions',[]):
        label=definition.get('label','');kind=tillage(definition.get('category')) or label_states(definition.get('meaning',''))['tillage'] or label_states(label)['tillage']
        if not label:continue
        inv['treatment_arms'].append({'arm_id':'screening:'+digest([label,definition])[:16],'experiment_id':exp,'arm_label_reported':label,
            'tillage_definition':definition.get('meaning'),'metadata':{'tillage_category':kind,'residue_management':'unclear','rotation_temporal':'unclear'},
            'reference_plot':False,'arm_estimand_type':'factorial_cell','independent_n':None,'n_unit':'unclear','design_unverified':True,
            'provenance':[{'source':'pool_registry_screening','definition':definition}]})
    return inv

def metadata_for(text,inv,arm,domain,metric,bundle,asset):
    ctx=clean(text);unit=unit_from(text);years=set(re.findall(r'\b(?:19|20)\d{2}\b',ctx));depth=parse_depth(ctx)
    exps=[e for e in inv['experiments'] if e['experiment_id']==arm['experiment_id']]
    exp=exps[0] if exps else {}
    if not years:
        events=[e for e in exp.get('sampling_events',[]) if e.get('event_type')=='sampling' and e.get('year')]
        years={str(e['year']) for e in events}
    # The year/depth must be established by source context or the saved design.
    multi=len(years)>1 and bool(re.search(r'whole study period|averag|mean.*years|years.*mean|study period',ctx,re.I))
    year=next(iter(years)) if len(years)==1 else '-'.join(sorted(years)) if multi else ''
    crop_matches=re.findall(r'\b(wheat|maize|corn|rice|barley|soybean|soybeans|oat|oats|sorghum|millet)\b',ctx,re.I)
    crops=set(x.casefold().replace('corn','maize') for x in crop_matches)
    if not crops:
        crops=set(str(c).casefold().replace('corn','maize') for c in arm.get('management',{}).get('crop_sequence',exp.get('crop_sequence',[])) if str(c).casefold()!='fallow')
    crop=next(iter(crops)) if len(crops)==1 else ''
    return {'unit_reported':unit,'unit_printed_context':text,'measurement_year':year,'crop_name':crop,'crop_phase':'harvest' if domain=='Yield' else '',
            'crop_scope':'target' if crop else 'unclear','temporal_aggregation':'multi_year_mean' if multi else 'single_year' if year else 'unclear',
            'is_marginal_mean':multi,**depth}

MONTHS='january february march april may june july august september october november december'.split()
MONTH_PATTERN='|'.join(m+'|'+m[:3]+r'\.?' for m in MONTHS)

def time_binding(text,year='',implied=False):
    """Bind explicit subannual time only; ambiguous sibling positions stay null."""
    s=clean(text).casefold();tokens=[]
    aggregate=bool(re.search(r'(?:annual|seasonal|whole season|growing season)\s+(?:mean|average|aggregate|total)|averag(?:e|ed).*sampling dates|whole study period|(?:mean|average).*years|years.*(?:mean|average)',s))
    for m in re.finditer(r'\b((?:19|20)\d{2})-(\d{1,2})-(\d{1,2})\b',s):tokens.append(f'{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}')
    for m in re.finditer(r'\b('+MONTH_PATTERN+r')\s+(\d{1,2})(?!\d)',s):
        month=next(i+1 for i,name in enumerate(MONTHS) if name.startswith(m[1].rstrip('.')))
        tokens.append(f'{year}-{month:02d}-{int(m[2]):02d}' if re.fullmatch(r'(?:19|20)\d{2}',str(year)) else f'{month:02d}-{int(m[2]):02d}')
    for m in re.finditer(r'\b(\d{1,2})\s+('+MONTH_PATTERN+r')\b',s):
        month=next(i+1 for i,name in enumerate(MONTHS) if name.startswith(m[2].rstrip('.')))
        tokens.append(f'{year}-{month:02d}-{int(m[1]):02d}' if re.fullmatch(r'(?:19|20)\d{2}',str(year)) else f'{month:02d}-{int(m[1]):02d}')
    for m in re.finditer(r'\b(\d+)\s*(dap|das|days? after (?:planting|sowing))\b|\b(dap|das)\s*[:=]?\s*(\d+)\b',s):
        count=m[1] or m[4];kind=m[2] or m[3];tokens.append(('DAP' if kind=='dap' or 'planting' in kind else 'DAS')+':'+count)
    for stage in ('tillering','booting','heading','anthesis','flowering','grain filling','maturity'):
        if re.search(r'\b'+stage+r'\b',s):tokens.append('stage:'+stage)
    signal=bool(tokens or re.search(r'\b('+MONTH_PATTERN+r'|dap|das|sampling date|sampling stage|next sampling|days? after (?:planting|sowing))\b|\b\d{1,2}[/-]\d{1,2}[/-](?:19|20)\d{2}\b',s))
    tokens=set(tokens)
    if aggregate:return {'timepoint_scope':'seasonal_aggregate','timepoint_within_year':''},signal
    if len(tokens)==1:
        value=next(iter(tokens))
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):
            from datetime import date
            try:date.fromisoformat(value)
            except ValueError:return None,True
        return {'timepoint_scope':'date','timepoint_within_year':value},True
    if signal or implied:return None,True
    return {'timepoint_scope':'seasonal_aggregate','timepoint_within_year':''},False

def value_cell(text):
    """A2 detects value-bearing cells even when A3 cannot interpret the grammar."""
    s=clean(text)
    return bool(re.search(r'\d|[<>≤≥]|\b(?:LOD|LOQ|ND|NA|NR|missing)\b',s,re.I))

def structural_gate(markup,native,folder,archive_flags=()):
    """Owner supplement 2: generic review flags never prove structural failure."""
    from pathlib import Path
    old=table_guard(markup,native,Path(folder));hard=[];warnings=list(old)+list(archive_flags);evidence=[]
    expanded=expand_html(markup)
    for alert in expanded.get('structural_alerts',[]):hard.append(alert['reason']);evidence.append(alert)
    def inspect(value,path=''):
        if isinstance(value,dict):
            for k,v in value.items():
                at=path+'/'+k
                if k in ('output_shape_alerts','numeric_merge_scope_alerts') and v:hard.append(at);evidence.append({'path':at,'value':v})
                if k=='geometry_reliable' and v is False:hard.append(at)
                if k=='body_alignment_fraction' and number(v) and v<.8:hard.append(at);evidence.append({'path':at,'value':v})
                if k in ('retry','retry_required','pixel_confirmed_error') and v is True:hard.append(at)
                inspect(v,at)
        elif isinstance(value,list):
            for i,v in enumerate(value):inspect(v,path+'/'+str(i))
    for name in ('diagnostics.json','table_shape_guard.json'):
        p=Path(folder)/name
        if p.exists():
            d=read(p)
            # Current validation describes candidate.html; prior baseline is audit.
            active={k:v for k,v in d.items() if k not in ('baseline_validation','changes')}
            inspect(active,name)
    if native.strip() and 'ocr_native_numeric_disagreement_check_original_table' in old:hard.append('ocr_native_numeric_disagreement_above_0.35')
    return {'old_a1_blocked':bool(warnings),'new_a1_blocked':bool(hard),'generic_flags_only':bool(warnings) and not hard,
            'hard_reasons':sorted(set(hard)),'warnings':['W_OCR_REVIEW_FLAG'] if warnings else [],'legacy_flags':warnings,
            'structural_evidence':evidence,'body_alignment_minimum':.8,'numeric_disagreement_threshold':.35}

def interpret(paper,bundle,inv=None):
    repair_table_regions(bundle)
    inv=copy.deepcopy(inv) if inv else screening_inventory(paper,bundle);rows=[];logs=[]
    for asset in bundle.get('assets',[]):
        if asset.get('kind')!='table':continue
        log={'table_id':asset['region_id'],'physical_page':asset['physical_page'],'cells_emitted':0,'cell_flags':[],'design_unverified':bool(inv.get('design_unverified'))}
        logs.append(log)
        if not asset.get('html_path'):log.update(status='missing_table_ocr',flag='NEEDS_TABLE_INTERPRETATION');continue
        src=next(s for s in bundle['sources'] if s.get('source_id')=='table_'+asset['region_id']);markup=src['text']
        from bs4 import BeautifulSoup
        log['raw_numeric_cell_count']=sum(value_cell(c.get_text(' ',strip=True)) for c in BeautifulSoup(markup,'html.parser').find_all(['td','th']))
        page_native='\n'.join(s.get('text','') for s in bundle['sources'] if s.get('kind','native_pdf_text')=='native_pdf_text' and s.get('physical_page')==asset['physical_page'])
        native=asset.get('native_region_text') or page_native
        log.update(artifact_path=asset['html_path'],artifact_sha256=sha256(asset['html_path']))
        try:
            ia=next((a for a in inv.get('assets',[]) if a.get('asset_id',a.get('region_id'))==asset['region_id']),{})
            table=prepare_table(bundle,asset,ia)
        except (ValueError,KeyError,TypeError,IndexError,RuntimeError) as exc: # except-class: row_flag
            log.update(status='flagged',flag='FLAG_OCR_BOUNDARY_OR_SHAPE',detail=str(exc),old_a1_blocked=True,new_a1_blocked=True,generic_flags_only=False,hard_reasons=['span_or_source_binding_error']);continue
        gate=structural_gate(markup,asset.get('native_region_text') or native,__import__('pathlib').Path(asset['html_path']).parent,asset.get('archive_flags',[]));log.update(gate)
        if gate['new_a1_blocked']:
            log.update(status='flagged',flag='FLAG_OCR_BOUNDARY_OR_SHAPE',detail=gate['hard_reasons']);continue
        data=[r for r in table['rows'] if r['role']=='data'];headers=table['column_header_paths']
        context=' '.join([table.get('caption',''),*table.get('context_notes',[])])
        declared=set()
        if re.search(r'\bSD\b|standard deviation',context,re.I):declared.add('SD')
        if re.search(r'\bSE\b|standard error',context,re.I):declared.add('SE')
        err=next(iter(declared)) if len(declared)==1 else None
        rowarms={r['row_index']:resolve_arm(r['cells'][0],inv) for r in data}
        colarms={(r['row_index'],i):resolve_arm(h.split(' | ')[-1],inv,' '.join(r['cells'][:i])) or resolve_arm(h,inv,' '.join(r['cells'][:i])) for r in data for i,h in enumerate(headers)}
        if data and all(rowarms.values()):axis='rows'
        elif len([x for x in colarms.values() if x])>=2:
            # Every data-bearing arm-axis column must bind. Non-arm explanatory
            # columns must have no numeric observations; no partial axis guessing.
            used=[(r['row_index'],i) for r in data for i in range(1,table['width']) if value_cell(r['cells'][i])]
            if all(colarms.get(k) for k in used):axis='columns'
            else:axis=None
        else:axis=None
        if not axis:
            log.update(status='flagged',flag='AMBIGUOUS_HEADER_OR_ARM');continue
        sibling_time=any(time_binding(h)[1] for h in headers) or any(time_binding(' '.join([r['cells'][0],*r.get('group_titles',[])]))[1] for r in data)
        for r in data:
            for i in range(1,table['width']):
                arm=rowarms[r['row_index']] if axis=='rows' else colarms.get((r['row_index'],i))
                if not arm:continue
                outcome_text=headers[i] if axis=='rows' else ' '.join([*r.get('group_titles',[]),r['cells'][0]])
                outcome=canonical_outcome(clean(outcome_text))
                location={'row':r['row_index'],'column':i+1,'printed_cell':r['cells'][i]}
                if re.search(r'\bC\s*[/ :]\s*N\b|carbon.to.nitrogen',outcome_text,re.I):
                    log['cell_flags'].append({**location,'reason':'out_outcome','detail':'carbon_nitrogen_ratio'});continue
                if outcome['outcome_domain'] not in TARGETS:
                    log['cell_flags'].append({**location,'reason':'out_outcome'});continue
                if outcome['outcome_domain']=='SOC' and outcome['carbon_pool'] not in ('bulk_soil','unclear',''):
                    log['cell_flags'].append({**location,'reason':'out_outcome','detail':'SOC_fraction_or_bound','carbon_pool':outcome['carbon_pool']});continue
                value=parse_cell(r['cells'][i],err)
                if value is None:
                    log['cell_flags'].append({**location,'reason':'AMBIGUOUS_TARGET_CELL_GRAMMAR'});continue
                ctx=' '.join([outcome_text,headers[i],context,*r.get('group_titles',[]),r['cells'][0]])
                meta=metadata_for(ctx,inv,arm,outcome['outcome_domain'],outcome['outcome_metric'],bundle,asset)
                meta['unit_reported']=unit_from(outcome_text) or meta['unit_reported']
                timepoint,_=time_binding(ctx,meta['measurement_year'],sibling_time)
                if outcome['outcome_domain']=='SOC' and outcome['outcome_metric']=='soc_concentration' and re.search(r'(?:ha\s*-?1|/ha|m\s*-?2|/m2)\b',meta.get('unit_reported') or ''):
                    outcome['outcome_metric']='soc_stock'
                if outcome['outcome_domain']=='SWC' and outcome['outcome_metric']=='unclear':
                    u=clean(meta.get('unit_reported','')).replace(' ','')
                    if u in ('gg-1','g/g','gkg-1','g/kg'):outcome['outcome_metric']='gravimetric'
                    elif u in ('m3m-3','m3/m3','cm3cm-3','cm3/cm3'):outcome['outcome_metric']='volumetric'
                reasons=[]
                if not meta['unit_reported']:reasons.append('unit_unresolved')
                if not meta['measurement_year']:reasons.append('year_unresolved')
                if timepoint is None:reasons.append('timepoint_unresolved')
                if outcome['outcome_domain'] in ('SOC','MBC','SWC') and meta['depth_kind']=='unspecified':reasons.append('depth_unresolved')
                if native.strip() and not token_present(value['mean_value'],native):reasons.append('numeric_token_absent_native')
                if gate['warnings'] and not native.strip():reasons.append('generic_review_requires_native_numeric_binding_or_cache')
                if reasons:log['cell_flags'].append({**location,'reason':'AMBIGUOUS_TARGET_CELL','fields':reasons});continue
                # A single aligned SD/SE row may supply an explicitly reported error.
                if value['uncertainty_value'] is None:
                    tail=[x for x in table['rows'] if x['row_index'] in r['group_tail_rows'] and x['role']=='dispersion' and dispersion_kind(x['cells'])]
                    adjacent=[x for x in tail if x['row_index']==r['row_index']+1 and (x['cells'][0]==r['cells'][0] or dispersion_kind(x['cells'][:1]))]
                    if adjacent:tail=adjacent
                    if len(tail)==1:
                        ev=parse_cell(tail[0]['cells'][i]);typ=dispersion_kind(tail[0]['cells'])
                        if ev and ev['uncertainty_value'] is None:value.update(uncertainty_value=ev['mean_value'],uncertainty_type=typ,uncertainty_source_cell={'row':tail[0]['row_index'],'column':i+1,'printed_cell':tail[0]['cells'][i]})
                rid=paper['paper_id']+':ocr:'+digest([asset['region_id'],r['row_index'],i+1])[:20]
                row=default_row({'arm_observation_id':rid,'cell_id':rid,'arm_id':arm['arm_id'],'experiment_id':arm['experiment_id'],**outcome,**meta,**value},paper['paper_id'])
                row.update(source_pdf_sha256=paper['pdf_sha256'],input_mode='interpret_ocr',extraction_method='deterministic_archived_table_ocr_v1',
                    value_raw=r['cells'][i],source_row_index=r['row_index'],source_column_index=i+1,source_region_id=asset['region_id'],
                    table_figure_id=table.get('table_figure_id') or asset['region_id'],source_cell_binding=location,physical_page=asset['physical_page'],
                    source_artifact=asset['html_path'],source_artifact_sha256=log['artifact_sha256'],row_context=' | '.join(r['cells'][:i]),column_context=headers[i],
                    provenance=[{'source_id':src['source_id'],'quote':r['cells'][i],'quote_match':True,'location':f'row {r["row_index"]}, column {i+1}',
                                 'physical_page':asset['physical_page'],'source_pdf_sha256':paper['pdf_sha256'],'source_artifact':asset['html_path'],'artifact_sha256':log['artifact_sha256']}],
                    **timepoint,design_unverified=bool(inv.get('design_unverified')))
                row['ocr_review_warnings']=gate['warnings'];row['ocr_gate_evidence']=gate
                row['stratum_dimensions']={}
                if axis=='columns':
                    for j in range(i):
                        h=norm(clean(headers[j]));v=clean(r['cells'][j])
                        if not v or j==0 or colarms.get((r['row_index'],j)):continue
                        dimension='cropping_system' if re.search(r'cropping system|rotation|crop sequence',h) else 'cultivar' if re.search(r'cultivar|variety|genotype',h) else 'irrigation' if 'irrigation' in h else 'n_rate' if re.search(r'nitrogen|n rate|fertili',h) else 'table_subgroup:'+h
                        row['stratum_dimensions'][dimension]=v
                if r.get('group_titles'):row['stratum_dimensions']['table_group']=' | '.join(r['group_titles'])
                if gate['warnings']:row.setdefault('rule_codes',[]).append('W_OCR_REVIEW_FLAG')
                normalize_row(row,arm);refresh_evidence(row,bundle);rows.append(row);log['cells_emitted']+=1
        ambiguous=any(x['reason']!='out_outcome' for x in log['cell_flags'])
        log['status']='partial' if ambiguous else 'parsed' if log['cells_emitted'] else 'out_outcome'
    return inv,rows,{'status':'available' if logs else 'no_archived_tables','tables':logs,'emitted_rows':len(rows)}
