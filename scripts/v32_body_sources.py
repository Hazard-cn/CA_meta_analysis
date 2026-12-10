"""Stable body-line references: the program copies quotes instead of the model."""
import copy
import re
from pathlib import Path
from v32_common import load,digest

def index_body(folder):
    path=Path(folder)/'semantic_input/body_without_accepted_tables.txt'
    rows={};page=None;number=0
    for line in path.read_text(encoding='utf-8').splitlines():
        m=re.fullmatch(r'=== PDF PAGE (\d+) ===',line)
        if m:page=int(m[1]);number=0;continue
        if page is not None and line.strip():
            sid=f'b_p{page:03d}_l{number:04d}'
            rows[sid]={'page':page,'text':line}
            number+=1
    return rows,digest(path)

def reading_text(folder):
    rows,sha=index_body(folder)
    return 'BODY SOURCE SHA256='+sha+'\n'+'\n'.join('['+key+'] '+row['text'] for key,row in rows.items())

def quoted_fragments(rows,refs):
    pages=sorted({rows[ref]['page'] for ref in refs})
    if len(pages)==1:return '\n'.join(rows[ref]['text'] for ref in refs)
    return '\n'.join(f"[PDF page {rows[ref]['page']}] {rows[ref]['text']}" for ref in refs)

def evidence_union(items):
    if not isinstance(items,list) or not items or not all(isinstance(e,dict) for e in items):
        raise ValueError('Evidence list must contain nonempty evidence objects')
    if len(items)==1:return copy.deepcopy(items[0])
    return {'page':items[0]['page'],
        'locator':' | '.join(f"p{e['page']}: {e['locator']}" for e in items),
        'quote':'\n\n'.join(f"[PDF page {e['page']}] {e['quote']}" for e in items),
        'exact_quote':False,'fields':list(dict.fromkeys(f for e in items for f in e.get('fields',[]))),
        'interpretation':'Linked source fragments; every original evidence object is preserved.',
        'evidence_set':copy.deepcopy(items)}

def validate_union(evidence):
    if 'evidence_set' not in evidence:return False
    expected=evidence_union(evidence['evidence_set'])
    if any(evidence.get(k)!=expected[k] for k in ('page','locator','quote')):
        raise ValueError('Composite evidence differs from preserved source fragments')
    return True

def expand(folder,raw):
    """Expand source references without inferring the supported scientific claim."""
    result=copy.deepcopy(raw);rows,sha=index_body(folder)
    from external_table_sources import load_packet
    package=load(Path(folder)/'semantic_input/external_tables/import_report.json')['package_sha256']
    packet=None
    def walk(value):
        nonlocal packet
        if isinstance(value,dict):
            if 'body_line_refs' in value:
                refs=value['body_line_refs']
                if not isinstance(refs,list) or not refs or any(ref not in rows for ref in refs):
                    raise ValueError('Unknown/empty body_line_refs')
                pages={rows[ref]['page'] for ref in refs}
                page=value.get('page',min(pages))
                if page not in pages:raise ValueError('Body reference page mismatch')
                value.update(page=page,quote=quoted_fragments(rows,refs),exact_quote=False,
                    body_source={'sha256':sha,'lines':refs,'pages':sorted(pages)},
                    interpretation=value.get('interpretation','')+' [Program copied exact source fragments; not a claim of contiguous prose.]')
                value.pop('body_line_refs')
            if isinstance(value.get('external_source'),dict):
                if packet is None:packet=load_packet(folder,{'external_table_package_sha256':package})
                binding=value['external_source']
                if binding.get('package_sha256',package)!=package:raise ValueError('External reference package mismatch')
                binding['package_sha256']=package
                row=packet['rows'][binding['line']];cell=row['cells'][binding['index']]
                if cell.get('slot_status')!='anchor':raise ValueError('External reference points at covered grid position')
                value.update(page=row['page'],quote=cell['verbatim_raw'],exact_quote=True)
            for item in list(value.values()):walk(item)
        elif isinstance(value,list):
            for item in value:walk(item)
    walk(result)
    return result

def validate(paper,evidence):
    binding=evidence.get('body_source')
    if binding is None:return False
    rows,sha=index_body(paper)
    if binding.get('sha256')!=sha:raise ValueError('Frozen body source hash mismatch')
    refs=binding.get('lines')
    if not isinstance(refs,list) or not refs or any(ref not in rows for ref in refs):
        raise ValueError('Unknown body source line')
    pages={rows[ref]['page'] for ref in refs}
    if evidence.get('page') not in pages or binding.get('pages',sorted(pages))!=sorted(pages):
        raise ValueError('Body evidence page mismatch')
    if evidence.get('quote')!=quoted_fragments(rows,refs):
        raise ValueError('Body evidence quote differs from exact bound fragments')
    return True
