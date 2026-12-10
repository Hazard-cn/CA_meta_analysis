"""Source-scoped inventory completeness and conservative routing contracts."""
import copy, hashlib, json, re
from .inventory_policy import issue,warning,FatalInventoryStructure

def outside_target_reason(row):
    """Inspect metric-local labels, never a mixed SOC/TN whole-table caption."""
    domain=row.get('outcome_domain')
    if domain and domain not in {'Yield','SOC','SWC','MBC','CE/SCE/CO2','Cost','WUE','NUE','Runoff'}:
        return 'outside_frozen_nine_outcomes'
    labels=' '.join(str(row.get(k,'') or '') for k in ('outcome_name_reported','outcome_metric','column_context'))
    if domain!='NUE' and re.search(r'\bTN\b|total[ _-]+nitrogen|soil[ _-]+N[ _-]+(?:stock|content|concentration)|(?:nitrogen|\bN\b)[ _-]+stock',labels,re.I):
        return 'non_target_total_nitrogen_not_SOC'
    return None

def enforce_target_registry(inv):
    removed=[m for m in inv.get('metric_registry',[]) if outside_target_reason(m)]
    ids={m['metric_id'] for m in removed}
    if ids:
        inv.setdefault('excluded_non_target_metrics',[]).extend(copy.deepcopy(removed))
        inv['metric_registry']=[m for m in inv['metric_registry'] if m['metric_id'] not in ids]
        for rule in inv.get('measurement_basis_rules',[]):rule['metric_ids']=[m for m in rule['metric_ids'] if m not in ids]
        inv.setdefault('source_limitations',[]).append('deterministic_scope_filter: excluded non-target metric registrations; raw provider receipt preserved')
    for asset in inv.get('assets',[]):
        label=asset.get('caption','')
        nitrogen=outside_target_reason(dict(outcome_domain='SOC',outcome_name_reported=label))
        carbon=re.search(r'\bSOC\b|soil organic carbon|\bcarbon\b|\bC\s*(?:stock|concentration)',label,re.I)
        if nitrogen and not carbon and set(asset.get('target_outcomes',[]))<= {'SOC'}:
            asset.update(action='exclude_non_target',target_outcomes=[],scope_filter='TN_only_asset_is_not_SOC')

def enforce_independent_replication(inv):
    """A sampling count cannot establish independently assigned field replication."""
    sub=r'\b(?:pits?|cores?|profiles?|subsamples?|sub.samples?|sampling points?|sampling positions?)\b'
    independent=r'\breplicated\s+(?:field\s+)?(?:plots?|blocks?)\b|\b(?:plots?|blocks?)\s+(?:were\s+)?replicated\b|\b(?:three|four|five|six|[2-9]|\d{2,})\s+(?:replicate\s+)?blocks?\b|\b(?:randomi[sz]ed complete block|RCBD|completely randomi[sz]ed|split[ -]plot)\b.{0,100}\b(?:replicat|blocks?)|\b(?:independent|replicate|replicated)\s+(?:field\s+)?plots?\b'
    for exp in inv.get('experiments',[]):
        arms=[a for a in inv.get('treatment_arms',[]) if a.get('experiment_id')==exp['experiment_id']]
        evidence=' '.join(p.get('quote','') for r in [exp]+arms for p in r.get('provenance',[]))
        # Remove explicitly negated replication clauses before searching positives.
        affirmative=re.sub(r'\b(?:not|no|without|unreplicated)\b[^.;\n]{0,100}', '',evidence,flags=re.I)
        sampling=bool(re.search(sub,evidence+' '+str(exp.get('n_unit','')),re.I))
        supported=bool(re.search(independent,affirmative,re.I|re.S))
        if sampling and not supported:
            exp.setdefault('n_scope_model_reported',exp.get('n_scope'))
            exp.setdefault('replicates_per_treatment_model_reported',exp.get('replicates_per_treatment'))
            exp.update(n_scope='subsamples_only',replicates_per_treatment=None,replication_guard='sampling_units_without_independent_field_replication')
            for arm in arms:
                arm.setdefault('independent_n_model_reported',arm.get('independent_n'))
                arm.update(independent_n=None,n_unit='unknown')


def bind_figure_region_coverage(inv,bundle):
    """Align declared printed figures to actual native-PDF region geometry.

    A split image may be omitted or assigned the neighbor's region ID by the
    model. Reuse semantics only for a unique printed figure on this/neighbor
    page, never borrow a different figure's target outcome or treatment groups.
    """
    from figure_binding import nearby_bindings,figure_number
    bindings={}
    for page in {a['physical_page'] for a in bundle['assets'] if a['kind']=='figure'}:
        for hit in nearby_bindings(bundle,page):bindings[hit['asset']['region_id']]=hit
    originals=copy.deepcopy(inv['assets']);byregion={a['region_id']:a for a in originals}
    result=[]
    for source in bundle['assets']:
        prior=byregion.get(source['region_id']);hit=bindings.get(source['region_id'])
        if source['kind']!='figure' or not hit:
            if prior:result.append(prior)
            continue
        anchors=[a for a in originals if a['kind']=='figure' and figure_number(a['table_figure_id'])==hit['figure_number'] and abs(a['physical_page']-source['physical_page'])<=1]
        if anchors:
            nearest=min(abs(a['physical_page']-source['physical_page']) for a in anchors)
            anchors=[a for a in anchors if abs(a['physical_page']-source['physical_page'])==nearest]
        signature=lambda a:json.dumps({k:a.get(k) for k in ('action','target_outcomes','experiment_ids','reported_arm_groups')},sort_keys=True)
        if len({signature(a) for a in anchors})!=1:
            if prior:result.append(prior)
            continue
        anchor=copy.deepcopy(anchors[0]);sid=next((s['source_id'] for s in bundle['sources'] if s['physical_page']==source['physical_page'] and s['kind']=='native_pdf_text'),None)
        if not sid:
            if prior:result.append(prior)
            continue
        anchor['inventory_geometry_binding']=dict(original_region_id=anchor['region_id'],original_page=anchor['physical_page'],bound_region_id=source['region_id'],rule='unique_printed_figure_native_geometry_same_or_adjacent_page',added_missing_region=prior is None)
        anchor.update(region_id=source['region_id'],physical_page=source['physical_page'],table_figure_id='Fig. '+str(hit['figure_number']),caption=hit['caption_text'],provenance=[dict(source_id=sid,quote=hit['caption_text'],location='native PDF printed figure caption')])
        result.append(anchor)
    inv['assets']=result


def norm(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip().casefold()

def balanced_parentheses(value):
    """Drop empty or unmatched delimiters while retaining descriptive content."""
    value=value.replace('（','(').replace('）',')')
    prior=None
    while value!=prior:
        prior=value;value=re.sub(r'\(\s*\)','',value)
    stack=[];remove=set()
    for i,ch in enumerate(value):
        if ch=='(':stack.append(i)
        elif ch==')':
            if stack:stack.pop()
            else:remove.add(i)
    remove.update(stack)
    value=''.join(ch for i,ch in enumerate(value) if i not in remove)
    value=re.sub(r'\(\s+','(',value);value=re.sub(r'\s+\)',')',value)
    return re.sub(r'\s+',' ',value).strip(' :;,-')

def descriptive_strata(inv):
    """Keep a source-reported factor description, not its redundant arm code."""
    for record in inv.get('stratum_registry',[]):
        original=record['stratum_label'];label=original
        for arm in inv['treatment_arms']:
            code=arm['arm_label_reported'].strip()
            if code==code.upper() and re.fullmatch(r'[A-Z]{1,6}[0-9]*(?:[_-][A-Z0-9]+)*',code):
                # Single letters are removed ONLY as a complete parenthetical
                # registered code; they must not erase chemical symbols in text.
                label=re.sub(r'[（(]\s*'+re.escape(code)+r'\s*[)）]','',label)
                label=re.sub(r'[（(]\s*'+re.escape(code)+r'\s*$','',label)
                if len(code)>=2:label=re.sub(r'(?<!\w)'+re.escape(code)+r'(?!\w)','',label)
        label=balanced_parentheses(label)
        if label and label!=original:
            record.update(stratum_label=label,model_stratum_label=original,stratum_label_rule='remove_redundant_registered_arm_code_keep_reported_factor_description')


def repair_figure_routes(inv,bundle=None):
    """Only explicit target-mean evidence can override an error/citation skip."""
    for asset in inv.get('assets', []):
        if asset.get('kind') != 'figure':
            continue
        if bundle and asset.get('target_outcomes') and asset.get('experiment_ids'):
            from figure_binding import figure_number
            from .provenance import canonical
            number=figure_number(asset.get('table_figure_id'))
            companion=bool(re.search(r'companion|modif|adapted|redrawn|\bafter\b',asset.get('caption','')+' '+asset.get('reason',''),re.I))
            evidence_hits=[]
            if number is not None and companion:
                pattern=r'\bFig(?:ure)?\.?\s*'+str(number)+r'\b'
                for source in bundle.get('sources',[]):
                    if source.get('kind') not in ('native_pdf_text','archived_body_ocr') or abs(source['physical_page']-asset['physical_page'])>1:continue
                    for m in re.finditer(pattern,source['text'],re.I):
                        quote=source['text'][max(0,m.start()-1000):min(len(source['text']),m.end()+160)]
                        context=' '.join(quote.split())
                        same=re.search(r'studied systems|systems studied|same experiment|same study|present experiment|this experiment|our treatments|our study|studied treatments',context,re.I)
                        foreign=re.search(r'different experiment|unrelated study|not (?:from|part of) (?:the|this) experiment|model.only|simulated (?:means|treatments)',context,re.I)
                        matched=[a for a in inv.get('treatment_arms',[]) if a['experiment_id'] in asset['experiment_ids'] and len(a.get('arm_label_reported',''))>=2 and re.search(r'(?<!\w)'+re.escape(a['arm_label_reported'])+r'(?!\w)',context,re.I)]
                        if same and not foreign and len(matched)>=2:evidence_hits.append((source,quote,matched))
            if evidence_hits and not (asset.get('action')=='duplicate_in_text_or_table' and asset.get('duplicate_source_id')):
                source,quote,matched=evidence_hits[0]
                anchor=dict(source_id=source['source_id'],quote=quote,location='Results sentence linking printed figure to same study systems')
                asset['route_before_validation']=asset['action'];asset['action']='read_figure';asset['companion_source_modified']=True
                asset['companion_identity_evidence']=[anchor]
                asset['figure_mean_evidence_model_reported']=copy.deepcopy(asset.get('figure_mean_evidence',{}))
                asset['figure_mean_evidence']=dict(own_experiment_treatment_means=True,blocking_identity_or_scope_reasons=[],provenance=[anchor])
                asset['route_validation_rule']='numbered_figure_same_study_results_and_registered_treatment_labels'
                if not asset.get('reported_arm_groups'):
                    asset['reported_arm_groups']=[dict(reported_label=a['arm_label_reported'],arm_id=a['arm_id'],arm_estimand_type=a['arm_estimand_type'],marginal_over_factors=a['marginal_over_factors'],provenance=[anchor]) for a in matched]
        evidence = asset.get('figure_mean_evidence', {})
        eligible = (evidence.get('own_experiment_treatment_means') is True
                    and asset.get('target_outcomes') and asset.get('experiment_ids'))
        if not eligible or asset.get('action') == 'read_figure':
            continue
        if asset.get('action') == 'duplicate_in_text_or_table' and asset.get('duplicate_source_id'):
            continue
        # Location/identity/target uncertainty is still a legitimate unresolved state.
        blockers = evidence.get('blocking_identity_or_scope_reasons', [])
        if blockers:
            continue
        asset['route_before_validation'] = asset['action']
        asset['action'] = 'read_figure'
        asset['route_validation_rule'] = 'own_target_means_error_definition_or_companion_citation_not_exclusion'


def preserve_current_study_table_rows(inv,bundle):
    """Mixed literature tables retain their explicit current-study result rows."""
    from table_context import prepare_table, current_study_row_indices
    original={a['region_id']:a for a in bundle['assets']}
    for asset in inv['assets']:
        if asset['kind']!='table' or not asset.get('target_outcomes'):continue
        table=prepare_table(bundle,original[asset['region_id']],asset)
        indices=current_study_row_indices(table)
        if indices is None:continue
        asset['route_before_own_row_check']=asset['action']
        asset['action']='extract_table';asset['row_origin_filter']='explicit_current_study_rows_only'
        asset['current_study_data_row_indices']=indices
        asset['route_validation_rule']='current_study_rows_in_mixed_literature_table_retained; deduplicate_only_after_values_and_basis'


def validate_result_groups(inv, bundle,strict=True):
    """Declared table/figure groups must bind to registered arms without loss."""
    arms = {a['arm_id']: a for a in inv['treatment_arms']}
    sources = {s['source_id']: s['text'] for s in bundle['sources']}
    for asset in inv['assets']:
        if not asset.get('target_outcomes') and asset.get('kind')=='table':
            # Definitions/inputs remain available to management joins. Their
            # management levels are not outcome estimands or target means.
            if asset.get('action') in ('extract_table','exclude'):
                asset.setdefault('model_route_before_context_only',asset['action'])
                asset['action']='exclude_non_target'
                asset['reason']='Methods/input context only: no registered target outcome. '+asset.get('reason','')
            asset['result_group_registry_check']='management_context_not_outcome_estimand'
            continue
        groups = asset.get('reported_arm_groups', [])
        if asset.get('row_origin_filter')=='explicit_current_study_rows_only' and not groups:
            asset['result_group_registry_validated']=False
            asset['result_group_registry_check']='exact_arm_binding_required_at_observation_stage_for_each_current_study_cell'
            continue
        if asset['action'] in ('extract_table', 'read_figure') and not groups:
            issue(inv,strict,'result_group_coverage_missing','Target result asset lacks reported arm-group coverage: ' + asset['region_id'],'asset',asset['region_id'])
        seen = set()
        for group in groups:
            arm = arms.get(group['arm_id'])
            if arm is None:
                # Resolve a dangling ID only from an exact, unique declared
                # label/estimand/averaging-scope match in the SAME experiment.
                candidates=[a for a in arms.values() if a['experiment_id'] in asset['experiment_ids'] and group.get('reported_label') and norm(a.get('arm_label_reported'))==norm(group['reported_label']) and a['arm_estimand_type']==group.get('arm_estimand_type') and set(map(norm,a['marginal_over_factors']))==set(map(norm,group.get('marginal_over_factors',[])))]
                if len(candidates)==1:
                    arm=candidates[0];group['model_arm_id']=group['arm_id'];group['arm_id']=arm['arm_id']
                    group['binding_rule']='unique_exact_label_estimand_scope_in_experiment'
            if not arm:raise FatalInventoryStructure('Result group has no registered arm in this experiment')
            if arm['experiment_id'] not in asset['experiment_ids']:
                issue(inv,strict,'group_experiment_scope_unconfirmed','Result group has no registered arm in this experiment','asset',asset['region_id'])
            label = norm(group['reported_label'])
            # Repeated visible labels across source sites/years are legal.
            # A declared arm owns an experiment; local panel/row context refines
            # this scope without inventing or changing the reported label.
            context=tuple(sorted(norm(p.get('location','')) for p in group.get('provenance',[])))
            key=(arm['experiment_id'],group.get('site_id',''),group.get('measurement_year'),group.get('panel_id',''),context,label)
            duplicate_key=label if strict else key
            if not label or duplicate_key in seen:
                issue(inv,strict,'repeated_or_empty_group_annotation','Empty or duplicate result group label','asset',asset['region_id'],details={'arm_id':arm['arm_id'],'experiment_id':arm['experiment_id'],'label':group['reported_label']})
            seen.add(duplicate_key)
            if arm['arm_estimand_type'] != group['arm_estimand_type']:
                issue(inv,strict,'group_estimand_annotation_differs','Result group estimand differs from registered arm','arm',arm['arm_id'],'audit')
            if set(map(norm, arm['marginal_over_factors'])) != set(map(norm, group['marginal_over_factors'])):
                issue(inv,strict,'group_averaging_annotation_differs','Result group averaging factors lost in arm registry','arm',arm['arm_id'],'audit')
            # This is a declaration of coverage, not permission to invent a label.
            from .provenance import single_match
            located=any(single_match(group['reported_label'], sources.get(p['source_id'], ''))[0]
                       or label in norm(re.sub('<[^>]+>', ' ', sources.get(p['source_id'], '')))
                       for p in group['provenance'])
            if not located and not strict:
                # Verify label and disambiguating context independently, each
                # against source text; never require their concatenation.
                parts=[x.strip() for x in re.split(r'[()\[\];|]',group['reported_label']) if x.strip()]
                texts=[sources.get(p['source_id'],'') for p in group['provenance']]
                located=bool(parts) and all(any(single_match(part,t)[0] or norm(part) in norm(re.sub('<[^>]+>',' ',t)) for t in texts) for part in parts)
                if located:group['label_validation_rule']='core_label_and_context_located_separately'
            if not located:
                issue(inv,strict,'group_label_or_context_not_located','Reported arm-group label not present in its source: ' + group['reported_label'],'asset',asset['region_id'],details={'arm_id':arm['arm_id'],'reported_label':group['reported_label']})
        asset['result_group_registry_validated'] = True


def ensure_marginal_comparisons(inv):
    """Build only source-co-reported tillage marginals with equal averaging scope."""
    existing = {(c['treatment_arm_id'], c['control_arm_id']) for c in inv['comparisons']}
    arms = inv['treatment_arms']
    for asset in inv['assets']:
        ids = {g['arm_id'] for g in asset.get('reported_arm_groups', [])}
        local = [a for a in arms if a['arm_id'] in ids and a['arm_estimand_type'] == 'marginal_mean']
        for control in local:
            if control['tillage_category'] != 'conventional_inversion':
                continue
            for treated in local:
                if treated['tillage_category'] not in ('no_till', 'reduced_noninversion'):
                    continue
                if treated['experiment_id'] != control['experiment_id']:
                    continue
                left = set(map(norm, treated['marginal_over_factors']))
                right = set(map(norm, control['marginal_over_factors']))
                if not left or left != right or (treated['arm_id'], control['arm_id']) in existing:
                    continue
                equal = treated['management'] == control['management']
                exp = next(e for e in inv['experiments'] if e['experiment_id'] == treated['experiment_id'])
                is_independent = inv['paper']['study_design_class'] == 'field_experiment' and exp.get('design_type') in ('randomized_complete_block', 'completely_randomized', 'split_plot', 'factorial', 'strip_plot')
                key = treated['arm_id'] + '/' + control['arm_id']
                provenance = [p for x in (treated, control) for p in x['provenance']]
                inv['comparisons'].append(dict(
                    comparison_id='marginal_' + hashlib.sha256(key.encode()).hexdigest()[:12],
                    experiment_id=treated['experiment_id'], treatment_arm_id=treated['arm_id'],
                    control_arm_id=control['arm_id'], contrast_type='tillage_only' if equal else 'unclear',
                    cointerventions_balanced=True if equal else None,
                    common_management_explicitly_reported=True if equal else None,
                    paired_design=False if is_independent else None, shared_control_id=control['arm_id'],
                    provenance=copy.deepcopy(provenance),
                    comparison_generation_rule='co_reported_tillage_marginals_equal_averaging_factors',
                    averaging_factors=sorted(left)))
                existing.add((treated['arm_id'], control['arm_id']))
