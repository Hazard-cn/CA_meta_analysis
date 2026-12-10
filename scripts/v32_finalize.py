"""Install current compiled candidates with unchanged full scientific validation."""
import argparse
from pathlib import Path
from v32_common import load,save,fingerprint,utc
from v3_pipeline import stage

def finalize(root):
    root=Path(root)
    entries={e['paper_id']:e for e in load(root/'pilot_manifest.json')['papers']}
    index=[]
    for resultpath in sorted(root.glob('extractions/*/*/result.json')):
        folder=resultpath.parent;original=load(resultpath)
        replays=sorted(folder.glob('replay_result_*.json'))
        current=load(replays[-1]) if replays else original
        item={'paper_id':folder.parent.name,'effort':folder.name,'original_status':original['status'],
              'current_status':current['status'],'build':current.get('build'),
              'error':current.get('error'),'model_calls_added':0,
              'source_accuracy_verified':False,'analysis_ready':False}
        if current['status']=='compiled':
            build=Path(current['build']);plan=load(build/'effective_semantic_plan.json')
            token=fingerprint(plan)[:12]
            try:
                destination,triage=stage(root/'deliveries'/folder.name/token,folder,build,entries[item['paper_id']],'v32')
                item.update(delivery=str(destination),triage=triage,figure_pending=plan.get('figure_pending',[]))
            except Exception as exc:
                item['delivery_error']=type(exc).__name__+': '+str(exc)[:5000]
        index.append(item)
        print(item['paper_id'],item['effort'],item['current_status'],item.get('delivery_error',''),flush=True)
    save(root/'delivery_index.json',{'created_at':utc(),'records':index,'model_calls':0,'analysis_ready':False},overwrite=True)
    return index

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--pilot',type=Path,required=True)
    finalize(p.parse_args().pilot)
