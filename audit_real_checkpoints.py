"""Read four archived production regions; verify lossless checkpoint round trip locally."""
from pathlib import Path
from guard_core import CheckpointStore,read,sha,atomic_json,verify_checkpoint


def main():
    root=Path(__file__).resolve().parents[3]
    source=Path('D:/CA_meta_analysis/reports/ocr295_v190_review_20261112/cloud_mcp/run_outputs/batches/4294fedbcfb55403075c/results')
    dest=root/'reports/recovery_guard_side_20261113/real_checkpoint_roundtrip'
    if dest.exists():raise ValueError('Keep the prior test result; use an independent destination')
    store=CheckpointStore(dest/'checkpoints');summary=read(source/'summary.json');seen=set();records=[]
    for r in summary['tables']:
        if r['paper'] in seen:continue
        seen.add(r['paper']);region=source/r['paper']/r['region'];targets=read(source/r['paper']/'targets.json')
        t=next(x for x in targets['targets'] if x['id']==r['region'])
        crop=source/r['paper']/f'page_{r["pdf_page"]:02d}'/Path(t['crop_file']).name
        expected={k:r[k] for k in ['paper','region','source_sha256','code_fingerprint','pdf_page','source_bbox_points']}
        expected['input_sha256']=sha(crop)
        expected['execution_identity']={'package_versions':summary['versions'],'legacy_archived_run':summary['code_fingerprint']}
        originals={str(p):sha(p) for p in (region/'baseline').glob('*') if p.is_file()}
        checkpoint=store.publish(region,expected);verify_checkpoint(checkpoint,expected)
        store.restore(dest/'restored',{(r['paper'],r['region']):expected})
        restored=dest/'restored/results'/r['paper']/r['region']/'baseline'
        for p in restored.iterdir():
            if sha(p)!=sha(region/'baseline'/p.name):raise ValueError('round trip bytes changed')
        if any(sha(p)!=h for p,h in originals.items()):raise ValueError('source unexpectedly changed')
        records.append({'paper':r['paper'],'region':r['region'],'checkpoint_sha256':sha(checkpoint),
            'source_files_unchanged':True,'restored_raw_bytes_equal':True,'new_model_calls':0})
        if len(records)==4:break
    if len(records)!=4:raise ValueError('expected four production regions')
    result={'passed':True,'regions':records,'new_model_calls':0,'source_accuracy_verified':False,
        'scope':'Checkpoint preservation only; no new scientific source review or live GPU test.'}
    atomic_json(dest/'verification.json',result)
    print({'passed':True,'regions':4,'new_model_calls':0})


if __name__=='__main__':main()
