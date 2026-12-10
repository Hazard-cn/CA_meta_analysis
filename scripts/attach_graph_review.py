"""Attach frozen graph evidence to an independent curated copy without editing core tables."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import shutil
from pathlib import Path
from integrate_teacher_revision import read_csv, write_csv, write_json, sha


def safe_relative(base, relative):
    value=Path(relative)
    if value.is_absolute() or '..' in value.parts:
        raise ValueError('Manifest entry must stay inside its declared source folder')
    path=(Path(base)/value).resolve()
    if not path.is_relative_to(Path(base).resolve()):raise ValueError('Manifest traversal rejected')
    return path


def attach(curated, figures):
    curated,figures=Path(curated).resolve(),Path(figures).resolve()
    target=curated/'supplementary/figure_review_v27'
    if any(path.exists() for path in [target,curated/'annotations/graph_review_position_index.csv',curated/'图形旁表入口.md']):
        raise ValueError('Refuse to overwrite an existing graph evidence attachment')
    if curated.is_relative_to(figures) or figures.is_relative_to(curated):
        raise ValueError('Source and destination must be independent')
    manifest=json.loads((figures/'figures_manifest.json').read_text(encoding='utf-8'))
    files=manifest['files_sha256']
    if manifest.get('analysis_ready') is not False:raise ValueError('Graph review must not claim analysis-ready data')
    inputs=[]
    for rel,digest in files.items():
        source=safe_relative(figures,rel)
        if not source.is_file() or sha(source)!=digest:raise ValueError('Frozen source hash mismatch: '+rel)
        inputs.append((source,'frozen_review/'+rel,digest))
    if {p.relative_to(figures).as_posix() for p in figures.rglob('*') if p.is_file()} != set(files)|{'figures_manifest.json'}:
        raise ValueError('Unmanifested or missing graph review file')
    inputs.append((figures/'figures_manifest.json','frozen_review/figures_manifest.json',sha(figures/'figures_manifest.json')))
    pdfs=json.loads((figures/'reconciliation/source_pdf_provenance.json').read_text(encoding='utf-8'))
    for record in pdfs:
        source=Path(record['immutable_material_pdf'])
        if not source.is_file() or sha(source)!=record['material_sha256']:
            raise ValueError('Original PDF differs from reviewed source')
        inputs.append((source,'source_pdfs/'+record['paper_id']+'.pdf',record['material_sha256']))
    older=json.loads((figures/'reconciliation/A0535_independent_comparison_provenance.json').read_text(encoding='utf-8'))
    source=Path(older['old_points_path'])
    if sha(source)!=older['old_points_sha256']:raise ValueError('Prior first-reader points changed')
    inputs.append((source,'prior_A0535/points_first.csv',older['old_points_sha256']))
    a0025=json.loads((figures/'A0025_reused_bundle_reference.json').read_text(encoding='utf-8'))
    for rel,digest in a0025['files_sha256'].items():
        stored=safe_relative(curated/'supplementary/A0025_new_two_reader',rel)
        if not stored.is_file() or sha(stored)!=digest:raise ValueError('Existing A0025 copied evidence differs')
    before={name:sha(curated/(name+'.csv')) for name in ['papers','experiments','treatment_arms','arm_observations','comparisons']}
    _,soc=read_csv(figures/'reconciliation/independent_read_comparison.csv')
    _,swc=read_csv(figures/'reconciliation/A0535_independent_against_prior_first.csv')
    if len(soc)!=27 or len(swc)!=105:raise ValueError('Frozen position inventory changed')
    if any(row['normalized_mean'] or row['sd'] or row['se'] for row in soc):
        raise ValueError('Unresolved semantic or uncertainty data must stay candidate-only')
    if any(row['normalized_value'] or row['unit_factor'] for row in swc):
        raise ValueError('SWC physical values cannot be supplied before units/depth/identity resolve')
    target.mkdir(parents=True)
    bindings=[]
    for source,relative,digest in inputs:
        dest=safe_relative(target,relative);dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(source,dest)
        if sha(dest)!=digest:raise ValueError('Copied evidence digest mismatch')
        bindings.append({'original_absolute_path':str(source.resolve()),
            'local_path_from_curated':dest.relative_to(curated).as_posix(),'sha256':digest})
    # Original frozen files retain their exact contents; this alias map resolves
    # absolute provenance paths after moving the delivery folder.
    for source in (curated/'supplementary/A0025_new_two_reader').rglob('*'):
        if source.is_file():
            bindings.append({'original_absolute_path':str(Path(a0025['source_bundle'])/source.relative_to(curated/'supplementary/A0025_new_two_reader')),
                'local_path_from_curated':source.relative_to(curated).as_posix(),'sha256':sha(source)})
    write_csv(target/'absolute_reference_to_local_copy.csv',bindings)
    index=[]
    for row in soc:
        index.append({'paper_id':row['paper_id'],'position_id':row['position_id'],
            'source_position_id':row['position_id'],'historical_core_observation_id':'',
            'scope':row['scope'],'source_pdf_page':row['source_pdf_page'],
            'table_figure_id':row['panel'],'statistic_level':row['statistic_level'],
            'reported_axis_candidate':row['consensus_reported_axis_mean'],
            'unit_as_printed':row['unit_as_printed'],'normalized_value':'',
            'status':row['numeric_status'],'core_imported':'false','analysis_ready':'false',
            'evidence_relative':'supplementary/figure_review_v27/frozen_review/reconciliation/independent_read_comparison.csv',
            'source_pdf_relative':'supplementary/figure_review_v27/source_pdfs/'+row['paper_id']+'.pdf',
            'notes':row['notes']})
    for row in swc:
        index.append({'paper_id':'A0535','position_id':row['new_position_id'],
            'source_position_id':row['old_position_id'],'historical_core_observation_id':'',
            'scope':'historical_SWC_retained_not_abstract_target','source_pdf_page':'5',
            'table_figure_id':row['panel'],'statistic_level':'pending_depth_and_treatment_identity',
            'reported_axis_candidate':row['raw_axis_candidate'],'unit_as_printed':'cm3/cm3 (source scale unresolved)',
            'normalized_value':'','status':row['final_status']+';'+row['geometry_status'],
            'core_imported':'false','analysis_ready':'false',
            'evidence_relative':'supplementary/figure_review_v27/frozen_review/reconciliation/A0535_independent_against_prior_first.csv',
            'source_pdf_relative':'supplementary/figure_review_v27/source_pdfs/A0535.pdf','notes':row['reason']})
    _,a0025rows=read_csv(curated/'audit/semantic_crosswalk.csv')
    _,points=read_csv(curated/'supplementary/A0025_new_two_reader/generic_values.csv')
    points={r['point_id']:r for r in points}
    for row in a0025rows:
        if row['source_record_id'] not in points:continue
        point=points[row['source_record_id']]
        index.append({'paper_id':'A0025','position_id':point['position_id'],
            'source_position_id':point['point_id'],'historical_core_observation_id':row['historical_record_id'],
            'scope':'abstract_target_Yield','source_pdf_page':'8','table_figure_id':point['table_figure_id'],
            'statistic_level':'treatment_plot_mean','reported_axis_candidate':point['mean_value'],
            'unit_as_printed':point['axis_unit_raw'],'normalized_value':'',
            'status':row['disposition']+';SD_'+row['uncertainty_disposition'],
            'core_imported':'true','analysis_ready':'false',
            'evidence_relative':'supplementary/A0025_new_two_reader/generic_values.csv','source_pdf_relative':'',
            'notes':'Two printed 1991 soybean means retained; candidate geometric mean does not overwrite those. 15 SD imported; 8 low precision remain candidates and 2 unreadable stay blank.'})
    if len(index)!=157:raise ValueError('Incomplete unified graph index')
    write_csv(curated/'annotations/graph_review_position_index.csv',index)
    report={'artifact':'curated graph evidence attachment','copied_files':len(inputs),
        'source_manifest_sha256':sha(figures/'figures_manifest.json'),
        'frozen_source_files_unchanged':all(sha(source)==digest for source,_,digest in inputs),
        'all_core_tables_unchanged':all(sha(curated/(name+'.csv'))==digest for name,digest in before.items()),
        'index_positions':len(index),'new_SOC_SWC_core_rows_added':0,'analysis_ready':False,'files':bindings}
    if not report['all_core_tables_unchanged']:raise ValueError('Attachment unexpectedly modified core tables')
    if not report['frozen_source_files_unchanged']:raise ValueError('Frozen source changed during attachment')
    write_json(target/'attachment_manifest.json',report)
    (curated/'图形旁表入口.md').write_text('''# 图形复核附加证据入口

统一位置索引在 `annotations/graph_review_position_index.csv`，共157个位置。它是证据索引，不是157个独立效应。

A0025的25个产量位置已与历史ID逐条对应：23个原空均值补入，2个正文印刷均值保持优先。15个非低精度SD补入独立复核副本，8个低精度SD候选和2个不可读SD不作为核心误差。

A0901 Fig.2a有6个独立双读认可的原轴SOC均值，属于0N子子区跨种植或耕作处理汇总的边际均值，不造完整组合处理臂。Fig.2b另9个点缺明确轴刻度，保持空值。

A1147有12个原轴SOC均值及误差线几何，但原轴g/kg与背景表百分数尺度疑义、误差类型未解决，不填标准化值、SD或SE。A0535的105个SWC位置中94个独立几何一致，8个均遮挡、3个可读性分歧；全部保留单位、深度和处理归属待核，物理标准化值为空。A1147 SOC和A0535 SWC属于历史来源补充，不计入每篇摘要目标的新提取范围。

完整图形冻结报告、读点、校准、图片及哈希在 `supplementary/figure_review_v27/frozen_review/`。三篇原PDF副本在 `source_pdfs/`，A0535旧首次读点在 `prior_A0535/`，均已对照原来源哈希。`absolute_reference_to_local_copy.csv`提供冻结文件原绝对路径到本副本相对路径的映射，不改写冻结证据内容。A0025复用包在 `supplementary/A0025_new_two_reader/`。

附加证据未改动五张核心表，没有新增效应估计，没有将边际/单位待核候选强行变成处理观测。所有记录保持analysis_ready=false。
''',encoding='utf-8')
    return {k:v for k,v in report.items() if k!='files'}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--curated',required=True,type=Path);p.add_argument('--figures',required=True,type=Path)
    args=p.parse_args();print(json.dumps(attach(args.curated,args.figures),ensure_ascii=False,indent=2))
