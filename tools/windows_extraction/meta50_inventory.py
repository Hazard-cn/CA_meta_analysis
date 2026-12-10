"""Write per-paper counts, pair-level grounds and field-level follow-up with complete source IDs."""
from collections import Counter,defaultdict
from itertools import product
import re
from pathlib import Path
from meta50_adapter import H,OUT,read,save,rows,write
from meta50_gate import Audit,struct,norm,fig_num,years,known

def align_sources(left,right):
    """First match the complete strata, then look across pages and objects using preserved sampling events."""
    left=dict(left);right=dict(right);shared=left.keys() & right.keys()
    def event_map(data):
        result=defaultdict(list)
        for key,items in data.items():
            if key in shared or len(items)!=1:continue
            x=items[0];r=x['row'];event=r['sampling_event_id']
            if not known(event) or event in (r['experiment_id'],r['paper_id'],r['effect_cluster_id']):continue
            # Through unit (inclusive) these are scientific dimensions. Source page, panel and locator are provenance.
            sig=(*key[:16],key[16],event)
            result[sig].append((key,items))
        return result
    l=event_map(left);r=event_map(right)
    for event in l.keys() & r.keys():
        if len(l[event])!=1 or len(r[event])!=1:continue
        lk,lv=l[event][0];rk,rv=r[event][0]
        if lk==rk:continue
        lx,rx=lv[0],rv[0]
        if lx['g'] and rx['g'] and (lx['g'].get('outcome'),lx['g'].get('position'),lx['g'].get('panel'))!=(rx['g'].get('outcome'),rx['g'].get('position'),rx['g'].get('panel')):continue
        # Ordered matching remains local to this one pair of treatment arms.
        left.pop(lk);right.pop(rk);k=('cross_source',*event)
        left[k]=lv;right[k]=rv
    return left,right

def run(out=OUT):
    allt=[];summary=[];review=[];table_scope=[];gaps=[];coverage=[];comparisonlog=[];obslog=[]
    for p in read(H/'protocol.json')['papers']:
        pid=p['paper_id'];dest=out/'papers'/pid;a=Audit(p,dest)
        rr=[a.obs(r) for r in rows(dest/'arm_observations.csv')]
        by=defaultdict(lambda:defaultdict(list))
        for x in rr:
            r=x['row']
            obslog.append(dict(paper_id=pid,arm_observation_id=x['oid'],arm_id=r['arm_id'],family=x['scope'],source_page=x['page'],locator=x['loc'],mean_checks=' | '.join(x['reasons']),variance_checks=' | '.join(x['weights']),pdf_sha256=p['pdf_sha256']))
            if x['scope'] and r['arm_id'] in a.arm:by[r['arm_id']][x['key']].append(x)
        cmps=rows(dest/'comparisons.csv')
        contrasts={}; cc=[]
        for c in cmps:
            x,y=(a.arm.get(c[k]) for k in ('treatment_arm_id','control_arm_id'))
            if not x or not y:continue
            if x['tillage_category']=='CT' and y.get('core_design_identity') in ('RT','NT','CA_system'):x,y=y,x
            if x.get('core_design_identity') in ('RT','NT','CA_system') and y['tillage_category']=='CT':
                contrasts.setdefault((x['arm_id'],y['arm_id']),[]).append(c)
        # Include otherwise uncovered in-trial CT/CA arms with matching outcome strata in the design review.
        for t in a.arm.values():
            if t.get('core_design_identity') not in ('RT','NT','CA_system') or not t['experiment_id']:continue
            for c in a.arm.values():
                if c['tillage_category']=='CT' and c['experiment_id']==t['experiment_id'] and by[t['arm_id']].keys() & by[c['arm_id']].keys():
                    contrasts.setdefault((t['arm_id'],c['arm_id']),[])
        p_pairs=[];held=[];localgaps=[];localcoverage=[]
        for (tid,cid),declarations in contrasts.items():
            T=a.arm[tid];C=a.arm[cid]
            left,right=align_sources(by[tid],by[cid])
            matched=left.keys() & right.keys()
            for c in declarations or [{}]:
                cls,basis=struct(c,T,C,pid)
                cc.append(dict(paper_id=pid,comparison_id=c.get('comparison_id',''),treatment_arm_id=tid,control_arm_id=cid,treatment_identity=T['core_design_identity'],design_class=cls,design_basis=basis,components_changed=c.get('components_changed',''),matched_strata=len(matched)))
            # If duplicate records disagree about a contrast, keep it open.
            choices={struct(c,T,C,pid) for c in declarations or [{}]}
            cls,basis=next(iter(choices)) if len(choices)==1 else ('','多个设计声明不一致')
            comp=' | '.join(sorted(c['comparison_id'] for c in declarations))
            for key in sorted(matched,key=str):
                ts,cs=left[key],right[key]
                for t,c in product(ts,cs):
                    why=sorted(set(t['reasons']+c['reasons']))
                    if not cls:why.append(basis)
                    if len(ts)>1 or len(cs)>1:why.append('同一条件出现多个候选观测')
                    wwhy=sorted(set(t['weights']+c['weights']))
                    r=t['row']; rec=dict(paper_id=pid,comparison_id=comp,treatment_obs=t['oid'],control_obs=c['oid'],experiment_id=r['experiment_id'],study_family_id=a.exp.get(r['experiment_id'],{}).get('experiment_family_id',''),treatment_arm_id=tid,control_arm_id=cid,contrast=cls,design_basis=basis,family=t['scope'],outcome=r['outcome_name_reported'],metric=r['outcome_metric'],crop=t['crop'],period=t['year'],timepoint=r['timepoint_within_year'],depth_cm=t['depth'],unit=t['unit'],treatment_mean=t['mean'],control_mean=c['mean'],treatment_sd=t['sd'],control_sd=c['sd'],treatment_error_type=t['ty'],control_error_type=c['ty'],treatment_n=t['n'],control_n=c['n'],treatment_page=t['page'],control_page=c['page'],treatment_locator=t['row']['source_row_or_text'] or t['loc'],control_locator=c['row']['source_row_or_text'] or c['loc'],table_figure_id=r['table_figure_id'],pdf_sha256=p['pdf_sha256'],shared_control_id=cid,sampling_event_id=r['sampling_event_id'],unweighted=int(not why),weighted=int(not why and not wwhy),mean_hold=' | '.join(why),weight_hold=' | '.join(wwhy))
                    rec.update(outcome_id=t['key'][1],outcome=rec['outcome'] or r['outcome_name_standard'],method=r['measurement_method'],treatment_error_reported=t['err'],control_error_reported=c['err'],treatment_n_evidence=t['nproof'],control_n_evidence=c['nproof'],treatment_graph_field=t['g'].get('id',''),control_graph_field=c['g'].get('id',''),graph_caption=t['asset'].get('caption',''),source_format=r['data_location_type'])
                    rec.update(control_table_figure_id=c['row']['table_figure_id'],control_source_format=c['row']['data_location_type'],matching_basis='共同采样事件和计量维度' if key[0]=='cross_source' else '同层及来源对象')
                    if not why:p_pairs.append(rec)
                    else:held.append(rec)
                    if cls and not ('同一条件出现多个候选观测' in why):
                        for x in (t,c):
                            fg=x['f'];g=x['g']
                            if x['row']['outcome_id']=='GH03' and 'ranged from' in norm(x['row']['source_row_or_text']) and x['mean'] is None:kind='原文报告范围，缺处理均值'
                            elif '原文仅报告无显著差异' in x['reasons']:kind='原文只有显著性陈述'
                            elif x['row']['data_location_type']=='figure' and ('缺均值' in x['reasons'] or '图均值未可靠读出' in x['reasons']):kind='图中均值缺读或读数被标疑'
                            elif '缺均值' in x['reasons']:kind='交付缺均值，待判原文'
                            elif not why and ('误差类型非 SD/SE 或未定' in x['weights'] or '无可用正误差' in x['weights'] or ('图注或误差端点待核' in x['weights'] and x['f'].get('error_flag'))):
                                if fg.get('error_flag') or (g and re.search('untyped|ambiguous|not defined|not specified',norm(g.get('error','')))):kind='原图误差类型或端点待判'
                                elif x['err'] is not None:kind='有误差幅度，类型不适格或缺定义'
                                elif x['ty'] in ('SD','SE','SEM'):kind='有 SD/SE 标记，误差幅度缺读'
                                else:kind='缺 SD/SE，须区分未报告与漏提'
                            else:continue
                            localgaps.append(dict(paper_id=pid,arm_observation_id=x['oid'],arm_id=x['row']['arm_id'],field='mean' if '均值' in kind or '显著性' in kind else 'uncertainty',reason=kind,source_page=x['page'],locator=x['row']['source_row_or_text'] or x['loc'],object=x['row']['table_figure_id'],frozen_key=g.get('id',''),current_mean=x['mean'],current_error=x['err'],current_error_type=x['ty'],remaining_mean_holds=' | '.join(why),remaining_weight_holds=' | '.join(wwhy),comparison_id=comp,pdf_sha256=p['pdf_sha256']))
            if declarations:
                for k in ('treatment','control'):
                    present,other=(tid,cid) if k=='treatment' else (cid,tid)
                    present_rows,other_rows=(left,right) if k=='treatment' else (right,left)
                    for key in sorted(present_rows.keys()-other_rows.keys(),key=str):
                        for x in present_rows[key]:
                            localcoverage.append(dict(paper_id=pid,scope='单侧有观测，同层对臂未匹配',source_page=x['page'],source_object=x['loc'],key=x['oid'],counterpart_arm=other,design_class=cls,outcome=x['row']['outcome_name_reported'],period=x['year'],detail='先查对臂与时期别名，不能据此判为原文漏数'))
        # A copy of the same arm-pair/outcome sampled twice in distinct PDF sources requires reconciliation.
        duplicates=defaultdict(list)
        for r in p_pairs:
            signature=tuple(norm(r[k]) for k in ('experiment_id','treatment_arm_id','control_arm_id','outcome','metric','crop','period','timepoint','depth_cm','unit'))+(norm(r['sampling_event_id']),)
            duplicates[signature].append(r)
        for rs in duplicates.values():
            if len(rs)>1:
                for r in rs:
                    r.update(unweighted=0,weighted=0,mean_hold='同层跨来源或多面板，需判重')
                    held.append(r)
        p_pairs=[r for r in p_pairs if r['unweighted']]
        # An inventory item can identify a task without proving a readable numeric cell exists.
        used={x['g']['id']:x for x in rr if x['g']}
        table_counts=defaultdict(Counter)
        for k,g in a.grid.items():
            asset=a.assets.get(g['asset'],{})
            if 'in_scope' not in asset.get('disposition','') or g['kind'] not in ('figure','table'):continue
            if pid=='A9746' and g['asset']=='A9746_T2':
                localcoverage.append(dict(paper_id=pid,scope='已核冻结清单误定位，关闭横表补读',source_page=g['page'],source_object='第5页正文；实际表2在第7页',key=k,counterpart_arm='',design_class='',outcome=g['outcome'],period=g['position'],detail='表2刊登ANOVA，耕作事件四个处理均值在第5页正文，灌溉和降雨只给范围'))
                continue
            if g['kind']=='figure':
                f=a.fig.get(k,{})
                if k in used and used[k]['mean'] is not None and not f.get('mean_flag'):continue
                why='冻结图点无可靠均值' if not f or f.get('mean') is None or f.get('mean_flag') else '已读图点未入表'
            else:
                objectno=fig_num(asset.get('locator','')) or fig_num(asset.get('caption','')) or fig_num(g.get('panel',''))
                matches=[x for x in rr if objectno and str(x['page'])==str(g['page']) and x['row']['data_location_type']=='table' and fig_num(x['loc'])==objectno]
                tk=(g['asset'],g['page'],objectno,asset.get('caption',''))
                stat=table_counts[tk];stat['grid']+=1;stat['numeric_rows']=sum(x['mean'] is not None for x in matches);stat['empty_rows']=sum(x['mean'] is None for x in matches)
                if stat['numeric_rows']:continue
                desc=norm(asset.get('caption','')+' '+g.get('panel',''))
                if re.search(r'analysis of variance|anova|sources.of.variation|field plot operations|field operations|baseline soil properties|characteristics of the top soil',desc):
                    why='原清单是检验统计、基线或管理表，单列来源审查'
                    localcoverage.append(dict(paper_id=pid,scope=why,source_page=g['page'],source_object=asset.get('locator',''),key=k,counterpart_arm='',design_class='',outcome=g['outcome'],period=g['position'],detail=g['series']))
                    continue
                why='冻结表格在该页无可匹配数值行'
            localcoverage.append(dict(paper_id=pid,scope=why,source_page=g['page'],source_object=asset.get('locator',''),key=k,counterpart_arm='',design_class='',outcome=g['outcome'],period=g['position'],detail=g['series']))
        for (aid,page,num,caption),counts in table_counts.items():
            table_scope.append(dict(paper_id=pid,source_key=aid,source_page=page,table_number=num,caption=caption,inventory_slots=counts['grid'],delivered_numeric_rows=counts['numeric_rows'],delivered_blank_rows=counts['empty_rows'],status='已有表行，逐格完备性待核' if counts['numeric_rows'] else '无已绑定数值；按原表性质分流'))
        byfield={}
        for x in localgaps:
            k=(x['arm_observation_id'],x['field']);byfield.setdefault(k,dict(x,comparison_id=set(),remaining_mean_holds=set(),remaining_weight_holds=set()))
            for v in ('remaining_mean_holds','remaining_weight_holds','comparison_id'):byfield[k][v].add(x[v])
        for x in byfield.values():
            for v in ('remaining_mean_holds','remaining_weight_holds','comparison_id'):x[v]=' / '.join(sorted(x[v]))
        gaps.extend(byfield.values());coverage.extend(localcoverage);comparisonlog.extend(cc);allt.extend(p_pairs);review.extend(held)
        nw=sum(r['weighted'] for r in p_pairs)
        summary.append(dict(paper_id=pid,title=p['title'],observations=len(rr),unweighted_eligible=len(p_pairs),weighted_eligible=nw,unweighted_only=len(p_pairs)-nw,pure_tillage=sum(r['contrast']=='纯耕作' for r in p_pairs),joint_system=sum(r['contrast']=='联合干预' for r in p_pairs),held_observation_pairs=len(held),field_targets=len(byfield),inventory_or_unmatched=len(localcoverage),leading_holds=' | '.join(k+' ('+str(n)+')' for k,n in Counter(w for r in held for w in r['mean_hold'].split(' | ')).most_common(4))))
    for name,data in [('50篇一级总盘点',summary),('一级配对',allt),('未放行配对',review),('数值与误差逐字段',gaps),('图表与单侧待定位',coverage),('表格按来源盘点',table_scope),('逐项设计判别',comparisonlog),('逐条观测核查',obslog)]:
        write(out/(name+'.csv'),data)
    save(out/'gate_summary.json',dict(papers=len(summary),unweighted_pairs=len(allt),weighted_pairs=sum(r['weighted'] for r in allt),papers_unweighted=sum(bool(r['unweighted_eligible']) for r in summary),papers_weighted=sum(bool(r['weighted_eligible']) for r in summary),held=len(review),target_fields=len(gaps),inventory_checks=len(coverage),by_reason=dict(Counter(r['reason'] for r in gaps)),api_calls=0))
    print(read(out/'gate_summary.json'))
if __name__=='__main__':run()
