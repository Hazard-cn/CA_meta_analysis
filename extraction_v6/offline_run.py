"""Normal entry point's offline execution. Reads cached evidence only."""
import sys,time,copy
from pathlib import Path
from unittest.mock import patch
from .util import read,write,sha256,PROVISIONAL,PAIRING_REPORT,PAIRING_RUNS,allowed
from .identity_sources import IdentitySources
from .replay_ingest import ingest as replay, inventory_at,select_replay
from .ocr_interpreter import interpret
from .figure_ingest import ingest as figures
from .assembly import assemble,CORE
from .legacy.assembly_io import csv_write
from .offline import network_denied

def execute(args):
    out=allowed(Path(args.run_dir))
    if not out.is_relative_to(PAIRING_RUNS.resolve()):raise ValueError('Offline bulk outputs must be under the authorized D-drive run root')
    if (out/'run_manifest.json').exists():raise ValueError('Completed run exists; select a fresh run directory')
    start=time.monotonic();calls=[];status=[];combined={k:[] for k in CORE};allpairs=[];missing=[]
    def no_provider(*a,**kw):calls.append('blocked');raise AssertionError('Provider disabled in offline mode')
    from .transport import PaidTerra
    with network_denied() as attempts,patch.object(PaidTerra,'__init__',no_provider):
        code_hashes={str(Path(m.__file__).resolve()):sha256(m.__file__) for name,m in list(sys.modules.items()) if name.startswith('extraction_v6') and getattr(m,'__file__',None) and Path(m.__file__).suffix=='.py'}
        launch=Path(__file__).with_name('launch.py').resolve()
        code_hashes[str(launch)]=sha256(launch)
        identities=IdentitySources(args.figure_index);papers=identities.manifest(read(args.manifest))
        write(out/'identity_alias_map.json',{alias:sorted(hashes) for alias,hashes in sorted(identities.aliases.items())})
        if args.strict_dev30_policy and len(papers)!=30:raise ValueError('Strict Dev-30 policy requires exactly 30 unique PDFs')
        write(out/'input_manifest.json',{'papers':[{k:v for k,v in p.items() if k!='identity'} for p in papers],
              'source_manifest_path':str(Path(args.manifest).resolve()),'source_manifest_sha256':sha256(args.manifest)})
        for paper in papers:
            folder=out/'papers'/paper['paper_id'];bundle=identities.bundle(paper);write(folder/'source_bundle.json',bundle)
            mode=args.table_mode;replayfolder=select_replay(paper)
            saved_inv,invpath=inventory_at(replayfolder) if replayfolder else (None,None)
            if mode=='auto_prefer_replay':mode='replay_observations' if replayfolder else 'interpret_ocr'
            if mode=='replay_observations':inv,rows,tlog=replay(paper,bundle)
            else:inv,rows,tlog=interpret(paper,bundle,saved_inv)
            inv,frows,flog=figures(paper,bundle,inv,args.figure_tier);rows.extend(frows)
            # Retain identity and artifact receipts independently of assembly.
            write(folder/'input_observations.json',rows);write(folder/'frozen_inventory.json',{'inventory':inv,**PROVISIONAL})
            core,pairs=assemble(paper['paper_id'],inv,rows,folder)
            write(folder/'table_interpretation_flags.json',tlog);write(folder/'figure_ingestion_log.json',flog)
            write(folder/'ledger.json',{'provider_calls':0,'network_attempts':0,'spend_usd':0,'input_mode':mode,
                  'raw_n_imputed':False,'raw_sd_imputed':False,**PROVISIONAL})
            review=[{'observation_id':r['arm_observation_id'],'code':c,'reason':r.get('flag_reasons',{}).get(c)} for r in rows for c in r.get('flag_codes',[])]
            csv_write(folder/'review_queue.csv',review,fields=None if review else ['observation_id','code','reason'])
            for name in CORE:combined[name].extend(core[name])
            allpairs.extend(pairs)
            summary={'paper_id':paper['paper_id'],'pdf_sha256':paper['pdf_sha256'],'input_mode':mode,'table_status':tlog['status'],
                     'figure_status':flog['status'],'table_rows':sum(r['data_location_type']=='table' for r in rows),'figure_rows':sum(r['data_location_type']=='figure' for r in rows),'indexed_figure_rows':len(frows),'replay_rows':len(rows)-len(frows) if mode=='replay_observations' else 0,'pairs':len(pairs),
                     'table_count':len(tlog.get('tables',bundle['assets'])),'table_status_counts':dict(__import__('collections').Counter(t['status'] for t in tlog.get('tables',[]))),
                     'figure_counts':flog.get('counts',{}),'source_accuracy_verified':False,'analysis_ready':False}
            status.append(summary)
            if not rows or any(t.get('status') in ('flagged','partial','missing_table_ocr') for t in tlog.get('tables',[])):
                missing.append({**summary,'table_detail':str(folder/'table_interpretation_flags.json'),'figure_detail':str(folder/'figure_ingestion_log.json')})
            print(paper['paper_id']+f': tables={summary["table_rows"]} figures={len(frows)} pairs={len(pairs)}',flush=True)
        for name in CORE:csv_write(out/'five_core_tables'/(name+'.csv'),combined[name],fields=None if combined[name] else ['paper_id'])
        write(out/'pairs.json',allpairs);write(out/'paper_status_summary.json',status);csv_write(out/'paper_status_summary.csv',status)
        write(out/'unalignable_or_missing_records.json',missing)
    protected=read(PAIRING_REPORT/'protected_inputs_before.json')
    # Every consumed source must either be baseline protected or explicitly receipted.
    write(out/'protected_inputs_sha256.json',{'baseline_path':str(PAIRING_REPORT/'protected_inputs_before.json'),
        'baseline_sha256':sha256(PAIRING_REPORT/'protected_inputs_before.json'),'source_hashes':identities.inputs})
    manifest={'execution_mode':'offline','command':sys.argv,'input_manifest_sha256':sha256(out/'input_manifest.json'),
        'table_mode':args.table_mode,'figure_tier':args.figure_tier,'figure_index':args.figure_index,'papers':len(papers),'observations':len(combined['observations']),
        'pairs':len(allpairs),'provider_calls':len(calls),'network_attempts':len(attempts),'spend_usd':0,'seconds':time.monotonic()-start,
        'source_accuracy_verified':False,'analysis_ready':False,'output_pairs_sha256':sha256(out/'pairs.json'),
        'runtime_code_sha256':code_hashes,'runtime_code_unchanged':all(sha256(p)==h for p,h in code_hashes.items())}
    write(out/'run_manifest.json',manifest)
    return 0
