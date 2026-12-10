"""Offline, uniquely determined punctuation repair of a complete JSON response.

Never repairs truncated generations, quotes, strings, numbers or duplicate keys.
At most three punctuation edits outside strings, adjacent to parser errors, are
permitted in a bounded search; equally minimal valid candidates must agree.
"""
import argparse
import json
from pathlib import Path
from v32_common import canonical, digest, load, save, utc

def no_duplicates(pairs):
    out={}
    for key,value in pairs:
        if key in out: raise ValueError('Duplicate JSON key: '+key)
        out[key]=value
    return out

def bounded_punctuation(text,max_edits=3):
    states=[(text,[])];seen={text}
    for depth in range(max_edits+1):
        valid={};next_states=[]
        for candidate,edits in states:
            try:
                obj=json.loads(candidate,strict=False,object_pairs_hook=no_duplicates)
                if (isinstance(obj,dict) and isinstance(obj.get('paper'),dict) and
                    isinstance(obj.get('experiments'),list) and isinstance(obj.get('outcomes'),dict) and
                    isinstance(obj.get('table_groups'),list)):
                    valid.setdefault(canonical(obj),(obj,edits))
                continue
            except json.JSONDecodeError as error:pos=error.pos
            except ValueError:continue
            if depth==max_edits:continue
            outside=set();inside=False;escaped=False
            for i,char in enumerate(candidate):
                if not inside:outside.add(i)
                if inside and escaped:escaped=False;continue
                if inside and char=='\\':escaped=True;continue
                if char=='"':inside=not inside
            if not inside:outside.add(len(candidate))
            for index in (pos-1,pos,pos+1):
                if index not in outside or not 0<=index<=len(candidate):continue
                trials=[('',c) for c in ',}]']
                if index<len(candidate) and candidate[index] in ',}]':trials.append((candidate[index],''))
                for old,new in trials:
                    revised=candidate[:index]+new+candidate[index+len(old):]
                    if revised in seen:continue
                    try:json.loads(revised,strict=False,object_pairs_hook=no_duplicates)
                    except json.JSONDecodeError as err:
                        if err.pos<=pos:continue
                    except ValueError:continue
                    seen.add(revised)
                    next_states.append((revised,edits+[{'character_offset_in_current_text':index,'old':old,'new':new}]))
        if valid:
            return next(iter(valid.values())) if len(valid)==1 else (None,[])
        if len(next_states)>64:return None,[]
        states=next_states
        if not states:break
    return None,[]

def recover(text):
    try:
        return json.loads(text,object_pairs_hook=no_duplicates), []
    except json.JSONDecodeError as error:
        pos=error.pos
        if error.msg.startswith('Invalid control character'):
            try:
                obj=json.loads(text,strict=False,object_pairs_hook=no_duplicates)
                if isinstance(obj,dict) and {'paper','experiments','outcomes','table_groups'}<=set(obj):
                    return obj,[{'kind':'escape_literal_control_characters','decoded_characters_changed':False,
                                 'first_character_offset':pos}]
            except ValueError:
                pass
    except ValueError:
        return None, []
    outside=set();inside=False;escaped=False
    for i,char in enumerate(text):
        if not inside:outside.add(i)
        if inside and escaped: escaped=False;continue
        if inside and char=='\\':escaped=True;continue
        if char=='"':inside=not inside
    if not inside:outside.add(len(text))
    candidates={}
    for index in range(max(0,pos-4),min(len(text),pos+4)+1):
        if index not in outside:continue
        trials=[('',char) for char in ',:{}[]']
        if index<len(text) and text[index] in ',:{}[]':trials.append((text[index],''))
        for old,new in trials:
            revised=text[:index]+new+text[index+len(old):]
            try:
                obj=json.loads(revised,object_pairs_hook=no_duplicates)
                if not isinstance(obj,dict) or not {'paper','experiments','outcomes','table_groups'}<=set(obj):continue
            except (ValueError,TypeError):continue
            candidates.setdefault(canonical(obj),(obj,{'character_offset':index,'old':old,'new':new}))
    if not candidates:return bounded_punctuation(text)
    if len(candidates)!=1:return None,[]
    obj,edit=next(iter(candidates.values()))
    return obj,[edit]

def run(root):
    for path in Path(root).glob('extractions/*/*/calls/initial/usage.json'):
        info=load(path);folder=path.parent
        if info.get('finish_reason')!='stop' or (folder/'response.json').exists() or (folder/'parsed_recovery.json').exists():continue
        source=folder/'response_content.txt'
        obj,edits=recover(source.read_text(encoding='utf-8'))
        record={'source_sha256':digest(source),'edits':edits,'recovered':obj is not None,
                'model_calls':0,'strings_and_numbers_changed':False,'original_request_still_invalid':True,'at':utc()}
        existing=list(folder.glob('syntax_recovery*.json'))
        target=folder/('syntax_recovery.json' if not existing else f'syntax_recovery_{len(existing)+1:02d}.json')
        save(target,record)
        if obj is not None:save(folder/'parsed_recovery.json',obj)
        print(str(folder),record['recovered'],edits,flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--pilot',type=Path,required=True)
    run(p.parse_args().pilot)
