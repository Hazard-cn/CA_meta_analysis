"""Source-only semantic trial with local output expansion and exact CLI metering."""
from pathlib import Path
from datetime import datetime,timezone
import argparse,json,csv,hashlib,shutil,time
from run_extraction import prepare_batch,verify_prepared,PACKAGE
from semantic_packet import build
from metered_codex import run
from prepare_pdf import sha256

def prepare(pdfdir,output,papers):
    batch,record=prepare_batch(pdfdir,output,selected=papers,dpi=180)
    for entry in record['papers']:
        folder=batch/entry['folder'];data=build(entry['pdf'],folder/'semantic_input')
        doc=(PACKAGE/'docs/semantic_protocol.md').read_text(encoding='utf-8')
        doc+='\n\n## 合法字段与枚举（由当前codebook生成）\n'
        with (PACKAGE/'codebook/variable_codebook.csv').open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
        for table in ('papers','experiments','treatment_arms','comparisons','arm_observations'):
            doc+='\n'+table+'\n'
            for r in rows:
                if r['table']!=table:continue
                # IDs/generated provenance are local compiler responsibilities.
                if r['variable'].endswith('_id') and r['variable'] not in ('outcome_id',):continue
                doc+=r['variable']+': '+r['cn_label']+'; '+(r['allowed_values_or_range'] if r['data_type']=='categorical' else r['unit'])+'\n'
        with (PACKAGE/'codebook/outcome_ontology.csv').open(encoding='utf-8-sig',newline='') as f:
            orows=list(csv.DictReader(f))
        doc+='\n结局字典摘要（语义不一致时留空，不强制映射）\n'
        for row in orows:doc+=json.dumps({k:v for k,v in row.items() if k in ('outcome_id','outcome_domain','outcome_name_standard','outcome_metric','cn_label','definition')},ensure_ascii=False)+'\n'
        (folder/'semantic_input/protocol.md').write_text(doc,encoding='utf-8')
        prompt=(PACKAGE/'prompts/semantic_extraction_zh.md').read_text(encoding='utf-8')
        prompt+=f'\n本篇paper_id={entry["paper_id"]}\npacket_sha256={sha256(folder/"semantic_input/source_lines.json")}\n本篇目录={folder}\n'
        prompt+=f'\n编译命令（build_01若已存在则递增）：C:/Python314/python.exe {PACKAGE.as_posix()}/scripts/compile_semantics.py --paper . --plan extraction_plan.json --output build_01\n'
        (folder/'task_prompt.md').write_text(prompt,encoding='utf-8');entry['task_prompt_sha256']=sha256(folder/'task_prompt.md')
        entry['semantic_input_hashes']={p.name:sha256(p) for p in (folder/'semantic_input').iterdir() if p.is_file()}
    record['execution_route']='semantic_v284';record['prompt_sha256']=sha256(PACKAGE/'prompts/semantic_extraction_zh.md')
    (batch/'batch_preparation.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    return batch
def execute(batch):
    batch=Path(batch);record=json.loads((batch/'batch_preparation.json').read_text(encoding='utf-8-sig'))
    if record.get('execution_route')!='semantic_v284':raise ValueError('Wrong route')
    for entry in record['papers']:
        folder=batch/entry['folder'];verify_prepared(entry,folder)
        for name,d in entry['semantic_input_hashes'].items():
            if sha256(folder/'semantic_input'/name)!=d:raise ValueError('Frozen semantic input changed')
        meter=run(folder,folder/'task_prompt.md',folder/'telemetry/attempt_01',stage='source_semantics_and_local_compile',attempt_reason='fresh_source_only_trial')
        verify_prepared(entry,folder,allow_generated=True)
        for name,d in entry['semantic_input_hashes'].items():
            if sha256(folder/'semantic_input'/name)!=d:raise ValueError('Frozen semantic input changed during trial')
        builds=sorted(folder.glob('build_*/materialization.json'))
        finalization=None
        if builds and meter['usage_complete'] and meter['process_exit_code']==0:
            from finalize_semantic_output import finalize
            finalization=finalize(folder)
        result={'paper_id':entry['paper_id'],'usage':meter,'successful_builds':[str(p.parent) for p in builds],
                'finalization':finalization,'source_accuracy_verified':False,'analysis_ready':False,'status':'needs_source_audit' if builds else 'incomplete_semantic_plan'}
        (folder/'execution_result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps({'paper':entry['paper_id'],'status':result['status'],'builds':len(builds)},ensure_ascii=False),flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('--pdf-dir',type=Path);p.add_argument('--output-dir',type=Path);p.add_argument('--paper-ids',nargs='+',default=[]);p.add_argument('--prepared-dir',type=Path);p.add_argument('--execute',action='store_true');a=p.parse_args()
    batch=a.prepared_dir or prepare(a.pdf_dir,a.output_dir,a.paper_ids)
    if a.execute:execute(batch)
    else:print(batch)
if __name__=='__main__':main()
