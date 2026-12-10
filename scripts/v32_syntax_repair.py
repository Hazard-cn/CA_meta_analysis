"""One bounded syntax-only repair using the arm's otherwise unused repair call."""
import argparse
import json
import re
from pathlib import Path
from v32_common import load,save,digest,utc
from v32_provider import request
from v32_pipeline import source_payload
from v32_json_recovery import no_duplicates

def protected_tokens(text):
    tokens=[];i=0
    while i<len(text):
        c=text[i]
        if c.isspace() or c in '{}[]:,':i+=1;continue
        if c=='"':
            start=i;i+=1
            while i<len(text):
                if text[i]=='\\':i+=2;continue
                if text[i]=='"':i+=1;break
                i+=1
            else:raise ValueError('Unterminated string is not a punctuation-only repair')
            tokens.append(text[start:i]);continue
        match=re.match(r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null',text[i:])
        if not match:raise ValueError('Unrecognized lexical token outside JSON strings')
        tokens.append(match.group());i+=len(match.group())
    return tokens

def apply_edits(text,edits):
    if not isinstance(edits,list) or not 1<=len(edits)<=12:
        raise ValueError('Require 1 to 12 uniquely anchored edits')
    before=protected_tokens(text)
    for edit in edits:
        old,new=edit.get('old'),edit.get('new')
        if not isinstance(old,str) or not old or not isinstance(new,str) or text.count(old)!=1:
            raise ValueError('Each replacement must have exactly one nonempty old anchor')
        text=text.replace(old,new,1)
    if before!=protected_tokens(text):
        raise ValueError('Repair changed a protected string, number or literal')
    result=json.loads(text,object_pairs_hook=no_duplicates)
    if not isinstance(result,dict) or not all(isinstance(result.get(k),t) for k,t in
            [('paper',dict),('experiments',list),('outcomes',dict),('table_groups',list)]):
        raise ValueError('Repaired root does not match a semantic plan')
    return result,text

INSTRUCTION='''只修复上一条完整输出的 JSON 语法。返回 {"edits":[{"old":"唯一原片段","new":"替换片段"}]}，最多12项。
只可增删替换字符串外的逗号、冒号、括号及空白。所有字符串（包括字段名）、数值、true/false/null 必须保持字面原样与顺序；不能补写或删除数据。old 必须在依次应用后的原文中恰好出现一次，提供足够上下文。
不得重新提取、改科学判断或重写全文。无确定修复就返回空 edits。修复后仍要逐项接受本地来源校验与独立审计。
错误：'''

def run(root,papers=()):
    root=Path(root);manifest=load(root/'pilot_manifest.json')
    if len(manifest['papers'])!=10:raise ValueError('Only the frozen ten-paper pilot is permitted')
    profile=load(root/'execution_profile.json')['prompt_profile']
    prefix=(root/'fixed_prefix.txt').read_text(encoding='utf-8')
    for rp in sorted(root.glob('extractions/*/*/result.json')):
        folder=rp.parent
        if papers and folder.parent.name not in papers:continue
        call=folder/'calls/initial';usage=load(call/'usage.json')
        if usage.get('finish_reason')!='stop' or (call/'response.json').exists() or (call/'parsed_recovery.json').exists():continue
        if (folder/'calls/repair_01').exists() or (folder/'repaired_syntax_plan.json').exists():continue
        rawpath=call/'response_content.txt';raw=rawpath.read_text(encoding='utf-8')
        messages=[{'role':'system','content':prefix},{'role':'user','content':source_payload(folder,profile)},
                  {'role':'assistant','content':raw},{'role':'user','content':INSTRUCTION+json.dumps(usage.get('error'),ensure_ascii=False)}]
        patch,record=request(messages,folder.name,folder/'calls/repair_01',16384)
        receipt={'finished_at':utc(),'source_raw_sha256':digest(rawpath),'status':'failed','source_audit_required':True,
                 'original_result_preserved':True,'shared_one_repair_allowance':True}
        try:
            if patch is None:raise ValueError('Syntax repair returned no usable JSON')
            result,text=apply_edits(raw,patch.get('edits'))
            save(folder/'repaired_syntax_plan.json',result)
            receipt.update(status='syntax_recovered',edits=patch['edits'],protected_lexical_tokens_changed=False,
                           semantic_structure_still_requires_audit=True)
        except Exception as exc:receipt['error']=str(exc)
        save(folder/'syntax_repair_result.json',receipt)
        print(folder.parent.name,folder.name,receipt['status'],receipt.get('error',''),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--pilot',type=Path,required=True);p.add_argument('--papers',nargs='*',default=[])
    a=p.parse_args();run(a.pilot,a.papers)
