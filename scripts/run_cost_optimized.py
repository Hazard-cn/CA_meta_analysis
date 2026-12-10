"""Fresh extraction with compact source inputs and complete local/CLI telemetry."""
from __future__ import annotations
import argparse,json,time
from pathlib import Path
from datetime import datetime,timezone
from run_extraction import prepare_batch,verify_prepared,write_json_new,PACKAGE
from prepare_pdf import sha256
from cost_aware_io import index_source,compact_validate
from metered_codex import run

def prepare(pdf_dir,output,papers,dpi=180):
    started=time.monotonic();when=datetime.now(timezone.utc).isoformat()
    batch,record=prepare_batch(pdf_dir,output,selected=papers,dpi=dpi)
    for entry in record['papers']:
        folder=batch/entry['folder']
        index_source(Path(entry['pdf']),folder/'source_index')
        prompt=(PACKAGE/'prompts/cost_optimized_zh.md').read_text(encoding='utf-8')
        paths=json.loads((folder/'task_paths.json').read_text(encoding='utf-8-sig'))
        prompt+='\n\n## 本次路径\n'+json.dumps(paths,ensure_ascii=False,indent=2)+'\n'
        (folder/'task_prompt.md').write_text(prompt,encoding='utf-8')
        entry['task_prompt_sha256']=sha256(folder/'task_prompt.md')
        entry['source_index_hashes']={str(p.relative_to(folder/'source_index')):sha256(p) for p in (folder/'source_index').iterdir() if p.is_file()}
    record['prompt_sha256']=sha256(PACKAGE/'prompts/cost_optimized_zh.md')
    record['execution_route']='cost_optimized_v283';record['preparation_started_at_utc']=when
    record['preparation_duration_seconds']=time.monotonic()-started
    # Still within preparation, before any execution or publication as frozen inputs.
    (batch/'batch_preparation.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    return batch,record

def execute(batch,model='gpt-6.1-terra',reasoning='xhigh',tier='default'):
    batch=Path(batch).resolve(strict=True)
    record=json.loads((batch/'batch_preparation.json').read_text(encoding='utf-8-sig'))
    if record.get('execution_route')!='cost_optimized_v283':raise ValueError('Not an optimized prepared batch')
    if (batch/'execution_started.json').exists():raise FileExistsError('Do not overwrite a previous attempt')
    for entry in record['papers']:
        folder=batch/entry['folder'];verify_prepared(entry,folder)
        for name,digest in entry['source_index_hashes'].items():
            if sha256(folder/'source_index'/name)!=digest:raise ValueError('Source index changed')
    write_json_new(batch/'execution_started.json',{'started_at_utc':datetime.now(timezone.utc).isoformat(),'model':model,'reasoning':reasoning,'tier':tier,'timeout':None})
    results=[]
    for entry in record['papers']:
        folder=batch/entry['folder'];started=time.monotonic()
        meter=run(folder,folder/'task_prompt.md',folder/'telemetry'/'attempt_01',model,reasoning,tier)
        verify_prepared(entry,folder,allow_generated=True)
        for name,digest in entry['source_index_hashes'].items():
            if sha256(folder/'source_index'/name)!=digest:raise ValueError('Frozen source index changed during extraction')
        validation=compact_validate(folder,batch/f"validation_final_{entry['paper_id']}")
        result={'paper_id':entry['paper_id'],'total_execution_seconds':time.monotonic()-started,'usage':meter,
                'validation_counts':validation['issue_counts'],'structure_valid':validation['structure_valid'],
                'extraction_complete':validation['extraction_complete'],'source_accuracy_verified':False,'analysis_ready':False}
        write_json_new(folder/'execution_result.json',result);results.append(result)
    write_json_new(batch/'batch_execution.json',{'papers':results,'source_accuracy_verified':False,'analysis_ready':False})
    if not all(r['extraction_complete'] for r in results):
        from continue_cost_optimized import continue_batch
        continue_batch(batch,model,reasoning,tier)
    # Preserve the first-call record and report the actual post-continuation state.
    final=[]
    for entry in record['papers']:
        folder=batch/entry['folder']
        validation=compact_validate(folder,batch/f"validation_delivery_{entry['paper_id']}")
        attempts=[json.loads(p.read_text(encoding='utf-8')) for p in sorted((folder/'telemetry').glob('attempt_*/usage_summary.json'))]
        from metered_codex import usage_total
        usage=usage_total([u for a in attempts for u in a['raw_usage_events']])
        final.append({'paper_id':entry['paper_id'],'attempt_count':len(attempts),
                      'model_active_wall_seconds':sum(a['duration_seconds'] for a in attempts),
                      'usage':usage,'usage_complete':all(a['usage_complete'] for a in attempts),
                      'validation_counts':validation['issue_counts'],'structure_valid':validation['structure_valid'],
                      'extraction_complete':validation['extraction_complete'],
                      'source_accuracy_verified':False,'analysis_ready':False})
    write_json_new(batch/'batch_final_state.json',{'papers':final,'source_accuracy_verified':False,'analysis_ready':False})
    return final

def main():
    p=argparse.ArgumentParser(description=__doc__);s=p.add_mutually_exclusive_group(required=True)
    s.add_argument('--pdf-dir',type=Path);s.add_argument('--prepared-dir',type=Path)
    p.add_argument('--output-dir',type=Path);p.add_argument('--paper-ids',nargs='+',default=[]);p.add_argument('--dpi',type=int,default=180)
    p.add_argument('--execute',action='store_true');p.add_argument('--model',default='gpt-6.1-terra');p.add_argument('--reasoning',default='xhigh');p.add_argument('--tier',default='default')
    a=p.parse_args()
    if a.pdf_dir:
        if not a.output_dir:p.error('--output-dir required')
        batch,_=prepare(a.pdf_dir,a.output_dir,a.paper_ids,a.dpi);print(batch,flush=True)
    else:batch=a.prepared_dir
    if a.execute:
        results=execute(batch,a.model,a.reasoning,a.tier)
        # A successful CLI call is not a successful extraction contract.
        raise SystemExit(0 if all(r['extraction_complete'] and r['usage_complete'] for r in results) else 2)

if __name__=='__main__':main()
