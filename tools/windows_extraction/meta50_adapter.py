"""Versioned offline replay of the frozen hybrid50 cohort. No network or model dependencies."""
import csv
import hashlib
import json
import math
import re
import shutil
from collections import Counter
from pathlib import Path

import contract_alignment as contract
import delivery_evidence as evidence

ROOT = Path(__file__).resolve().parents[2]
H = ROOT / 'reports/hybrid50_20261119'
VERIFIED = H / 'core_offline_review'
BOOK = ROOT / 'reports/cc_v31_repair_20261117/package/codebook'
OUT = ROOT / 'reports/hybrid50_meta_core_v1_20261123'
TABLES = ('papers','experiments','treatment_arms','arm_observations','comparisons','observation_evidence','digitization_log')
PK = dict(zip(TABLES,('paper_id','experiment_id','arm_id','arm_observation_id','comparison_id','arm_observation_id','digitization_id')))
def read(path):
    return json.loads(path.read_bytes())
def save(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
def rows(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))
def write(path,data,cols=None):
    path.parent.mkdir(parents=True,exist_ok=True)
    cols=cols or list(dict.fromkeys(k for r in data for k in r))
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=cols); w.writeheader(); w.writerows(data)
def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
def number(x):
    try:
        n=float(str(x).strip().replace('−','-'))
        return n if math.isfinite(n) else None
    except (TypeError,ValueError):return None
def identity(raw):
    cat=raw.get('tillage_category','').casefold().replace('_',' ')
    name=raw.get('tillage_name_reported','').casefold().replace('-',' ')
    if re.match(r'^conventional\b',cat) and re.search(r'conventional|mouldboard|moldboard|plough|plow|\btill \(t\)|\bct\b',name):
        return 'CT'
    if re.match(r'^(minimum|reduced)\b',cat) and 'conventional' not in cat and re.search(r'minimum|reduced|non.inversion|shallow|\bmt\b|\brt\b',name):return 'RT'
    if cat.startswith('reduced (conservation)') and 'chisel' in name:return 'RT'
    if cat=='conservation' and re.search(r'strip till|non.inversion|minimum till|reduced till',name):return 'RT'
    if cat=='none' and re.search(r'\bno till|\bzero till',name):return 'NT'
    checks=[('NT',r'no till|zero till|direct drill',r'no till|zero till|direct drill|\bnt\b'),
            ('CT',r'^conventional(?: tillage| inversion| \(inversion\))?$|^ct$',r'conventional|mouldboard|moldboard|\bct\b'),
            ('RT',r'^reduced(?: tillage)?$|^minimum(?: tillage)?$|^strip(?: tillage)?$|^conservation \((?:strip|non.inversion|subsoiling plus strip)',r'reduced|minimum|strip|non.inversion|\brt\b')]
    for value,c,n in checks:
        if re.search(c,cat) and re.search(n,name+' '+raw.get('arm_label_reported','').lower()):return value
    return ''
def contract_value(field,value,allowed,r,roles):
    token=value.strip().lower().replace('-','_').replace(' ','_')
    direct={x.lower():x for x in allowed}
    if token in direct:return direct[token]
    aliases={'supplement_status':{'no_supplement_identified;_no_data_availability_statement_in_the_paper':'none','not_reported':'','not_available':'unavailable'},
             'measurement_context':{'field':'field_sampled_lab_analyzed' if r.get('paper_id')=='A9704' else ''},
             'uncertainty_type':{'standard_error':'SE','standard_deviation':'SD','not_reported':'none' if not r.get('uncertainty_value') else '', 'untyped':''},
             'outcome_metric':{'amount_per_area_(depth_equivalent)':'depth','mass_fraction':'concentration','bulk_density':'concentration','annual_stock_change':'rate','relative_change_from_baseline_pct':'ratio'},
             'data_location_type':{'printed_table':'table','figure_digitized':'figure','table_cell':'table','results_text':'text'},
             'extraction_method':{'manual_text_extraction':'direct_text','direct_table_transcription':'direct_table'},
             'parse_status':{'ok':'parsed_with_warning','not_reported':'parsed_with_warning'},
             'classification_confidence':{'high':'provisional','medium':'provisional','low':'low_confidence'},
             'is_default_control':{'yes':'1','no':'0'}}
    if field=='outcome_metric' and token=='stock_change':
        # A difference is meaningful as a reported stock change, never a standing stock.
        return 'amount'
    if field=='arm_role_default':
        rr=roles.get(r['arm_id'],set())
        if rr:return 'either' if len(rr)>1 else next(iter(rr))
    if field=='data_quality_code' and value and r.get('mean_value'):
        return {'table':'Q1','text':'Q3','figure':'Q4'}.get(r['data_location_type'],'')
    alias=aliases.get(field,{}).get(token)
    if alias is not None:return alias
    return 'unclear' if 'unclear' in allowed else ''
def adapt(p,dest,free):
    pid=p['paper_id']; w=H/'papers'/pid; base=w/'delivery'/pid
    if pid in ('A9702','A9746'):base=H/'phase_a_offline/replay_vz0fqnue'/pid/'delivery'/pid
    shutil.copytree(base,dest)
    assert sha(Path(p['source_pdf']))==p['pdf_sha256']
    if pid in ('A9704','A9714'):
        plan=read(VERIFIED/(pid+'候选来源绑定.json'))
        if pid=='A9704':
            f=dest/'treatment_arms.csv'; data=rows(f); idx={r['arm_id']:r for r in data}
            for edit in rows(VERIFIED/'A9704组合名称预览.csv'):
                r=idx[edit['record']]; assert r['arm_label_reported']==edit['old'] and edit['pdf_sha256']==p['pdf_sha256']
                r['arm_label_reported']=edit['candidate']
            write(f,data)
        local=dest.parent/(pid+'.pdf');shutil.copyfile(p['source_pdf'],local)
        try:evidence.attach(dest,dict(p,source_pdf=str(local)),plan)
        finally:local.unlink()
        if pid=='A9714':
            for name in ('A9714表2逐格回接.csv','A9714分季施氮.csv'):shutil.copyfile(VERIFIED/name,dest/name)
    for rel in ('semantic_input/source_lines.json','source/render_manifest.json'):
        f=dest/rel
        if f.is_file():
            doc=read(f)
            for key in ('pdf','source_pdf'):
                if key in doc:doc[key]=p['source_pdf']
            save(f,doc)
    edits=contract.align(dest,w/'five_tables')
    if not (dest/'retained_field_details.json').exists():
        evidence.retained_details(w,dest)
    detailfile=dest/'retained_field_details.json'
    details=read(detailfile) if detailfile.exists() else []
    tables={t:rows(dest/(t+'.csv')) for t in TABLES if (dest/(t+'.csv')).exists()}
    specs=rows(BOOK/'variable_codebook.csv')
    arms={r['arm_id']:r for r in tables['treatment_arms']}
    rawarms={r['arm_id']:r for r in rows(w/'five_tables/treatment_arms.csv')}
    exp={r['experiment_id']:r for r in tables['experiments']}
    roles={}
    rawcmp={r['comparison_id']:r for r in rows(w/'five_tables/comparisons.csv')}
    for r in tables['comparisons']:
        for k,v in [('control_arm_id','comparator'),('treatment_arm_id','intervention')]:roles.setdefault(r[k],set()).add(v)
    def put(t,r,k,new,why):
        old=r[k];new=str(new)
        if old!=new:
            edits.append(dict(table=t,id=r[PK[t]],field=k,old=old,new=new,reason=why))
            r[k]=new
    for key,a in arms.items():
        restored=identity(rawarms.get(key,{}))
        if restored and a['tillage_category'] in ('','other','unclear'):
            put('treatment_arms',a,'tillage_category',restored,'原回执的耕作类别与作业名称一致')
        if pid=='A9704' and not a['tillage_name_reported'] and re.fullmatch(r'A9704_(CT|NT)_N[0-3]_(C|NL|LNL|HNL)',key):
            put('treatment_arms',a,'tillage_name_reported','conventional tillage (CT)' if '_CT_' in key else 'no-tillage (NT)','原文第 2 页，已绑定的耕作因子名称')
    for r in tables['comparisons']:
        pair=[arms.get(r[k],{}).get('experiment_id') for k in ('treatment_arm_id','control_arm_id')]
        if not r['experiment_id'] and pair[0] in exp and pair[0]==pair[1]:
            put('comparisons',r,'experiment_id',pair[0],'两臂显式引用同一试验')
        raw=rawcmp.get(r['comparison_id'],{})
        for key in ('cointerventions_balanced','comparator_eligible'):
            s=str(raw.get(key,'')).lower()
            match=re.match(r'^(yes|no|true|false)(?:$|\s*[:;])',s)
            if r[key] in ('','unclear') and match:
                val={'true':'yes','false':'no'}.get(match[1],match[1])
                put('comparisons',r,key,val,'完整原回执显式声明 '+s)
    oo=tables['arm_observations']; ee=tables['observation_evidence']
    if any(not r['arm_observation_id'] for r in oo):
        bundle=read(w/'fulltext_output.json')['arm_observations']
        rr=[dict(zip(bundle['columns'],v,strict=True)) for v in bundle['rows']]
        assert len({v['obs_id'] for v in rr})==len(rr) and all(v['obs_id'] for v in rr)
        for i,r in enumerate(oo):
            if r['arm_observation_id']:continue
            v=rr[i]
            assert (r['experiment_id'],r['arm_id'],r['outcome_id'])==tuple((v[k] or '') for k in ('experiment_id','arm_id','outcome_id'))
            assert not ee[i]['arm_observation_id'] and len(ee)==len(oo)
            for t,rec in [('arm_observations',r),('observation_evidence',ee[i])]:put(t,rec,'arm_observation_id',v['obs_id'],f'旧回执行 {i+1} 的 obs_id，三项关联键相符')
            if pid=='A9720':
                for k,src in [('outcome_name_reported','outcome_name'),('unit_reported','metric_unit'),('mean_value','value'),('value_raw','value'),('crop_name','crop'),('season_label','time_label'),('timepoint_within_year','stage_time'),('source_row_or_text','position'),('extraction_notes','notes'),('table_figure_id','source_ref')]:
                    val=v.get(src)
                    if not r[k] and val not in (None,'') and (k not in ('mean_value','value_raw') or number(val) is not None):
                        put('arm_observations',r,k,val,'旧回执具名字段 '+src)
                depth=re.fullmatch(r'(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)',str(v.get('depth_cm','')))
                if depth:
                    for k,val in zip(('soil_depth_top_cm','soil_depth_bottom_cm'),depth.groups()):
                        if not r[k]:put('arm_observations',r,k,val,'旧回执 depth_cm')
    obs={r['arm_observation_id']:r for r in oo}
    assert len(obs)==len(oo) and '' not in obs
    for r in oo:
        if not r['paper_id']:put('arm_observations',r,'paper_id',pid,'按签名 PDF 与单篇交付目录绑定')
        arm_exp=arms.get(r['arm_id'],{}).get('experiment_id')
        if not r['experiment_id'] and arm_exp in exp:
            put('arm_observations',r,'experiment_id',arm_exp,'按同篇既有处理外键回接已声明的试验')
        if not r['data_location_type'] and re.match(r'^(?:tab(?:le)?\.?\s*|T)(\d+)\b',r['table_figure_id'],re.I) and r['source_pdf_page'] and r['source_row_or_text']:
            put('arm_observations',r,'data_location_type','table','原回执有具名表号、页码和单元格定位')
        if not r['extraction_method'] and r['data_location_type']=='table' and r['value_raw'] and r['source_row_or_text']:
            put('arm_observations',r,'extraction_method','direct_table','旧回执有原值、表号和单元格位置')
        if not r['effect_cluster_id'] and r['experiment_id'] in exp:
            put('arm_observations',r,'effect_cluster_id',exp[r['experiment_id']]['experiment_family_id'] or r['experiment_id'],'保守地在已知试验家族内聚类')
        if not r['unit_standard'] and r['unit_reported'] and number(r['value_raw']) is not None and number(r['value_raw'])==number(r['mean_value']) and r['unit_conversion_factor'] in ('','1','1.0'):
            put('arm_observations',r,'unit_standard',r['unit_reported'],'原值等于入表值，保留原量纲')
        if not r['data_quality_code'] and r['mean_value'] and r['value_raw'] and r['data_location_type']=='table' and r['source_row_or_text']:
            put('arm_observations',r,'data_quality_code','Q1','印刷表直接抄录，仅表示来源形式')
        if pid=='A9704' and r['table_figure_id']=='Table 6' and r['outcome_id']=='SC01' and not r['outcome_name_reported']:
            put('arm_observations',r,'outcome_name_reported','soil organic carbon concentration','第 5 页表 6 原题')
    for r in ee:
        o=obs.get(r['arm_observation_id'])
        if o and r['paper_id'] in ('',pid) and o['experiment_id'] in exp:
            family=exp[o['experiment_id']]['experiment_family_id']
            if family and r['study_family_id'] in ('',o['experiment_id']):put('observation_evidence',r,'study_family_id',family,'观测与试验家族外键')
            if not r['paper_id']:put('observation_evidence',r,'paper_id',pid,'按观测主键绑定')
            if o['data_location_type'] in ('table','text'):put('observation_evidence',r,'source_kind',o['data_location_type'],'交付观测来源类别')
            elif o['data_location_type']=='figure' and r['source_kind'] in ('','figure') and r.get('digitization_id'):
                put('observation_evidence',r,'source_kind','figure_digitized' if o['mean_value'] else 'figure_pending','沿用原包读图子类型')
    for r in tables.get('digitization_log',[]):
        raw=r.get('data_file','')
        if not raw:continue
        if Path(raw).is_absolute():
            src=w/Path(raw).name
            if src.is_file() and pid in Path(raw).parts and sha(src)==sha(Path(raw)):
                rel='source_graphs/'+src.name;(dest/'source_graphs').mkdir(exist_ok=True)
                if not (dest/rel).exists():shutil.copyfile(src,dest/rel)
                put('digitization_log',r,'data_file',rel,'签名相符的同篇图点文件')
            else:raise ValueError((pid,raw))
    for t,rs in tables.items():
        ss=[s for s in specs if s['table']==t]
        for r in rs:
            for spec in ss:
                k=spec['variable']
                if k not in r:continue
                old=r[k];typ=spec['data_type']; allowed=spec['allowed_values_or_range'].split('|')
                reason=''
                if old and typ in ('number','integer') and (number(old) is None or (typ=='integer' and not number(old).is_integer())):
                    reason='非单一数值或非整数，完整原式保留在侧表';new=''
                elif old and typ=='categorical' and len(allowed)>1 and old not in allowed:
                    reason='旧枚举与原包词表对齐，保留原义';new=contract_value(k,old,allowed,r,roles)
                elif not old and k=='human_verification_status':reason='无人工复核签字';new='not_requested'
                elif not old and k=='parse_status':reason='旧回执缺解析状态';new='parsed_with_warning' if number(r['mean_value']) is not None else 'parse_failed_needs_review'
                else:continue
                if old:details.append(dict(table=t,record=r[PK[t]],field=k,first_extraction=old,delivery_value=new))
                put(t,r,k,new,reason)
    management=dest/'management_evidence.json'
    mg=read(management) if management.exists() else {'paper_id':pid,'records':[]}
    facts=[];links=[];parts=[]
    for i,item in enumerate(free,1):
        assert item['pdf_sha256']==p['pdf_sha256']
        fid=f'{pid}_REC{i:03d}';pay=json.loads(item['proposed_payload']);rid=item['record']
        ids=re.split(r'\s*[,/]\s*',rid)
        own=next((a for a in ids if a in arms),'')
        eid=next((a for a in ids if a in exp),arms.get(own,{}).get('experiment_id',''))
        oid=next((a for a in ids if a in obs),'')
        assert (eid or own) and all(a in exp or a in arms or a in obs for a in ids)
        kind=item['target'].split('.')[-1]
        facts.append(dict(fact_id=fid,paper_id=pid,experiment_id=eid,dimension=kind,value_reported=item['proposed_value'],amount=pay.get('amount',pay.get('n','')),unit=pay.get('unit',''),period=pay.get('period_or_crop',item['scope']),source_page=item['source_page'],source_quote=item['receipt_wording'],pdf_sha256=p['pdf_sha256'],basis=item['review'],observation_id=oid))
        for arm in [a for a in ids if a in arms] or ['']:
            links.append(dict(paper_id=pid,fact_id=fid,experiment_id=eid,arm_id=arm,arm_observation_id=oid))
        for j,op in enumerate(pay.get('operations',[]),1):parts.append(dict(paper_id=pid,fact_id=fid,operation=j,**op))
        if 'n' in pay:
            r=exp[eid]
            assert next(x for x in rows(base/'experiments.csv') if x['experiment_id']==eid)['replicate_units']==item['existing_core']
            put('experiments',r,'replicate_units',pay['n'],'已核旧回执的重复数表达；独立性另验')
        details.append(dict(table='experiments' if not own else 'treatment_arms',record=own or eid,field=item['from_field'],first_extraction=item['receipt_wording'],delivery_value=item['proposed_value'],fact_id=fid))
    mg['scoped_recovery_facts']=facts;mg['recovery_links']=links;mg['recovery_operations']=parts
    save(management,mg);save(detailfile,details)
    for t,rs in tables.items():
        if rs:write(dest/(t+'.csv'),rs)
    save(dest/'offline_adapter_changes.json',edits)
    return tables,details,mg,edits
