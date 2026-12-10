"""Source-derived table coverage and methods joins; no paper/treatment lookup."""
import copy,re,unicodedata
from table_context import prepare_table
from inventory_policy import issue

def complete_single_site_membership(inv):
    """A single documented experiment/site includes its newly added arms.

    Multi-site registries remain explicit; no geographic assignment is guessed.
    """
    sites=inv.get('site_registry',[]);experiments=inv.get('experiments',[])
    if len(sites)!=1 or len(experiments)!=1:return
    site=sites[0];eid=experiments[0]['experiment_id']
    arms={a['arm_id']:a for a in inv.get('treatment_arms',[])}
    if not site.get('provenance') or not site.get('arm_ids'):return
    if any(x not in arms or arms[x]['experiment_id']!=eid for x in site['arm_ids']):return
    added=[a['arm_id'] for a in arms.values() if a['experiment_id']==eid and a['arm_id'] not in site['arm_ids']]
    if added:
        site.setdefault('model_arm_ids',site['arm_ids'][:]);site['arm_ids']+=added
        site['membership_completion_rule']='one_source_documented_experiment_one_site; added_same_experiment_arms'
        site['membership_added_arm_ids']=added

def clean(value):
    s=unicodedata.normalize('NFKC',str(value or '')).replace('−','-').replace('–','-').replace('—','-')
    return re.sub(r'\s+',' ',re.sub(r'\$\s*\^\{[^}]+\}\s*\$','',s)).strip()

def metric_coverage(inv,bundle,strict=True):
    originals={a['region_id']:a for a in bundle.get('assets',[])}
    for asset in inv.get('assets',[]):
        if asset['kind']!='table' or asset['action']!='extract_table' or 'SOC' not in asset.get('target_outcomes',[]):continue
        t=prepare_table(bundle,originals[asset['region_id']],asset)
        columns=[i for i,h in enumerate(t['column_header_paths']) if re.search(r'aggregate class|particle class|fraction|component',h.split('|')[-1],re.I)]
        if not columns:continue
        components=sorted({clean(r['cells'][i]) for i in columns for r in t['rows'] if r['role']=='data' and r['cells'][i]})
        expected=[]
        for header in t['column_header_paths']:
            leaf=clean(header.split('|')[-1]);leaf=re.sub(r'[${}^]','',leaf)
            if re.search(r'\b(?:mg|g)\s*(?:C|SOC|organic carbon)\s*(?:/\s*(?:g|kg)|(?:g|kg)\s*-?1)\s*aggregate',leaf,re.I):expected.append('aggregate_mass')
            if re.search(r'\b(?:mg|g)\s*(?:C|SOC|organic carbon)\s*(?:/\s*(?:g|kg)|(?:g|kg)\s*-?1)\s*soil',leaf,re.I):expected.append('soil_mass')
        if not expected:continue
        from semantics import metric_key
        notes=[]
        for denominator in set(expected):
            candidates=[m for m in inv['metric_registry'] if m['outcome_domain']=='SOC' and metric_key(m)[1]==denominator and m.get('material_scope') in ('aggregate_or_fraction','both_whole_and_fractions')]
            if not candidates:notes.append('missing '+denominator+' aggregate/fraction metric')
            present={clean(x).casefold() for m in candidates for x in m.get('component_labels_reported',[])}
            # Empty aggregate-denominator cells for sums/whole soil are not values.
            eligible=[]
            for component in components:
                if denominator=='aggregate_mass' and re.fullmatch(r'sum|whole soil|total',component,re.I):continue
                eligible.append(component)
            missing=[x for x in eligible if clean(x).casefold() not in present]
            if missing:notes.append(denominator+' missing exact component labels '+', '.join(missing))
        if notes:
            issue(inv,strict,'component_metric_coverage_incomplete','Metric registry incomplete for '+asset['region_id']+': '+'; '.join(notes),'asset',asset['region_id'])
            continue
        asset['component_metric_coverage']=dict(expected_denominators=sorted(set(expected)),component_labels=components,verified_against_expanded_headers=True)

def grid(table):
    return [(i+1,r,[]) for i,r in enumerate(table['header_rows'])]+[(r['row_index'],r['cells'],r['group_titles']) for r in table['rows']]

def system_label(text):
    s=re.sub(r'\([^)]*\)','',clean(text)).casefold()
    return re.sub(r'[^a-z0-9]+',' ',s).strip()

def management_table_join(inv,bundle):
    """Exact expanded definition row -> exact input group/system -> numeric cell.

    Unknown/multiple joins never fabricate a level. Original author conflicts
    between a row's displayed level and its displayed symbol stay explicit.
    """
    tables=[];meta={a['region_id']:a for a in inv.get('assets',[])}
    for source in bundle.get('assets',[]):
        if source['kind']=='table':tables.append((source,prepare_table(bundle,source,meta.get(source['region_id']))))
    defs=[];inputs=[]
    for source,t in tables:
        header=t['header_rows'][0] if t['header_rows'] else []
        symbols=[i for i,h in enumerate(header) if re.search(r'symbol|treatment code|abbreviation',h,re.I)]
        levels=[i for i,h in enumerate(header) if re.search(r'fertili[sz]ation|management level|input level',h,re.I)]
        systems=[i for i,h in enumerate(header) if re.search(r'management system|cropping system|crop system',h,re.I)]
        if len(symbols)==len(levels)==len(systems)==1:defs.append((source,t,symbols[0],levels[0],systems[0]))
        ncols=[i for i,h in enumerate(t['column_header_paths']) if re.fullmatch(r'N|Nitrogen',clean(h.split('|')[0]),re.I) and re.search(r'kg.*ha',h,re.I)]
        if len(ncols)==1:inputs.append((source,t,ncols[0]))
    if not defs or not inputs:return
    single_exp=len(inv.get('experiments',[]))==1
    for arm in inv.get('treatment_arms',[]):
        # A marginal label is eligible ONLY when the exact original definition
        # identifies a unique system/level and one input cell. Ambiguous averages
        # still fail the unique join below; no arithmetic mean is invented.
        definitions=[]
        for source,t,sc,lc,mc in defs:
            if not single_exp and arm['experiment_id'] not in meta.get(source['region_id'],{}).get('experiment_ids',[]):continue
            for ri,cells,groups in grid(t):
                if clean(cells[sc]).casefold()==clean(arm['arm_label_reported']).casefold():definitions.append((source,t,ri,cells[lc],cells[mc],cells[sc]))
        if len(definitions)!=1:continue
        src,t,ri,level,system,symbol=definitions[0];level=clean(level)
        if not level or level=='-':continue
        matches=[];known_levels=set()
        for value_source,values,ncol in inputs:
            if not single_exp and arm['experiment_id'] not in meta.get(value_source['region_id'],{}).get('experiment_ids',[]):continue
            for row in values['rows']:
                if row['role']!='data' or system_label(row['cells'][0])!=system_label(system):continue
                context=' '.join(row['group_titles']);known_levels.update(re.findall(r'(?<!\w)[A-Za-z]+\d+(?!\w)',context))
                if not re.search(r'(?<!\w)'+re.escape(level)+r'(?!\w)',context,re.I):continue
                value=clean(row['cells'][ncol])
                if re.fullmatch(r'\d+(?:\.\d+)?',value):matches.append((value_source,values,row,ncol,float(value)))
        symbol_levels=[x for x in known_levels if re.search(r'(?<!\w)'+re.escape(x)+r'(?!\w)',symbol,re.I)]
        if symbol_levels and not any(x.casefold()==level.casefold() for x in symbol_levels):
            arm['methods_management_conflict']=dict(definition_level=level,symbol=symbol,source_id=t['source_id'],row_index=ri)
            arm.setdefault('n_fertilizer_model_reported',arm['management'].get('n_fertilizer_kg_ha'))
            arm['management']['n_fertilizer_kg_ha']=None
            inv.setdefault('source_limitations',[]).append('high_priority: author/table level versus symbol conflict for '+arm['arm_id']+'; independent N rate left unknown')
            continue
        if len(matches)!=1:continue
        vs,vt,row,ncol,value=matches[0]
        old=arm['management'].get('n_fertilizer_kg_ha')
        arm['n_fertilizer_model_reported']=old
        arm['management']['n_fertilizer_kg_ha']=value
        years=re.search(r'\b((?:19|20)\d{2})\s*[-–−]\s*((?:19|20)\d{2})\b',vt.get('caption',''))
        if years:
            arm['n_fertilizer_period_model_reported']=arm['management'].get('n_fertilizer_period','')
            arm['management']['n_fertilizer_period']=years[1]+'-'+years[2]+' reported application period; '+level
        arm['management_parameter_evidence']=[dict(field='n_fertilizer_kg_ha',value=value,rule='unique_definition_level_system_to_input_row',model_reported=old,definition_source_id=t['source_id'],definition_page=src['physical_page'],definition_row=ri,definition_system=system,definition_level=level,definition_symbol=symbol,value_source_id=vt['source_id'],value_page=vs['physical_page'],value_row=row['row_index'],value_column=ncol+1,value_cell=row['cells'][ncol],value_system=row['cells'][0],value_group_titles=row['group_titles'],unit_header=vt['column_header_paths'][ncol])]
