"""Reuse ten high plans, request source-based semantic patches, replay locally."""
import argparse,copy,json,re,shutil
from pathlib import Path
from v32_common import load,save,digest,fingerprint,utc
from v32_pipeline import bind_plan,try_build,fixed_prefix,source_payload
from v32_replay import latest_plan
from v32_provider import request
from v32_syntax_repair import protected_tokens
from shared_materialize import apply_review,plan_field_sets
from v3_pipeline import stage

GUIDE='''本次修复既有 high 计划，正确性优先，返回 {"patches":[...],"decisions":[...]}。不重提整篇，不重新 OCR，不抄现成表格数字。
每个补丁字段为 op(add/replace/remove), path(JSON pointer), old_value(replace/remove必须逐字匹配), value(add/replace), reason, evidence。evidence 使用 body_line_refs 或 external_source，程序填原句和页码。每个补丁的 evidence 必须能支持修正。列表追加用 /-；不要移动列表索引，重复项可将 interpretation_resolved=false 并注明重复，不丢掉原始记录。
提供的 Codex 意见包含误报和待判项，不能照单全收，必须根据原文确认、拒绝或保留不确定，在 decisions 中记录。修复所有可确定的结构与科学错误，别为通过检查丢掉目标均值或误差。figure_pending 是图形待办，不要求重写 figure_pages，不读图数字化。本次图形仍待处理，不能说整篇提取完成。
数值区间不能填单一数值列，measurement_year 跨年汇总留空，以时间说明/来源旁表保存完整区间，missing_metadata_rules 按实际来源写 measurement_year/years_since_adoption 的缺失原因，不称原文未报告。n 不适用同一全局值时在独立语义中说明，不把跨年观测/子样本当独立小区。正文与表格同一结果不得生成重复 AO。
必填的 residue_management、crop_diversity_category 有确切来源则填合法值并加证据，否则保持 unclear。量、单位、处理身份、统计层级以来源为准；总碳不可无条件标成 SOC。未知结局代码可留空，不猜词典。
现已支持 number_format 放在 table_group/row/column：{"syntax":"accepted_ocr_math_v1","annotation_evidence":证据,"footnote_markers":["b"],"parenthetical_uncertainty":"SE","uncertainty_evidence":证据}。只保留实际需要的键。字母注释需引用明确 letter 的表注；独立上标脚注须列 footnote_markers 并在证据中可定位。括号中误差必须有表注给出的 SD/SE 类型。数字和原始文字完全不变，程序解析简单 LaTex ×10^{...}、± 和括号误差。普通括号数字无证据不能推定为误差。
已报告 SE/SD 而旧解析器不支持的，必须恢复 uncertainty_policy=source_linked_sd_se 和 uncertainty={mode:same_cell,type:SE/SD,unit:原单位,evidence:类型表注}，不能写 not_reported。启用该策略后每个表组/会生成观测的正文项都有误差绑定或来源支持的 not_reported。图形误差留待图形路线，不外推到正文相对对比。
不要将管理/元信息的无法确定问题包装成已知。statistic_type 必须匹配 ANOVA 与 LSD 的实际对象。范围内成本要区分边际总成本与组成，NUE/WUE 辅助分子分母保持原报口径。保持足够来源证据和所有真实未决项。可多修必要字段，避免仅修第一条而漏掉同类错误。只输出 JSON。'''

def mechanical(plan):
    p=copy.deepcopy(plan);logs=[]
    for table,fields,path in plan_field_sets(p):
        value=fields.get('planting_density')
        if isinstance(value,str) and re.fullmatch(r'\s*\d+(?:\.\d+)?\s*×\s*10\s*\^\s*[+-]?\d+\s*',value):
            from decimal import Decimal
            coefficient,power=re.split(r'\s*×\s*10\s*\^\s*',value.strip())
            if abs(int(power))>100:raise ValueError('Planting density exponent out of range')
            converted=format(Decimal(coefficient)*(Decimal(10)**int(power)),'f')
            fields['planting_density']=converted
            logs.append({'path':path+'/planting_density','old_value':value,'new_value':converted,
                         'reason':'Exact decimal expansion of scientific notation; original string and unit retained; no scientific inference'})
        for key in ('measurement_year','residue_amount_mg_ha'):
            value=fields.get(key)
            if isinstance(value,str) and re.fullmatch(r'\s*\d+(?:\.\d+)?\s*[-–−/]\s*\d+(?:\.\d+)?\s*',value):
                logs.append({'path':path+'/'+key,'old_value':value,'new_value':'',
                    'reason':'A source interval cannot be a scalar; exact interval retained in v32_field_intervals; no endpoint/mean inferred'})
                fields[key]=''
        if table=='treatment_arms' and fields.get('residue_placement')=='removed' and fields.get('residue_management')=='removed':
            logs.append({'path':path+'/residue_placement','old_value':'removed','new_value':'',
                         'reason':'Removal is already in residue_management, not a placement category. No retained-straw position is inferred.'})
            fields['residue_placement']=''
    if logs:
        retained=p.setdefault('v32_field_intervals',[])
        for item in logs:
            if item not in retained:retained.append(copy.deepcopy(item))
    for i,e in enumerate(p['experiments']):
        defaults=e.setdefault('arm_defaults',{})
        for k in ('residue_management','crop_diversity_category'):
            if not defaults.get(k):
                defaults[k]='unclear';logs.append({'path':f'/experiments/{i}/arm_defaults/{k}','old_value':None,'new_value':'unclear','reason':'Explicit unknown default; source-defined factor levels override it; no scientific category inferred'})
    return p,logs

def recover_complete_plan(oldfolder):
    # Reuse prior paid syntax edit, then test minimal closing delimiters at the
    # first known top-level section boundary. Never change data tokens.
    initial=oldfolder/'calls/initial';u=load(initial/'usage.json')
    if u['finish_reason']!='stop':raise ValueError('Truncated generation cannot be recovered')
    raw=(initial/'response_content.txt').read_text(encoding='utf8');text=raw
    patch=load(oldfolder/'calls/repair_01/response.json')
    for edit in patch['edits']:
        if text.count(edit['old'])!=1:raise ValueError('Syntax anchor is not unique')
        text=text.replace(edit['old'],edit['new'],1)
    candidates={}
    from v32_json_recovery import no_duplicates
    for prefix in ('}',']','}]',']}','}}',']]'):
        if text.count(',"samples":')!=1:raise ValueError('Ambiguous section boundary')
        proposed=text.replace(',"samples":',prefix+',"samples":',1)
        try:obj=json.loads(proposed,object_pairs_hook=no_duplicates)
        except ValueError:continue
        if not {'paper','experiments','samples','outcomes','table_groups','figure_pending'}<=set(obj):continue
        if protected_tokens(raw)!=protected_tokens(proposed):continue
        candidates[fingerprint(obj)]=(obj,{'old_paid_edits':patch['edits'],'insert_before_samples':prefix,'protected_tokens_changed':False})
    if len(candidates)!=1:raise ValueError('No unique complete-plan syntax recovery')
    return next(iter(candidates.values()))

def prepare(root,previous):
    root=Path(root);previous=Path(previous)
    old=load(previous/'pilot_manifest.json')
    if len(old['papers'])!=10:raise ValueError('Exactly ten frozen papers required')
    if not root.exists():root.mkdir(parents=True)
    if (root/'pilot_manifest.json').exists():
        if load(root/'pilot_manifest.json')['prior_campaign']!=str(previous):raise ValueError('Resume source mismatch')
    else:save(root/'pilot_manifest.json',{**old,'prepared_batch':str(root/'papers'),'prior_campaign':str(previous),
        'audit_reference_root':str(previous.parent),'repair_mode':'high_only','created_at':utc(),'full_library_run':False})
    if not (root/'quota_snapshots.json').exists():save(root/'quota_snapshots.json',{'before_work':{'credits_balance':'64427.2549225000','ordinaryUsageAllowed':False,
         'attribution':'shared account including parent chat and other work','reset_credits_used':0}})
    if not (root/'fixed_prefix.txt').exists():(root/'fixed_prefix.txt').write_text(fixed_prefix('source_refs')+'\n'+GUIDE,encoding='utf8')
    for entry in old['papers']:
        pid=entry['paper_id'];source=previous/'extractions'/pid/'high';folder=root/'papers'/pid
        if (folder/'candidate_00.json').exists():continue
        if not folder.exists():shutil.copytree(Path(old['prepared_batch'])/pid,folder)
        chosen=latest_plan(source);recovery=None
        if chosen.exists():plan=load(chosen)
        else:plan,recovery=recover_complete_plan(source)
        if not (folder/'baseline_model_plan.json').exists():save(folder/'baseline_model_plan.json',plan)
        if not (folder/'reuse_receipt.json').exists():save(folder/'reuse_receipt.json',{'prior_folder':str(source),'source_plan':str(chosen),
             'source_plan_sha256':digest(chosen) if chosen.exists() else digest(source/'calls/initial/response_content.txt'),
             'offline_syntax_recovery':recovery,'new_extraction_calls':0,'ocr_calls':0})
        try:plan=bind_plan(plan,folder)
        except Exception as exc:
            save(folder/'baseline_binding_error.json',{'error':str(exc),'action':'Ask source-based patch to correct references; do not guess anchors'})
        plan,logs=mechanical(plan)
        save(folder/'mechanical_changes.json',logs);save(folder/'candidate_00.json',plan)
        audit=load(previous/'codex_audit'/pid/'compare/response.json')
        save(folder/'prior_audit_findings.json',[f for f in audit['findings'] if f['effort']=='high'])
    print('Prepared ten reused high plans',flush=True)

def adapt_sources(folder,plan):
    from v32_body_sources import index_body,quoted_fragments
    from v32_ocr_numbers import parse,validate_format
    from external_table_sources import load_packet
    from shared_materialize import check_source_evidence
    from numeric_contract import parse_printed_number
    p=copy.deepcopy(plan);logs=[];body,sha=index_body(folder)
    packet=load_packet(folder,{'external_table_package_sha256':load(folder/'semantic_input/external_tables/import_report.json')['package_sha256']})
    # Evidence can cite a position under a merged heading. Follow only the
    # unique frozen row/column span; never relocate a numeric observation cell.
    def anchor(binding):
        cell=packet['rows'][binding['line']]['cells'][binding['index']]
        if cell.get('slot_status')=='anchor':return binding
        matches=[]
        for line,row in packet['rows'].items():
            for col,c in enumerate(row['cells']):
                if c.get('slot_status')!='anchor':continue
                if any(c.get(k)!=cell.get(k) for k in ('origin','region_id','table_index')) or row['page']!=packet['rows'][binding['line']]['page']:continue
                if c['row_index']<=cell['row_index']<c['row_index']+c.get('rowspan',1) and col<=binding['index']<col+c.get('colspan',1):matches.append((line,col))
        if len(matches)!=1:raise ValueError('Merged evidence has no unique covering anchor')
        return {**binding,'line':matches[0][0],'index':matches[0][1]}
    def walk(v,path=''):
        if isinstance(v,dict):
            if isinstance(v.get('external_source'),dict):
                original=v['external_source'];resolved=anchor(original)
                if resolved!=original:
                    v['external_source']=resolved
                    logs.append({'path':path+'/external_source','old_value':original,'new_value':resolved,'reason':'Unique frozen merged-cell span resolves evidence heading; no mean-cell mapping changed'})
            b=v.get('body_source')
            if b:
                refs=b['lines']
                if b['sha256']!=sha or any(k not in body for k in refs):raise ValueError('Body binding drift')
                pages={body[k]['page'] for k in refs}
                if v.get('page') not in pages:raise ValueError('Body binding page drift')
                quote=quoted_fragments(body,refs)
                if v.get('quote')!=quote:
                    logs.append({'path':path+'/quote','old_value':v.get('quote'),'new_value':quote,'reason':'Copy quote from unchanged source hash and line binding; model-generated quote is not authoritative'})
                    v['quote']=quote
            for k,x in v.items():walk(x,path+'/'+str(k))
        elif isinstance(v,list):
            for i,x in enumerate(v):walk(x,path+'/'+str(i))
    walk(p)
    for item in p.get('text_results',[]):
        if not any(k in item for k in ('quote','body_line_refs','body_source','external_source')) and isinstance(item.get('evidence'),dict):
            proof=item['evidence']
            for key in ('quote','page','locator','body_source','body_line_refs','external_source','exact_quote'):
                if key in proof:item[key]=copy.deepcopy(proof[key])
            logs.append({'kind':'text_nested_evidence_to_source','locator':item.get('locator'),'source':proof})
    list_objects=[p.get('paper',{})]+p.get('experiments',[])+p.get('table_groups',[])+p.get('text_results',[])
    for section in ('outcomes','contexts','samples'):list_objects+=list(p.get(section,{}).values())
    for exp in p.get('experiments',[]):
        for factor in exp.get('factors',[]):list_objects+=factor.get('levels',[])
    for obj in list_objects:
        for key in ('evidence','arm_evidence'):
            if isinstance(obj.get(key),dict):
                obj[key]=[obj[key]];logs.append({'kind':'single_evidence_to_list','source':obj[key][0],'scientific_value_changed':False})
    for name,outcome in p.get('outcomes',{}).items():
        formula=outcome.get('formula',{})
        if formula.get('numerator') in ('grain_yield','grain_yield_rice','grain_yield_wheat'):
            original=formula['numerator'];formula['numerator']='yield';formula['numerator_reported_label']=original
            logs.append({'kind':'formula_component_enum','path':f'/outcomes/{name}/formula/numerator','old_value':original,'new_value':'yield'})
        for key in ('sample','study_setting'):
            if key in outcome.get('fields',{}):
                value=outcome['fields'][key]
                if key in outcome and outcome[key]!=value:raise ValueError('Conflicting misplaced outcome '+key)
                outcome[key]=outcome['fields'].pop(key)
                logs.append({'path':f'/outcomes/{name}/fields/{key}','old_value':value,'new_path':f'/outcomes/{name}/{key}','reason':'Known plan attribute belongs beside fields; semantic value unchanged'})
    p=bind_plan(p,folder);packet=load_packet(folder,p)
    for i,g in enumerate(p['table_groups']):
        if g.get('number_format'):continue
        raw=[packet['rows'][r['line']]['cells'][c['index']]['raw'] for r in g['rows'] for c in g['columns']]
        if all(parse_printed_number(v)['status']=='parsed' for v in raw):continue
        proofs=g.get('evidence',[]);proofs=proofs if isinstance(proofs,list) else [proofs]
        annotation=next((e for e in proofs if isinstance(e,dict) and re.search('letter',e.get('quote',''),re.I)),None)
        fmt={'syntax':'accepted_ocr_math_v1'}
        if annotation:fmt['annotation_evidence']=copy.deepcopy(annotation)
        marks=sorted({m for v in raw for m in re.findall(r'\^\s*\{([a-zA-Z]+)\}|\$\s*([a-zA-Z]+)\s*\$',v) for m in m if m})
        if marks:fmt['footnote_markers']=marks
        binding=g.get('uncertainty',{})
        if binding.get('mode')=='same_cell' and binding.get('type') in ('SD','SE','SEM'):
            fmt.update(parenthetical_uncertainty=binding['type'],uncertainty_evidence=copy.deepcopy(binding['evidence']))
        try:
            validate_format(fmt,lambda e:check_source_evidence(folder,e))
            for v in raw:parse(v,'',fmt)
        except ValueError:continue
        g['number_format']=fmt
        logs.append({'path':f'/table_groups/{i}/number_format','old_value':None,'new_value':fmt,
                     'reason':'All frozen expressions match opt-in syntax; annotation/uncertainty meanings already declared in bound source legend; no values rewritten'})
    extras=sorted({r['field'] for r in p.get('missing_metadata_rules',[]) if r['field'] in
                   ('measurement_start_date','measurement_end_date','soil_depth_top_cm','soil_depth_bottom_cm','depth_basis')})
    if extras:p['missing_metadata_fields']=extras
    p['v32_semantic_compilation']=True
    return p,logs

def apply_response(folder,response,base_plan=None):
    from v32_body_sources import expand,evidence_union
    plan=copy.deepcopy(base_plan) if base_plan is not None else load(folder/'candidate_00.json');response=copy.deepcopy(response);adapters=[]
    filtered=[]
    for item in response['patches']:
        if item=={'op':'not_used','path':'/','old_value':'','value':'','reason':'','evidence':{}}:
            adapters.append({'kind':'discard_explicit_empty_not_used_placeholder','original':item});continue
        filtered.append(item)
    response['patches']=filtered
    # A limitation keeps its composite source under evidence. Some providers
    # address the evidence_set beside it. Rebuild only this exact, known shape,
    # retaining all original fragments and using a strict whole-object replace.
    grouped={};remaining=[]
    for item in response['patches']:
        match=re.fullmatch(r'/source_limitations/(\d+)/evidence_set/-',item['path'])
        if match and item['op']=='add':
            index=int(match[1]);parent=plan['source_limitations'][index]
            if 'evidence_set' not in parent and isinstance(parent.get('evidence'),dict):
                grouped.setdefault(index,[]).append(item);continue
        remaining.append(item)
    for index,items in grouped.items():
        original=plan['source_limitations'][index]['evidence']
        fragments=original.get('evidence_set',[original])+[expand(folder,x['value']) for x in items]
        combined=evidence_union(fragments)
        remaining.append({'op':'replace','path':f'/source_limitations/{index}/evidence','old_value':original,
                          'value':combined,'reason':'; '.join(x['reason'] for x in items),'evidence':combined})
        adapters.append({'kind':'limitation_evidence_set_append','original_patches':items,'new_path':remaining[-1]['path'],
                         'original_evidence_preserved':True,'scientific_value_changed':False})
    response['patches']=remaining
    for item in response['patches']:
        if item['path'].endswith('/interpretation') and item['op']=='replace':
            target=plan
            try:
                for key in item['path'][1:].split('/'):target=target[int(key)] if isinstance(target,list) else target[key]
            except (KeyError,IndexError,TypeError):target=None
            marker='[Program copied exact source fragments; not a claim of contiguous prose.]'
            if isinstance(target,str) and target.strip()==marker and str(item.get('old_value','')).strip()==marker and target!=item['old_value']:
                adapters.append({'kind':'program_annotation_outer_whitespace','path':item['path'],'old_requested':item['old_value'],'actual':target})
                item['old_value']=target
        if 'evidence' not in item:
            value=item.get('value')
            proofs=([value['evidence']] if isinstance(value,dict) and 'evidence' in value else
                    [v['evidence'] for v in value] if isinstance(value,list) and value and all(isinstance(v,dict) and 'evidence' in v for v in value) else [])
            if not proofs:raise ValueError('Patch has no source evidence: '+item['path'])
            item['evidence']=evidence_union([expand(folder,p) for p in proofs])
            adapters.append({'kind':'reuse_complete_nested_patch_evidence','path':item['path'],'scientific_value_changed':False})
        item['evidence']=expand(folder,item['evidence'])
        if item['path'].startswith('/source_limitations/') and item['op'] in ('add','replace') and isinstance(item.get('value'),dict):
            value=item['value'];refs=value.get('body_line_refs')
            if refs:
                from v32_body_sources import index_body
                rows,_=index_body(folder);pages={rows[r]['page'] for r in refs}
                if value.get('page') is not None and value['page'] not in pages and 'evidence' not in value:
                    proof=expand(folder,{'locator':value.get('locator','Source limitation')+'; linked methods fragment','body_line_refs':refs})
                    value['evidence']=evidence_union([proof,item['evidence']]);value.pop('body_line_refs')
                    adapters.append({'kind':'separate_primary_location_from_cross_page_evidence','path':item['path'],'primary_page':value['page'],'linked_pages':sorted(pages),'scientific_value_changed':False})
        if re.fullmatch(r'/metadata_facts/\d+/evidence/0/fields',item['path']) and item['op'] in ('replace','remove'):
            parent=plan['metadata_facts'][int(item['path'].split('/')[2])].get('evidence')
            if isinstance(parent,dict) and parent.get('fields')==item.get('old_value'):
                original=item['path'];item['path']=original.replace('/evidence/0/','/evidence/')
                adapters.append({'kind':'singleton_metadata_evidence_pointer','old_path':original,'new_path':item['path'],'old_value_matched':True})
        if re.fullmatch(r'/outcomes/[^/]+/formula',item['path']) and item['op'] in ('add','replace'):
            if 'evidence' not in item['value']:
                item['value']['evidence']=copy.deepcopy(item['evidence'])
                adapters.append({'kind':'copy_formula_patch_source_evidence','path':item['path']})
            if item['value'].get('numerator') in ('grain_yield','grain_yield_rice','grain_yield_wheat'):
                original=item['value']['numerator']
                item['value']['numerator']='yield'
                item['value']['numerator_reported_label']=original
                adapters.append({'kind':'formula_component_enum','path':item['path']+'/numerator','old_value':original,'new_value':'yield','reason':'Formula contract uses yield; exact crop/grain/water-content basis retained separately'})
        if re.fullmatch(r'/metadata_facts/\d+/fields',item['path']) and item['op'] in ('replace','remove'):
            parent=plan['metadata_facts'][int(item['path'].split('/')[2])]
            if 'fields' not in parent and isinstance(parent.get('evidence'),dict) and parent['evidence'].get('fields')==item.get('old_value'):
                old=item['path'];item['path']=old[:-len('/fields')]+'/evidence/fields'
                adapters.append({'kind':'metadata_evidence_field_pointer','old_path':old,'new_path':item['path'],'old_value_matched':True})
        if re.fullmatch(r'/text_results/(?:\d+|-)',item['path']) and item['op'] in ('add','replace'):
            value=item['value']
            if not any(k in value for k in ('quote','body_line_refs','external_source','body_source')):
                proof=item['evidence'];page=value.get('page',proof['page'])
                if page not in proof.get('body_source',{}).get('pages',[proof['page']]):raise ValueError('Text patch proof page differs from value page')
                for k in ('quote','body_source','external_source','exact_quote','interpretation'):
                    if k in proof:value[k]=copy.deepcopy(proof[k])
                value.setdefault('page',proof['page']);value.setdefault('locator',proof['locator'])
                adapters.append({'kind':'copy_text_patch_source_evidence','path':item['path'],'source':proof,'scientific_value_changed':False})
    response['input_plan_sha256']=fingerprint(plan)
    corrected,changes=apply_review(plan,response,folder,validate_fields=False)
    corrected,extra=mechanical(corrected);adapters.extend(extra)
    corrected,extra=adapt_sources(folder,corrected);adapters.extend(extra)
    from v32_normalize import source_pages
    corrected,extra=source_pages(folder,corrected);adapters.extend(extra)
    from shared_materialize import validate_plan_fields
    validate_plan_fields(corrected)
    return corrected,changes,adapters

def apply_saved(root,papers=()):
    root=Path(root)
    for entry in load(root/'pilot_manifest.json')['papers']:
        pid=entry['paper_id']
        if papers and pid not in papers:continue
        folder=root/'papers'/pid;responses=sorted((folder/'calls').glob('semantic_repair_*/response.json'))
        if not responses:continue
        response=responses[-1];input_path=response.parent/'input_plan.json'
        try:
            corrected,changes,adapters=apply_response(folder,load(response),load(input_path) if input_path.exists() else None)
            old=sorted(folder.glob('candidate_[0-9][0-9].json'))
            if fingerprint(load(old[-1]))==fingerprint(corrected):continue
            n=int(old[-1].stem.split('_')[1])+1
            save(folder/f'candidate_{n:02d}.json',corrected);save(folder/f'semantic_changes_{n:02d}.json',changes)
            save(folder/f'patch_interface_adapters_{n:02d}.json',adapters)
            if input_path.exists() and not (response.parent/'applied_candidate.json').exists():
                save(response.parent/'applied_candidate.json',{'path':str(folder/f'candidate_{n:02d}.json'),'sha256':fingerprint(corrected)})
            print(pid,'saved_patch_applied',len(changes),flush=True)
        except Exception as exc:print(pid,'saved_patch_failed',str(exc)[:600],flush=True)

def repair(root,papers=()):
    root=Path(root);prefix=(root/'fixed_prefix.txt').read_text('utf8')
    for entry in load(root/'pilot_manifest.json')['papers']:
        pid=entry['paper_id']
        if papers and pid not in papers:continue
        folder=root/'papers'/pid;plan=load(folder/'candidate_00.json');out=folder/'calls/semantic_repair_01'
        if (folder/'candidate_01.json').exists():continue
        messages=[{'role':'system','content':prefix},{'role':'user','content':source_payload(folder,'source_refs')},
                  {'role':'user','content':'现有计划：\n'+json.dumps(plan,ensure_ascii=False)+'\n此前审计意见：\n'+json.dumps(load(folder/'prior_audit_findings.json'),ensure_ascii=False)+
                   ('\n来源接口错误：'+json.dumps(load(folder/'baseline_binding_error.json'),ensure_ascii=False) if (folder/'baseline_binding_error.json').exists() else '')}]
        if (out/'usage.json').exists():response=load(out/'response.json') if (out/'response.json').exists() else None
        elif out.exists():raise ValueError('Interrupted request must be accounted before retry')
        else:response,_=request(messages,'high',out,65536)
        try:
            if response is None:raise ValueError('No usable patch JSON')
            corrected,changes,adapters=apply_response(folder,response)
            save(folder/'semantic_changes_01.json',changes);save(folder/'candidate_01.json',corrected)
            save(folder/'patch_interface_adapters_01.json',adapters)
            print(pid,'patched',len(changes),flush=True)
        except Exception as exc:
            save(folder/'semantic_repair_error.json',{'type':type(exc).__name__,'message':str(exc)},overwrite=True)
            print(pid,'patch_failed',str(exc)[:500],flush=True)

def retest(root,papers=()):
    root=Path(root);results=[]
    scripts=Path(__file__).parent
    code=fingerprint({p.name:digest(p) for p in scripts.glob('*.py')})
    for entry in load(root/'pilot_manifest.json')['papers']:
        pid=entry['paper_id']
        if papers and pid not in papers:continue
        folder=root/'papers'/pid;plans=sorted(folder.glob('candidate_[0-9][0-9].json'))
        if not plans or plans[-1].name=='candidate_00.json':continue
        chosen=plans[-1];key=fingerprint({'plan':digest(chosen),'code':code})
        prior=sorted(folder.glob('retest_[0-9][0-9].json'))
        if prior and load(prior[-1])['key']==key:results.append(load(prior[-1]));continue
        n=max([int(p.stem.split('_')[1]) for p in folder.glob('plan_[0-9][0-9].json')] or [0])+1
        result={'paper_id':pid,'effort':'high','key':key,'candidate':str(chosen),'candidate_sha256':digest(chosen),
                'compiler_sha256':code,'created_at':utc(),'new_model_calls':0,'source_accuracy_verified':False,'analysis_ready':False}
        try:
            built,error=try_build(folder,bind_plan(load(chosen),folder),n)
            result.update(status='compiled' if built else 'compile_failed',error=error,build=str(built) if built else None)
            if built:
                destination,triage=stage(root/'deliveries'/f'attempt_{len(prior)+1:02d}',folder,built,entry,'high_retest')
                result.update(delivery=str(destination),triage=triage,structure_valid=triage['structure_valid'])
        except Exception as exc:result.update(status='compile_failed',error={'type':type(exc).__name__,'message':str(exc)[:20000]})
        save(folder/f'retest_{len(prior)+1:02d}.json',result);results.append(result)
        print(pid,result['status'],'structure='+str(result.get('structure_valid')),str(result.get('error'))[:900],flush=True)
    all_results=[]
    for entry in load(root/'pilot_manifest.json')['papers']:
        files=sorted((root/'papers'/entry['paper_id']).glob('retest_[0-9][0-9].json'))
        if files:all_results.append(load(files[-1]))
    save(root/'retest_index.json',{'records':all_results,'full_library_run':False},overwrite=True)
    return results

def followup(root,papers,issues):
    root=Path(root)
    for pid in papers:
        if pid not in {e['paper_id'] for e in load(root/'pilot_manifest.json')['papers']}:raise ValueError('Paper outside frozen ten')
        folder=root/'papers'/pid;plans=sorted(folder.glob('candidate_[0-9][0-9].json'));base=load(plans[-1])
        n=len(list((folder/'calls').glob('semantic_repair_*')))+1;out=folder/'calls'/f'semantic_repair_{n:02d}'
        details=load(issues)[pid]
        prompt='当前计划是唯一补丁基准。逐字匹配 old_value。修复下列具体问题并复核相关来源；返回 patches 和 decisions。科学含义不确定则保留未决，不能删掉真实结果以通过检查。\n问题：'+json.dumps(details,ensure_ascii=False)+'\n当前计划：'+json.dumps(base,ensure_ascii=False)
        if plans[-1].name=='candidate_00.json':
            prompt+='\n前次未应用补丁（全部未生效，须重新判断并返回正确的完整补丁）：'+json.dumps(load(folder/'calls/semantic_repair_01/response.json'),ensure_ascii=False)
        messages=[{'role':'system','content':(root/'fixed_prefix.txt').read_text('utf8')},
                  {'role':'user','content':source_payload(folder,'source_refs')},{'role':'user','content':prompt}]
        response,usage=request(messages,'high',out,65536)
        save(out/'input_plan.json',base);save(out/'issues.json',details)
        try:
            corrected,changes,adapters=apply_response(folder,response,base)
            k=int(plans[-1].stem.split('_')[1])+1
            save(folder/f'candidate_{k:02d}.json',corrected);save(folder/f'semantic_changes_{k:02d}.json',changes)
            save(folder/f'patch_interface_adapters_{k:02d}.json',adapters)
            save(out/'applied_candidate.json',{'path':str(folder/f'candidate_{k:02d}.json'),'sha256':fingerprint(corrected)})
            print(pid,'followup_applied',len(changes),flush=True)
        except Exception as exc:
            save(out/'apply_error.json',{'error':str(exc)});print(pid,'followup_failed',str(exc),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--previous',type=Path)
    p.add_argument('--prepare',action='store_true');p.add_argument('--repair',action='store_true');p.add_argument('--retest',action='store_true');p.add_argument('--apply-saved',action='store_true');p.add_argument('--papers',nargs='*',default=[])
    p.add_argument('--followup',action='store_true');p.add_argument('--issues',type=Path)
    a=p.parse_args()
    if a.prepare:prepare(a.root,a.previous)
    if a.repair:repair(a.root,a.papers)
    if a.apply_saved:apply_saved(a.root,a.papers)
    if a.followup:followup(a.root,a.papers,a.issues)
    if a.retest:retest(a.root,a.papers)
