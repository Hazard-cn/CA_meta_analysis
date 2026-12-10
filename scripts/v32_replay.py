"""Recompile already paid-for plans after local interface fixes; zero model calls."""
import argparse
from pathlib import Path
from v32_common import load, save, digest, fingerprint, utc
from v32_pipeline import try_build, bind_plan, PACKAGE

def latest_plan(folder):
    final=folder/'final_plan.json'
    if final.exists(): return final
    replays=sorted(folder.glob('replay_result_*.json'))
    if replays:
        original=Path(load(replays[0])['source_plan'])
        if original.exists():return original
    for name in ('plan_02.json','plan_01.json'):
        if (folder/name).exists():return folder/name
    syntax=folder/'repaired_syntax_plan.json'
    if syntax.exists():return syntax
    recovered=folder/'calls/initial/parsed_recovery.json'
    return recovered if recovered.exists() else folder/'calls/initial/response.json'

def replay(root):
    root=Path(root)
    compiler={name:digest(PACKAGE/'scripts'/name) for name in
              ['compile_semantics.py','shared_materialize.py','v32_source_evidence.py','v32_pipeline.py','v32_preflight.py','v32_normalize.py','v32_body_sources.py']}
    for resultpath in sorted(root.glob('extractions/*/*/result.json')):
        folder=resultpath.parent
        planpath=latest_plan(folder)
        if not planpath.exists(): continue
        key=fingerprint({'compiler':compiler,'source_plan':digest(planpath)})
        previous=sorted(folder.glob('replay_result_*.json'))
        if previous and load(previous[-1]).get('key')==key: continue
        number=max([int(p.stem.split('_')[1]) for p in folder.glob('plan_[0-9][0-9].json')] or [0])+1
        try:
            plan=bind_plan(load(planpath),folder)
            built,error=try_build(folder,plan,number)
        except Exception as exc:
            built=None;error={'type':type(exc).__name__,'message':str(exc)[:12000]}
        value={'key':key,'compiler_fingerprints':compiler,'source_plan':str(planpath),'source_plan_sha256':digest(planpath),
               'status':'compiled' if built else 'compile_failed','build':str(built) if built else None,
               'error':error,'model_calls':0,'scientific_values_changed':False,'program_owned_fields_may_be_normalized':True,'finished_at':utc(),
               'source_accuracy_verified':False,'analysis_ready':False}
        save(folder/f'replay_result_{len(previous)+1:02d}.json',value)
        print(resultpath.parent.parent.name,folder.name,value['status'],str(error)[:400],flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--pilot',type=Path,required=True)
    replay(p.parse_args().pilot)
