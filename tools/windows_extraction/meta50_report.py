"""Produce joinable long views and separate source-confirmed misses from inventory suspicions."""
import json
import re
from collections import Counter,defaultdict
from pathlib import Path

import fitz
from meta50_adapter import H,OUT,PK,read,save,rows,write,sha,number
from meta50_gate import norm

def source_soc(p,obs):
    with fitz.open(stream=Path(p['source_pdf']).read_bytes(),filetype='pdf') as pdf:
        txt=pdf[4].get_text()
    assert 'Values in brackets represent the standard error (n = 4)' in txt
    h=txt[txt.index('Variable\nUnit\nMonoculture'):txt.index('Bulk density\n')]
    assert 'Monoculture\nCrop rotation\nPlough\nMinimum tillage\nPlough\nMinimum tillage' in h
    assert h.count('0–10 cm\n10–20 cm\n20–50 cm')==4
    line=txt.split('\nSOC\ng/kg\n',1)[1].split('\nC:N\n')[0]
    vals=re.findall(r'^(\d+\.\d+)\n\((\d+\.\d+)\)$',line,re.M)
    assert len(vals)==12
    lookup={}; data=[]
    for r in obs:
        if r['outcome_id']!='SC01' or not r['source_row_or_text'].startswith('SOC row,') or r['source_pdf_page']!='5':continue
        m=re.fullmatch(r'SOC row, (Mo-PL|Mo-MT|Ro-PL|Ro-MT) column, (0-10|10-20|20-50) cm block',r['source_row_or_text'])
        assert m and not r['mean_value']
        i=3*('Mo-PL','Mo-MT','Ro-PL','Ro-MT').index(m[1])+('0-10','10-20','20-50').index(m[2])
        assert i not in lookup
        lookup[i]=r['arm_observation_id']
        data.append(dict(paper_id=p['paper_id'],arm_observation_id=r['arm_observation_id'],arm_id=r['arm_id'],page=5,table='Table 2',outcome='SOC concentration',crop_system=m[1],depth_cm=m[2],printed_mean=vals[i][0],printed_SE=vals[i][1],unit='g/kg',n=4,original_heading='Values in brackets represent the standard error (n = 4).',pdf_sha256=p['pdf_sha256'],status='原件逐列还原的候选；未改写均值或通过数'))
    assert len(data)==12
    return data

def finalize(out=OUT):
    ex=out/'exports'
    fact={r['fact_id']:r for r in rows(ex/'management_evidence.csv')}
    ops=defaultdict(list)
    for x in rows(ex/'management_operations.csv'):ops[x['fact_id']].append(x)
    papers={p['paper_id']:p for p in read(H/'protocol.json')['papers']}
    eidx={}
    for t in ('papers','experiments','treatment_arms','arm_observations','comparisons'):
        rr=rows(ex/(t+'.csv'))
        for r in rr:
            k=(r['paper_id'],t,r[PK[t]])
            if k in eidx or not k[-1]:raise ValueError(('duplicate owner',k))
            eidx[k]=r
    details=[]
    for r in rows(ex/'retained_field_details.csv'):
        rec=eidx.get((r['paper_id'],r['table'],r['record']))
        if rec is None:raise ValueError(('unresolved retained detail',r))
        details.append(dict(r,experiment_id=rec.get('experiment_id',''),arm_id=rec.get('arm_id',''),arm_observation_id=rec.get('arm_observation_id',''),core_value=rec.get(r['field'],'')))
    write(ex/'retained_joined.csv',details)
    joined=[]
    for link in rows(ex/'fact_links.csv'):
        f=fact[link['fact_id']];pid=f['paper_id']
        assert pid==link['paper_id']
        for k,t in [('arm_id','treatment_arms'),('experiment_id','experiments'),('arm_observation_id','arm_observations')]:
            if link[k]:assert (pid,t,link[k]) in eidx
        arm=eidx.get((pid,'treatment_arms',link['arm_id']),{});exp=eidx.get((pid,'experiments',link['experiment_id']),{})
        for op in ops.get(f['fact_id'],[{}]):
            joined.append(dict(f,**{k:v for k,v in link.items() if k not in f},arm_label=arm.get('arm_label_reported',''),tillage_category=arm.get('tillage_category',''),study_family_id=exp.get('experiment_family_id',''),oper_index=op.get('operation',''),lower_depth=op.get('lower',''),upper_depth=op.get('upper',''),depth_unit=op.get('unit',''),bound_type=op.get('kind',''),operation_text=op.get('source_clause',''),amount_numeric=f.get('amount') or (f['value_reported'] if number(f['value_reported']) is not None else '')))
    write(ex/'management_joined.csv',joined)
    pp=rows(out/'一级配对.csv'); hh=rows(out/'未放行配对.csv');issues=rows(out/'数值与误差逐字段.csv')
    cov=rows(out/'图表与单侧待定位.csv'); designs=rows(out/'逐项设计判别.csv');summ=rows(out/'50篇一级总盘点.csv')
    soc=source_soc(papers['A9716'],rows(out/'papers/A9716/arm_observations.csv'));printed={r['arm_observation_id']:r for r in soc}
    write(out/'A9716表2原文可免费回接.csv',soc)
    targets=[];paper_notes=[];inventory=[]
    for pid,p in papers.items():
        w=H/'papers'/pid;d=out/'papers'/pid
        arms=rows(d/'treatment_arms.csv');obs={r['arm_observation_id']:r for r in rows(d/'arm_observations.csv')}
        gf=read(w/'final_figures.json'); grid={r['id']:r for r in read(w/'frozen_fields.json')};assets={r['key']:r for r in read(w/'frozen_inventory.json')['assets']}
        passed=[r for r in pp if r['paper_id']==pid];held=[r for r in hh if r['paper_id']==pid]
        lookup=defaultdict(list)
        for pair in passed+held:
            for key in ('treatment_obs','control_obs'):lookup[pair[key]].append(pair)
        for r in [i for i in issues if i['paper_id']==pid]:
            oid=r['arm_observation_id']; gg=gf.get(r['frozen_key'],{}); orig=obs[oid]
            bypair=lookup[oid];action='其他来源或设计先核';what=r['reason'];proof='';new=''
            if oid in printed:
                s=printed[oid];action='原表有数，可免费回接';proof='p5 表2表头、SOC 行、处理列和土层';new=f"{s['printed_mean']} (SE {s['printed_SE']}, n=4)"
            elif '原文只有' in what or '原文报告范围' in what:action='原文只有显著性或范围，结束该字段';proof=orig['source_row_or_text']
            elif r['field']=='mean' and gg and (gg.get('mean_flag') or gg.get('mean') is None):
                if any(x['contrast'] and set(x['mean_hold'].split(' | '))<={'图均值未可靠读出','缺均值'} for x in bypair):
                    action='图点是均值档剩余阻断，先看原图';proof='冻结点 '+r['frozen_key']+'；读图回执 '+str(gg.get('mean_status'))
            elif r['field']=='uncertainty' and any(x['unweighted']=='1' for x in bypair):
                ev=norm((grid.get(r['frozen_key']) or {}).get('error',''))
                if pid=='A9746' and r['frozen_key'] and 'fig05' in r['frozen_key']:
                    action='图注归属冲突，保留均值';proof='第 8 页图 5 的 MBC 面板，图注将误差描述为土温的 SD'
                elif gg and re.search(r'not reported|not_reported|no error bars|no visible error|no bars|no uncertainty',ev):
                    action='原清单注明无误差，保留均值';proof=ev
                elif gg and (gg.get('error_flag') or gg.get('error_status') in ('attribution_uncertain','visually_uncertain')):
                    action='均值已通过，误差线待核';proof=ev+' / '+str(gg.get('error_status'))
                elif not gg and re.search(r'no sd|not report|no (?:dispersion|uncertainty)|only.*signific|lsd|no error',norm(orig['extraction_notes'])):
                    action='旧来源记录注明缺适用误差，保留均值';proof=orig['extraction_notes']
                else:action='均值已通过，误差是否刊出待核'
            if pid=='A9712' and not gg and orig['data_location_type']=='figure':action='正文占位，先与既有图点去重'
            targets.append(dict(r,decision=action,evidence=proof,offline_candidate=new,other_requirements=' | '.join(sorted({h for x in bypair for h in x['weight_hold'].split(' | ') if '独立' in h}))))
        # Explicitly retain source problems that cannot enter the per-pair repair queue yet.
        for k,g in grid.items():
            f=gf.get(k,{})
            if f.get('error_flag') and f.get('mean_status')=='read' and not f.get('arm'):
                inventory.append(dict(paper_id=pid,frozen_key=k,page=g['page'],object=assets.get(g['asset'],{}).get('locator',''),series=g['series'],position=g['position'],mean=f.get('mean'),error_type=f.get('error_type'),reason='图点均值已有，处理绑定与误差均待核'))
        ds=[r for r in designs if r['paper_id']==pid];scopes=Counter(r['tillage_category'] for r in arms)
        ca_system=len({r['treatment_arm_id'] for r in ds if r['treatment_identity']=='CA_system'})
        paper_notes.append(dict(paper_id=pid,ct=scopes['CT'],nt=scopes['NT'],rt=scopes['RT'],ca_system_in_contrasts=ca_system,declared_ct_ca=sum(bool(r['comparison_id']) for r in ds),source_status='已有逐对入表记录' if passed else '缺明确 CT 对照' if not scopes['CT'] else '缺明确 CA 处理' if not scopes['NT']+scopes['RT']+ca_system else '无可对齐的结局或对比设计' if not held else Counter(h for x in held for h in x['mean_hold'].split(' | ')).most_common(1)[0][0]))
    write(out/'核心阻断分流.csv',targets);write(out/'均值已有但图点未绑定.csv',inventory)
    for r in summ:
        nt=next(x for x in paper_notes if x['paper_id']==r['paper_id']);r.update(nt)
        freq=Counter(x['decision'] for x in targets if x['paper_id']==r['paper_id'])
        r['confirmed_printed_missing']=freq['原表有数，可免费回接'];r['graph_mean_only_hold']=freq['图点是均值档剩余阻断，先看原图']
        r['source_disposition']=' | '.join(f'{k} ({n})' for k,n in freq.most_common())
    write(out/'50篇一级总盘点.csv',sorted(summ,key=lambda x:x['paper_id']))
    remedir={'原表有数，可免费回接','图点是均值档剩余阻断，先看原图','均值已通过，误差线待核','图注归属冲突，保留均值'}
    write(out/'优先人工或免费补读.csv',[r for r in targets if r['decision'] in remedir])
    q=read(out/'gate_summary.json')
    q.update(unweighted_only=q['unweighted_pairs']-q['weighted_pairs'],pure=sum(r['contrast']=='纯耕作' for r in pp),joint=sum(r['contrast']=='联合干预' for r in pp),by_decision=dict(Counter(r['decision'] for r in targets)),missing_arm_plus_error=len(inventory),joined_management_rows=len(joined),retained_joined=len(details))
    save(out/'gate_summary.json',q)
    cost=read(out/'build_verified.json')
    free=Counter(r['dimension'] for r in fact.values() if '_REC' in r['fact_id'])
    ranked=Counter((r['paper_id'],r['decision']) for r in targets if r['decision'] in remedir)
    ranklines='\n'.join(f'| {pid} | {route} | {count} |' for (pid,route),count in sorted(ranked.items()))
    report=f"""# 50 篇一级 Meta 核心入表盘点

{q['papers_unweighted']} 篇有可追溯且对齐的处理均值，共 {q['unweighted_pairs']} 对。{q['papers_weighted']} 篇中的 {q['weighted_pairs']} 对同时有可用的 SD 或 SE 和独立重复数。其余 {q['unweighted_only']} 对只计入无加权档。纯耕作有 {q['pure']} 对，联合干预有 {q['joint']} 对。逐篇数量、零通过的主要原因和原图补读数量见[50 篇总盘点](50篇一级总盘点.csv)。

本轮对照了 50 份原 PDF 的签名，重算了 {cost['frozen_files']} 个冻结输入的文件哈希。新增提取 API 请求为 0。未制作 v3.1 全量审计侧表。[逐对数值和依据](一级配对.csv)另存了原文页、行列或图点、原单位、误差类型、原始误差和换算后的 SD。

## 哪些字段值得再看

下表按论文和字段去重。同一个对照可能服务多个配对。图点被标疑只证明当前缺可靠读数，能否补回需看原图。

| 论文 | 处理意见 | 字段数 |
| --- | --- | ---: |
{ranklines}

A9716 第 5 页表 2 的栏序是单作翻耕、单作少耕、轮作翻耕、轮作少耕，每组按 0–10、10–20、20–50 cm 展开。SOC 行逐列有均值、括号内 SE 和 n=4。12 个均值以及对应的 SE 单列在[原表回接候选](A9716表2原文可免费回接.csv)，这些候选尚未计入已通过数量。A9746 第 5 页给出耕作事件的四个均值，实际表 2 在第 7 页，内容是方差分析。该文第 8 页图 5 给 MBC 绘了误差线，图注却把误差说成土温的 SD。

[核心字段分流](核心阻断分流.csv)保留了原文仅报告范围或显著性、旧记录注明未给适用误差、尚待判断是否刊出误差、共干预或独立重复仍待核的项目。[图点缺少处理绑定](均值已有但图点未绑定.csv)单列已有均值但不能归臂的结果，含 A9704 图 3 中 CT/C 和 NT/C 两个 SE。按后两份清单单独补一条误差线，未必能新增一对加权记录。

## 一级验收口径

以有来源的 CT 与 NT、RT 或明确命名的 CA 系统为比较单位。纯耕作与联合干预分别编码。共同处理按试验设计和已记录的肥料、覆盖、作物等因子核对。A9746 在升温和不升温两层内分别配对，保留秸秆和基施氮的组合差异。跨来源记录允许以唯一的共同采样事件和相同计量口径配对。一个处理层里有多个无法区分的候选时保留待核。

均值档检查试验与处理外键、作物或轮作范围、时期、必要的土层、结局口径和单位。印刷表检查原 PDF 对应表段的数值及行列记录。正文检查页内数值与提取引文。图形检查冻结清单、可定位的面板区域、处理归属、原页图号、数值以及读图回执状态。含冲突、无数值、未定层位或来源不清的记录保留在[未放行对比](未放行配对.csv)。全篇审计文件和非核心管理槽位不参与此门禁。

加权档还要求两臂误差类型与幅度可归属，独立 n 有设计依据，误差和均值单位相容。SE 换算使用 SD = SE × √n。图注冲突、边际均值的 n 未核清、误差单位无法证实等情形只保留已经合格的均值。共同对照、分季重复测量可能出现在多行。下游按论文、试验家族、采样事件和共享对照处理依赖关系。

本次检查核对的是已有记录的入表条件。原图数值沿用已保存的读图结果，未为全部图点重新做两次独立测量。对已有部分数据的表，[逐表盘点](表格按来源盘点.csv)列出冻结槽位与交付行数，不能用行数相等推定逐格提取完整。派生量、组分测量和替代指标在计量口径未单列时暂缓合并。当前范围沿用项目的主要和次要目标结局。

## 修复和下游使用

50 份新副本位于 papers。A9714 表 2 保留 54 个原表单元格、10 笔分次施氮以及 20 条处理与季节绑定。A9704 的 27 个组合名称按有证据的因子恢复。其余 48 篇回接 {free['tillage_operations']} 条耕深、{free['irrigation']} 条灌水事实及 {free['replicate_units']} 条重复数表达。复合作业保留区间及其含义，实验室重复和亚样本不自动获得加权资格。没有明确科学取值的必填字段仍可留空。

[管理事实合并视图](exports/management_joined.csv)把事实编号、试验、处理、可定位的观测、作业及上下界放在同一行。灌水事实保留时期、单位及报告原句。[原式与主表对照](exports/retained_joined.csv)同时保留原提取、当前主表值和所有者键。[交付适配更改](exports/adapter_changes.csv)逐项列出旧值、新值和依据。全部 CSV 使用 UTF-8。

在 R 中可以直接使用以下相对路径。从本报告目录执行。

```r
management <- read.csv("exports/management_joined.csv", fileEncoding="UTF-8-BOM", check.names=FALSE)
water <- subset(management, dimension == "irrigation")
pairs <- read.csv("一级配对.csv", fileEncoding="UTF-8-BOM", check.names=FALSE)
weighted_pairs <- subset(pairs, weighted == 1)
```

Stata 可用以下方式读取。主表的处理键为 paper_id 与 arm_id，试验键为 paper_id 与 experiment_id，观测键为 paper_id 与 arm_observation_id。一个事实可能对应两个处理或多道作业，统计事实数时按 fact_id 去重。分季灌水再按 period、year、crop 或绑定的观测限定适用范围。只有试验键的记录保留试验级范围。

```stata
import delimited using "exports/management_joined.csv", encoding("utf-8") varnames(1) clear
keep if dimension == "irrigation"
```
"""
    (out/'盘点说明.md').write_text(report,encoding='utf8')
    print(q)
if __name__=='__main__':finalize()
