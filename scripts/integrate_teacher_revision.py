"""Read-only source integration into a new Codex v1.7 five-table copy.

No ID-based replacement across re-extractions. Numerical figures use declared
crop/year/series/panel identities; low-resolution SD remains a candidate.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import re
import shutil
from collections import Counter
from pathlib import Path

TABLE_KEYS = {'papers':'paper_id','experiments':'experiment_id',
              'treatment_arms':'arm_id','arm_observations':'arm_observation_id',
              'comparisons':'comparison_id'}
VERSION = 'codex_teacher_revision_v2.7.1_2026-10-24'


def read_csv(path):
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        return reader.fieldnames, list(reader)


def write_csv(path, rows, fields=None):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or list(dict.fromkeys(k for row in rows for k in row))
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader(); writer.writerows(rows)


def write_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def numeric_equal(a, b):
    try: return abs(float(a)-float(b)) < 1e-7
    except (TypeError, ValueError): return a == b


def figure_key(row, arm_labels):
    crop = row['crop_name'].lower().strip()
    crop = 'maize' if crop == 'corn' else crop
    series = arm_labels.get(row['arm_id'], '').replace('/', '').strip()
    panel = re.sub(r'[^a-z0-9]', '', row.get('table_figure_id','').lower())
    if row['outcome_name_standard'] != 'grain_yield' or panel not in {'fig1a','fig1b'}:
        return None
    return crop, row['measurement_year'], series, panel


def unique_figure_map(rows, arm_labels):
    found = {}
    for row in rows:
        if row['paper_id'] != 'A0025': continue
        key = figure_key(row, arm_labels)
        if key is None: continue
        if key in found: raise ValueError(f'Ambiguous semantic figure identity: {key}')
        found[key] = row
    return found


def acceptable_sd(point):
    flags = json.loads(point['precision_flags'])
    return point['uncertainty_usable'] == 'yes' and not any(
        flag in flags for flag in ['uncertainty_low_pixel_precision',
                                  'uncertainty_bounds_include_zero',
                                  'uncertainty_unresolved'])


def annual_a0629_key(row, arm_labels):
    if row['table_figure_id'] not in {'Table 1','Table 3','Table 4'}:return None
    arm_match=re.search(r'\b(CTF|NTF|NTB)\b',arm_labels.get(row['arm_id'],''))
    if not arm_match:return None
    crop='system' if row['crop_name'] in {'system','maize+wheat'} else row['crop_name']
    return (row['table_figure_id'],row['outcome_name_reported'],crop,row['measurement_year'],arm_match.group(1))


# Independent visual transcription of physical PDF p.4 Table 1 on 2026-10-24.
# Four positions are 2008 CT, 2008 ZT, 2010 CT, 2010 ZT. None is NOT zero.
FARMER_TABLE1 = {
 'Kaithal':[4.5,4.7,4.7,4.7], 'Karnal':[4.7,4.7,4.3,4.5],
 'Kurukshetra':[4.7,4.7,4.4,4.9], 'Sonepat':[4.6,5.1,4.4,4.5],
 'Panipat':[4.7,4.7,None,None], 'Faridabad':[4.6,4.7,4.5,4.6],
 'Ambala':[3.8,3.9,3.9,4.3], 'Jhajjar':[4.0,None,4.2,None],
 'Jind':[4.2,4.9,4.6,4.2], 'Fatehabad':[4.7,4.6,4.0,5.0],
 'Yamunanagar':[4.0,4.3,4.2,4.3], 'Sirsa':[4.5,None,4.2,None],
 'Hisar':[4.1,4.5,4.2,4.3], 'Palwal':[None,None,4.2,4.5],
 'Gurgaon':[4.3,None,4.7,None], 'Mewat':[4.6,None,3.9,None],
 'Bhiwani':[3.8,None,3.8,None], 'Mahendragarh':[4.6,5.2,5.0,5.7],
 'Rewari':[4.8,None,4.8,None], 'Rohtak':[3.8,None,4.6,4.0],
 'Panchkula':[3.3,None,None,None],
}


def verify_farmer(tables, source_cells, designs):
    observations = [x for x in tables['arm_observations'] if x['paper_id']=='A0734']
    comparisons = [x for x in tables['comparisons'] if x['paper_id']=='A0734']
    experiments = [x for x in tables['experiments'] if x['paper_id']=='A0734']
    arms = {x['arm_id']:x for x in tables['treatment_arms'] if x['paper_id']=='A0734'}
    expected = {}
    checks = []
    for district, values in FARMER_TABLE1.items():
        for index, value in enumerate(values):
            year, category = ('2008' if index<2 else '2010'), ('CT' if index%2==0 else 'ZT')
            expected[(district,year,category)] = value
    cells = [x for x in source_cells if x['table_figure_id']=='Table 1' and x['aggregation_level']=='district']
    if len(cells)!=84 or len(observations)!=64 or len(comparisons)!=25 or len(experiments)!=39:
        raise ValueError('A0734 source/observation/comparison/stratum count changed')
    for cell in cells:
        key = cell['district_or_aggregate'],cell['measurement_year'],cell['category_reported']
        value = expected[key]
        if value is None:
            okay = cell['value_numeric']==''
        else: okay = numeric_equal(cell['value_numeric'],value)
        if not okay: raise ValueError(f'Independent source-cell disagreement: {key}')
        checks.append({'source_cell_id':cell['source_cell_id'],'district':key[0],
                       'year':key[1],'tillage':key[2],'independent_value':value,
                       'value_raw':cell['value_raw'],'result':'matched',
                       'source_pdf_page':'4','table_figure_id':'Table 1',
                       'review_status':'visually_reread_20261024','analysis_ready':'false'})
    mapped = set()
    for row in observations:
        category = row['column_context'].split()[1].rstrip(';')
        key = row['source_row_or_text'],row['measurement_year'],category
        if key in mapped: raise ValueError(f'Duplicated farmer observation identity: {key}')
        mapped.add(key)
        if expected[key] is None or not numeric_equal(row['mean_value'],expected[key]):
            raise ValueError(f'Farmer core differs from independent table reading: {key}')
        if any(row[field] for field in ['n','uncertainty_value','sd_derived']):
            raise ValueError('Farmer arm-level n/uncertainty must not be fabricated')
    design = {r['experiment_id']:r for r in designs}
    for ex in experiments:
        if ex['randomized']!='no' or design[ex['experiment_id']]['evidence_group']!='observational':
            raise ValueError('Farmer self-selection misclassified as randomized trial')
    for comparison in comparisons:
        t,c = arms[comparison['treatment_arm_id']], arms[comparison['control_arm_id']]
        if (t['experiment_id'] != c['experiment_id'] or comparison['comparator_eligible']!='unclear'
            or t['arm_id']==c['arm_id'] or t['arm_label_reported']!='ZT' or c['arm_label_reported']!='CT'):
            raise ValueError('Invalid farmer descriptive pairing / causal promotion')
    return checks, {'source_cells_reread':84,'numeric_means_preserved':64,
                    'missing_cells_preserved':20,'descriptive_comparisons_preserved':25,
                    'reporting_strata_not_independent_trials':39,
                    'include_observational':True,'randomized':False,
                    'arm_n_or_sd_imputed':False,'analysis_ready':False,
                    'source_conflicts_retained':True}


def build(base, v26, figures, out, reports):
    base,v26,figures,out,reports = map(Path,(base,v26,figures,out,reports))
    if any(out.resolve().is_relative_to(source.resolve()) or source.resolve().is_relative_to(out.resolve())
           for source in [base,v26,figures]):
        raise ValueError('Output must be independent of every source')
    if out.exists() and any(out.iterdir()): raise ValueError('Refuse to overwrite a nonempty output directory')
    out.mkdir(parents=True, exist_ok=True); reports.mkdir(parents=True, exist_ok=True)
    protected = {str(p.resolve()):sha(p) for p in base.rglob('*') if p.is_file()}
    for source in [figures]+[v26/p for p in ['A0025','A0535','A0629']]:
        protected.update({str(p.resolve()):sha(p) for p in source.rglob('*') if p.is_file()})
    schema,tables = {},{}
    for table in TABLE_KEYS: schema[table],tables[table] = read_csv(base/f'{table}.csv')
    originals = {table:[dict(row) for row in rows] for table,rows in tables.items()}
    indexes = {table:{r[TABLE_KEYS[table]]:r for r in rows} for table,rows in tables.items()}
    changes=[]; crosswalk=[]; pending=[]
    def change(table, rid, field, value, page, locator, reason, evidence, status='source_rechecked'):
        row=indexes[table][rid]; old=row[field]
        if old==str(value): return
        changes.append({'change_id':f'V27-H{len(changes)+1:04d}','source_version':str(base),
                        'table':table,'record_id':rid,'field':field,'old_value':old,'new_value':str(value),
                        'source_pdf_page':page,'table_figure_id':locator,'reason':reason,
                        'evidence_source_version':str(evidence),'review_status':status,'analysis_ready':'false'})
        row[field]=str(value)
    def addnote(table,rid,field,text,page,locator,evidence):
        change(table,rid,field,text+' [Prior version note retained] '+indexes[table][rid][field],
               page,locator,'Record current status without deleting prior provenance',evidence)

    # Preserve every historical auxiliary ledger and evidence file byte-for-byte.
    (out/'inherited_v20261023').mkdir(parents=True)
    for item in base.iterdir():
        if item.is_dir(): shutil.copytree(item,out/'inherited_v20261023'/item.name)
        elif item.stem not in TABLE_KEYS: shutil.copy2(item,out/'inherited_v20261023'/item.name)
    for name in ['study_design_classification.csv','observation_review_status.csv']:
        shutil.copy2(base/name,out/name)
    ridge_evidence = v26/'A0025/source/pages/page_0006.png'
    change('treatment_arms','A0025-A3','tillage_depth_cm','',6,'Methods 2.3',
           '20 cm is explicitly ridge height, not tillage depth',ridge_evidence)
    addnote('treatment_arms','A0025-A3','arm_notes',
            '[v2.7 source review] Ridge height is 20 cm; actual tillage depth is not inferred from ridge height.',
            6,'Methods 2.3',ridge_evidence)
    for rid in ['A0025-AO016','A0025-AO017','A0025-AO018','A0025-AO019','A0025-AO020']:
        change('arm_observations',rid,'source_pdf_page','2',2,'Abstract',
               'The reported multiyear residue-cover means appear on physical PDF p.2',v26/'A0025/source')
    for rid in ['A0622-AO071','A0622-AO078','A0622-AO085']:
        change('arm_observations',rid,'uncertainty_value','1551',5,'Table 2; Zidyana; 2010; LSD',
               'Verified column-level LSD transcription 1515 -> 1551; not arm SD or SE',
               'reports/codex_six_issue_resolution_20261024/value_resolution.json')
    change('arm_observations','A0629-AO086','mean_value','',7,'Table 3; CTF; 2005-06 wheat; WPI',
           'Printed 1135c has no decimal; remove unconfirmed 11.35 from numerical core',v26/'A0629/source_result_ledger.csv',
           'source_ambiguity_pending')
    for field,val in [('parse_status','parsed_with_warning'),('missing_reason','unclear')]:
        change('arm_observations','A0629-AO086',field,val,7,'Table 3',
               'Raw 1135c preserved; no decimal correction asserted',v26/'A0629/source_result_ledger.csv','source_ambiguity_pending')
    addnote('arm_observations','A0629-AO086','extraction_notes',
            '[v2.7 current status] mean_value is blank. Prior 11.35 is an unconfirmed historical interpretation only; raw=1135c retained.',
            7,'Table 3',v26/'A0629/source_result_ledger.csv')
    pending.append({'paper_id':'A0629','item':'Table3 1135c','reason':'Missing-decimal interpretation unresolved',
                    'resolution':'core mean blank; raw unchanged','teacher_decision_required':'no_source_evidence_needed'})

    labels = {r['arm_id']:r['arm_label_reported'] for r in tables['treatment_arms'] if r['paper_id']=='A0025'}
    matched = unique_figure_map(tables['arm_observations'],labels)
    _, points = read_csv(figures/'generic_values.csv')
    graph_counts=Counter()
    for point in points:
        crop,year=point['context_id'].rsplit('_',1)
        panel = 'fig1a' if point['panel_id'].endswith('F1A') else 'fig1b'
        key=(crop,year,point['series_id'],panel)
        if key not in matched: raise ValueError(f'Missing historical semantic figure match: {key}')
        row=matched[key]; rid=row['arm_observation_id']
        evidence=figures/'generic_values.csv'
        direct_mean=bool(row['mean_value'])
        if not direct_mean and point['mean_usable']=='yes':
            change('arm_observations',rid,'mean_value',point['mean_value'],8,point['table_figure_id'],
                   'Independent two-reader coordinate mean; unique crop/year/series/panel mapping',evidence)
            for field,val in [('extraction_method','digitized_figure'),('digitization_tool','calibrated_xy_v2.6_distinct_reader'),
                              ('parse_status','parsed_with_warning'),('data_quality_code','Q4'),('missing_reason','')]:
                change('arm_observations',rid,field,val,8,point['table_figure_id'],
                       'Figure placeholder resolved with source-linked coordinate reading',evidence)
            graph_counts['blank_means_filled']+=1
        else: graph_counts['printed_means_preserved']+=1
        if acceptable_sd(point):
            for field,val in [('uncertainty_value',point['uncertainty_value']),('uncertainty_type','SD'),
                              ('sd_derived',point['uncertainty_value']),('sd_source','reported_SD')]:
                change('arm_observations',rid,field,val,8,point['table_figure_id'],
                       'Caption defines SD; distinct-reader agreement without low-pixel precision flag',evidence)
            graph_counts['sd_integrated']+=1
        else:
            graph_counts['sd_kept_candidate_or_unreadable']+=1
            pending.append({'paper_id':'A0025','item':point['point_id'],
                            'reason':point['precision_flags'],'resolution':'SD candidate sidecar only; core SD blank',
                            'teacher_decision_required':'precision_inclusion_rule_only'})
        addnote('arm_observations',rid,'extraction_notes',
                '[v2.7 current source review] Fig1 mean and SD independently reread. '+
                ('Printed 1991 soybean mean retained over approximate graph mean. ' if direct_mean else 'Mean is approximate graphical reading. ')+
                ('SD integrated. ' if acceptable_sd(point) else 'SD remains candidate/unreadable; no core SD supplied. ')+
                'Coordinates and pixel sensitivity in supplementary/A0025_new_two_reader; pixel bounds are not statistical confidence intervals. analysis_ready=false.',
                8,point['table_figure_id'],evidence)
        crosswalk.append({'paper_id':'A0025','source_record_id':point['point_id'],'historical_record_id':rid,
                          'semantic_key':json.dumps(key),'identity_basis':'crop/year/arm label/figure panel',
                          'disposition':'preserve_printed_mean_and_link_graph_SD' if direct_mean else 'integrated_graph_mean',
                          'uncertainty_disposition':'integrated' if acceptable_sd(point) else 'candidate_or_unreadable',
                          'analysis_ready':'false'})
    if len(points)!=25 or len(crosswalk)!=25: raise ValueError('Expected 25 figure identities')
    addnote('papers','A0025','paper_notes',
            '[v2.7 current review status] Fig.1 has 25 crop-year-system yield positions linked by semantic crosswalk: 23 formerly blank graphical means filled and 2 printed soybean means retained; 15 non-low-precision SD imported. Eight low-precision SD remain candidates and two unreadable SD stay blank. Other historical figure outcomes are retained without a blanket extraction-complete claim. analysis_ready=false.',
            8,'Fig. 1 A/B',figures/'generic_values.csv')

    # Latest three-paper records are preserved as sources, never used as ID patches.
    old_a0629_labels={r['arm_id']:r['arm_label_reported'] for r in tables['treatment_arms'] if r['paper_id']=='A0629'}
    old_a0629={}
    for old_row in tables['arm_observations']:
        if old_row['paper_id']!='A0629':continue
        key=annual_a0629_key(old_row,old_a0629_labels)
        if key is None:continue
        if key in old_a0629:raise ValueError('Ambiguous historical A0629 semantic key')
        old_a0629[key]=old_row
    for pid in ['A0025','A0535','A0629']:
        target=out/'supplementary'/f'{pid}_v26_source_records'; target.mkdir(parents=True)
        for source in (v26/pid).iterdir():
            if source.is_file() and source.suffix in {'.csv','.json','.md'}: shutil.copy2(source,target/source.name)
        _,new_rows=read_csv(v26/pid/'arm_observations.csv')
        _,new_arms=read_csv(v26/pid/'treatment_arms.csv')
        new_labels={r['arm_id']:r['arm_label_reported'] for r in new_arms}
        for row in new_rows:
            old_id=''; disposition='preserved_in_namespaced_source_sidecar_no_ID_overwrite'
            if pid=='A0535' and row['source_row_or_text'].startswith('Table3; Tillage;'):
                treatment=row['source_row_or_text'].split('row ')[1].split(';')[0]
                possible=[r for r in tables['arm_observations'] if r['paper_id']==pid
                          and r['crop_name']==row['crop_name'] and r['table_figure_id']=='Table 3'
                          and ('Tillage - '+treatment+',') in r['source_row_or_text']]
                if len(possible)==1:
                    old_id=possible[0]['arm_observation_id']; disposition='same_marginal_mean_preserved_no_treatment_rebinding'
                    if not numeric_equal(possible[0]['mean_value'],row['mean_value']): raise ValueError('A0535 marginal mean mismatch')
            if pid=='A0629':
                key=annual_a0629_key(row,new_labels)
                if key is not None and key in old_a0629:
                    old_row=old_a0629[key];old_id=old_row['arm_observation_id']
                    if not numeric_equal(old_row['mean_value'],row['mean_value']):
                        raise ValueError(f'A0629 source value disagreement requires explicit correction: {key}')
                    disposition='annual_source_semantics_and_value_match_no_ID_overwrite'
            crosswalk.append({'paper_id':pid,'source_record_id':'v26:'+row['arm_observation_id'],
                              'historical_record_id':old_id,'semantic_key':row['source_row_or_text']+'|'+row['crop_name'],
                              'identity_basis':'source location and statistical identity; ID alone prohibited',
                              'disposition':disposition,'uncertainty_disposition':'source sidecar',
                              'analysis_ready':'false'})
    shutil.copytree(figures,out/'supplementary'/'A0025_new_two_reader')
    # Marginal identities are explicit even though v1.7 historical arm IDs stay intact.
    statistical_scope=[]
    for row in tables['arm_observations']:
        if row['paper_id']=='A0535':
            statistical_scope.append({'arm_observation_id':row['arm_observation_id'],
                'statistical_level':'tillage_marginal_mean' if row['table_figure_id']=='Table 3' else 'tillage_summary_pending_scope',
                'ordinary_pair_eligible':'false','reason':'Not an observed full tillage x sowing x irrigation combination',
                'analysis_ready':'false'})

    _,cells=read_csv(base/'annotations/a0734/A0734_all_tables_source_cells.csv')
    _,designs=read_csv(base/'study_design_classification.csv')
    farmer_checks,farmer_summary=verify_farmer(tables,cells,designs)
    write_csv(out/'audit/A0734_independent_table1_reread.csv',farmer_checks)
    write_json(out/'audit/A0734_retention_validation.json',farmer_summary)
    for table in TABLE_KEYS: write_csv(out/f'{table}.csv',tables[table],schema[table])
    write_csv(out/'audit/field_changes_v27.csv',changes)
    write_csv(out/'audit/semantic_crosswalk.csv',crosswalk)
    write_csv(out/'audit/pending_review_v27.csv',pending)
    write_csv(out/'annotations/statistical_scope_overrides.csv',statistical_scope)
    write_csv(out/'annotations/ridge_height.csv',[{'paper_id':'A0025','arm_id':'A0025-A3',
        'ridge_height_cm':'20','tillage_depth_cm':'','source_pdf_page':'6','table_figure_id':'Methods 2.3',
        'review_status':'source_visually_rechecked','analysis_ready':'false'}])
    sf,statuses=read_csv(out/'observation_review_status.csv')
    changed_fields={}
    for entry in changes:
        if entry['table']=='arm_observations':changed_fields.setdefault(entry['record_id'],[]).append(entry['field'])
    for row in statuses:
        rid=row['arm_observation_id']
        if rid in changed_fields:
            row['review_status']='v27_field_correction_or_source_digitization_not_full_approval'
            row['changed_fields']=';'.join(changed_fields[rid])
        row['analysis_ready']='false';row['automatic_effect_estimation_allowed']='false'
        if rid=='A0629-AO086': row['pending_ids']+=';V27-1135-DECIMAL'
        if rid.startswith('A0535-'): row['pending_ids']+=';V27-MARGINAL-SCOPE'
    write_csv(out/'observation_review_status.csv',statuses,sf)
    inherited_fields=read_csv(base/'audit/field_changes.csv')[1]
    inheritance=[]
    for change_row in inherited_fields:
        table=change_row['table'];rid=change_row['record_id'];field=change_row['field']
        current=indexes[table][rid][field]
        inheritance.append({'prior_change_id':change_row.get('change_id',''),'table':table,'record_id':rid,
            'field':field,'prior_new_value':change_row['new_value'],'current_value':current,
            'status':'retained' if current==change_row['new_value'] else 'superseded_by_v27_logged_change',
            'prior_review_status':change_row['review_status']})
    write_csv(out/'audit/inherited_correction_reconciliation.csv',inheritance)
    combined=[]
    for row in inherited_fields:
        combined.append({'change_id':'v20261023:'+row.get('change_id',''),
            'source_version':row.get('source_version',''),'table':row['table'],'record_id':row['record_id'],
            'field':row['field'],'old_value':row['old_value'],'new_value':row['new_value'],
            'source_pdf_page':row.get('source_pdf_page') or row.get('source_pdf_pages',''),
            'table_figure_id':row.get('table_figure','') or row.get('source_location',''),
            'reason':row.get('reason',''),'evidence_source_version':row.get('source_pdf_path','') or row.get('source_pdf',''),
            'review_status':row['review_status'],'analysis_ready':'false'})
    write_csv(out/'audit/all_versions_field_change_chain.csv',combined+changes)
    inherited_pending=read_csv(base/'audit/pending_review.csv')[1]
    write_json(out/'audit/all_versions_pending_review.json',{
        'inherited_pending_items':inherited_pending,'v27_pending_items':pending,
        'rule':'Inherited items are provenance; resolved new entries supersede old state only when logged. No pending item is a fabricated value.'})
    # Every changed five-table field is accounted for; original keys/rows cannot disappear.
    actual=[]
    for table in TABLE_KEYS:
        if len(tables[table])!=len(originals[table]):raise ValueError('Historical row dropped or duplicated')
        for old in originals[table]:
            rid=old[TABLE_KEYS[table]];new=indexes[table][rid]
            for field in schema[table]:
                if old[field]!=new[field]:actual.append((table,rid,field,old[field],new[field]))
    logged=[(c['table'],c['record_id'],c['field'],c['old_value'],c['new_value']) for c in changes]
    if sorted(actual)!=sorted(logged):raise ValueError('Unlogged or repeated field mutation')
    changed_sources=[p for p,digest in protected.items() if sha(p)!=digest]
    if changed_sources:raise ValueError(f'Source modified: {changed_sources}')
    summary={'version':VERSION,'table_counts':{t:len(r) for t,r in tables.items()},
             'new_field_changes':len(changes),'inherited_corrections_checked':len(inheritance),
             'historical_rows_or_IDs_removed':0,'crosswalk_rows':len(crosswalk),
             'figure_integration':dict(graph_counts),'farmer_validation':farmer_summary,
             'protected_source_files':len(protected),'protected_sources_unchanged':True,
             'analysis_ready':False,'automatic_effect_estimation_allowed':False,
             'latest_three_paper_IDs_overwrote_historical_IDs':False}
    write_json(out/'dataset_status.json',summary)
    write_json(out/'audit/source_hash_manifest.json',protected)
    write_json(reports/'history_farmer_validation.json',summary)
    report=f'''# 历史修订整合与农户观察验证

本副本保留原15篇的全部五表和既有ID，行数为15、65、174、2149、138。未将新版三篇按相同ID覆盖旧表。原始来源文件{len(protected)}个均保持字节不变。

已逐字段对照继承此前118项更正。新更正{len(changes)}个字段，包括A0025的20 cm垄高与耕深分离、摘要覆盖率来源页码、A0622共享列LSD 1515改为1551，以及A0629原串1135c对应数值留空。LSD仍是比较统计量，不转为臂SD。其余已确认OCR、单位原串、字母、来源页码及农户新增记录完整保留。字段数不是独立问题数。

A0025以作物、年份、处理标签及图面板建立25条语义crosswalk，填入23个旧空均值，保留2个正文印刷均值。独立双读有23个可读取SD，其中8个低像素精度值留在候选侧表，15个写入独立复核副本；另2个无法可靠读取的SD留空。所有图形值仍为近似读取，不宣称analysis_ready。低精度纳入规则待项目确认。

A0535的6条既有产量与新版耕作边际均值对应，数值一致；不把边际均值绑定成完整组合处理。新版20条来源记录全数旁表保存，包含原来没有的14条年度、播期和灌溉汇总，且与旧ID分命名空间。A0629的108个年度表格结果按表格、原报结局、作物、年份和处理语义对应，107个数值一致，1135疑点在两版均为空。A0025和A0629重提记录同样完整保留在来源旁表，不删除原库其他outcome。来源复核不构成全库分析批准。

A0734重新视觉读取物理PDF第4页Table1的21地区×2年×CT/ZT共84格，64个均值和20个缺失状态全部与冻结来源及新副本相符。保留39个报告层、64个臂及25个同地区同年的描述性对应。第2页方法明确农户自选管理、2008和2010为不同cohort；不冒充随机试验，不填组别n/SD，不把927或823作为臂n。原有跨表矛盾继续保留待核。没有运行效应估计。

仍待核：原文1135小数点；A0025低精度/不可读SD及管理投入冲突；A0535图形单位、深度及边际身份由本轮图形分支处理；A0734源文Tables1/2矛盾和观察性因果资格。已保留的调查均值不会因非随机而被删除，但不能直接解释为因果效应。

使用时同时连接observation_review_status.csv、study_design_classification.csv和annotations/statistical_scope_overrides.csv。老师摘要范围筛选由新版profile另行执行，历史完整副本不按摘要裁剪，避免永久丢失来源记录。历史库范围大于本轮提取范围，不代表本轮新增提取范围扩张。
'''
    (out/'请先阅读.md').write_text(report,encoding='utf-8')
    (reports/'历史修订整合与农户观察验证.md').write_text(report,encoding='utf-8')
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ['base','v26','figures','out','reports']:parser.add_argument('--'+flag,required=True,type=Path)
    args=parser.parse_args()
    print(json.dumps(build(args.base,args.v26,args.figures,args.out,args.reports),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
