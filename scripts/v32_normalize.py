"""Remove only redundant page fields that equal independently bound source pages."""
import copy
from external_table_sources import load_packet

def source_pages(folder, plan):
    result=copy.deepcopy(plan);packet=load_packet(folder,plan);changes=[];outcomes={}
    from shared_materialize import plan_field_sets,enum_schema
    schema=enum_schema();unmapped=[]
    for table,fields,path in plan_field_sets(result):
        if not isinstance(fields,dict):continue
        for key in list(fields):
            if (table,key) not in schema:
                item={'path':path+'/'+key,'table':table,'field':key,'old_value':fields.pop(key),
                      'new_representation':'v32_unmapped_fields sidecar; not assigned to a core column',
                      'reason':'Unknown additional field retained without alias guessing; required core fields remain enforced',
                      'requires_source_audit':True}
                unmapped.append(item);changes.append(item)
    if unmapped:result['v32_unmapped_fields']=unmapped
    retained=[];rejected=[]
    for i,override in enumerate(result.get('glyph_overrides',[])):
        line=packet['rows'].get(override.get('line'),{})
        index=override.get('index')
        if line.get('origin')=='external_table' and type(index) is int and 0<=index<len(line['cells']):
            item={'path':f'/glyph_overrides/{i}','old_value':override,
                  'new_representation':'rejected_not_applied','original_source_raw':line['cells'][index]['raw'],
                  'source_page':line['page'],'reason':'Accepted OCR is immutable; continue reading the untouched original cell',
                  'requires_source_audit':True}
            rejected.append(item);changes.append(item)
        else:retained.append(override)
    result['glyph_overrides']=retained
    if rejected:result['v32_rejected_source_overrides']=rejected
    from v32_body_sources import evidence_union
    for section in ('statistics_groups','metadata_facts','management_rules','text_statistics','missing_metadata_rules'):
        for i,item in enumerate(result.get(section,[])):
            if isinstance(item.get('evidence'),list):
                original=item['evidence'];item['evidence']=evidence_union(original)
                changes.append({'path':f'/{section}/{i}/evidence','old_value':original,
                    'new_representation':'lossless linked evidence object','reason':'preserve every source while adapting list to scalar evidence interface'})
    bindings=[]
    def collect(value):
        if isinstance(value,dict):
            if isinstance(value.get('uncertainty'),dict):bindings.append(value['uncertainty'])
            for item in value.values():collect(item)
        elif isinstance(value,list):
            for item in value:collect(item)
    collect(result.get('table_groups',[]));collect(result.get('text_results',[]))
    if result.get('uncertainty_policy')=='not_reported_source_declared' and bindings and all(b.get('mode')=='not_reported' for b in bindings):
        result['v32_declared_uncertainty_absence_evidence']=copy.deepcopy(bindings)
        def remove_redundant(value,path):
            if isinstance(value,dict):
                if isinstance(value.get('uncertainty'),dict):
                    old=value.pop('uncertainty')
                    changes.append({'path':path+'/uncertainty','old_value':old,
                        'new_representation':'existing not_reported_source_declared policy',
                        'reason':'redundant absence declaration; original evidence retained here; no SD/SE created'})
                for key,item in value.items():remove_redundant(item,path+'/'+str(key))
            elif isinstance(value,list):
                for i,item in enumerate(value):remove_redundant(item,path+'/'+str(i))
        remove_redundant(result.get('table_groups',[]),'/table_groups')
        remove_redundant(result.get('text_results',[]),'/text_results')
    def remove(fields,pages,path):
        if 'source_pdf_page' not in fields or not pages:return
        value=fields['source_pdf_page']
        if any(str(p)!=str(value) for p in pages):return
        changes.append({'path':path+'/source_pdf_page','old_value':value,'new_representation':'computed from bound source rows',
                        'verified_pages':sorted(pages),'reason':'exactly redundant program-owned page; no scientific value changed'})
        fields.pop('source_pdf_page')
    for i,g in enumerate(result.get('table_groups',[])):
        pages={packet['rows'][r['line']]['page'] for r in g['rows'] if r['line'] in packet['rows']}
        if len(pages)==0 or any(r['line'] not in packet['rows'] for r in g['rows']):continue
        remove(g.get('fields',{}),pages,f'/table_groups/{i}/fields')
        for j,r in enumerate(g['rows']):
            page=packet['rows'][r['line']]['page']
            remove(r.get('fields',{}),{page},f'/table_groups/{i}/rows/{j}/fields')
            for c in g['columns']:
                outcome=c.get('outcome') or r.get('outcome') or g.get('outcome')
                if outcome:outcomes.setdefault(outcome,set()).add(page)
        for j,c in enumerate(g['columns']):
            remove(c.get('fields',{}),pages,f'/table_groups/{i}/columns/{j}/fields')
    for i,item in enumerate(result.get('text_results',[])):
        page=item.get('page')
        if type(page) is int:
            remove(item.get('fields',{}),{page},f'/text_results/{i}/fields')
            if item.get('outcome'):outcomes.setdefault(item['outcome'],set()).add(page)
    for key,pages in outcomes.items():
        if key in result.get('outcomes',{}):
            remove(result['outcomes'][key].get('fields',{}),pages,f'/outcomes/{key}/fields')
    return result,changes
