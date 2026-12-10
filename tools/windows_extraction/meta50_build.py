"""Build a new cohort projection. Existing output directories are never replaced."""
import argparse
from collections import defaultdict
from pathlib import Path
import tempfile

from meta50_adapter import H,OUT,VERIFIED,PK,TABLES,adapt,rows,write,read,save,sha


def snapshot():
    result={}
    for w in sorted((H/'papers').glob('A*')):
        targets=list((w/'delivery'/w.name).rglob('*'))+list((w/'five_tables').glob('*.csv'))
        targets.extend(w/n for n in ('fulltext_output.json','frozen_fields.json','frozen_inventory.json','final_figures.json','source_check.json'))
        for f in targets:
            if f.is_file():result[str(f.relative_to(H))]=sha(f)
    return result

def project_tables(out):
    out.mkdir(parents=True,exist_ok=False)
    papers=read(H/'protocol.json')['papers']
    assert len(papers)==len({p['paper_id'] for p in papers})==50
    signed=snapshot();save(out/'frozen_hashes.json',signed)
    allrows=defaultdict(list);freelist=rows(VERIFIED/'48篇候选补丁预览.csv')
    assert len(freelist)==146
    for p in papers:
        pid=p['paper_id'];d=out/'papers'/pid
        tabs,det,mg,ed=adapt(p,d,[r for r in freelist if r['paper']==pid])
        for name,data in tabs.items():allrows[name].extend(data)
        for row in det:allrows['retained_field_details'].append(dict(row,paper_id=pid))
        allrows['adapter_changes'].extend(dict(r,paper_id=pid) for r in ed)
        facts=mg['scoped_recovery_facts'][:];links=mg['recovery_links'][:]
        allrows['management_operations'].extend(mg['recovery_operations'])
        arms={r['arm_id']:r for r in tabs['treatment_arms']}
        for i,v in enumerate(mg['records'],1):
            source=v.get('source') or {};fid=f'{pid}_BOUND{i:03d}';arm=v['arm_id'];eid=arms[arm]['experiment_id']
            facts.append(dict(fact_id=fid,paper_id=pid,experiment_id=eid,dimension=v['dimension'],value_reported=v.get('value_reported',''),unit=v.get('unit_reported',''),period=v.get('season_label',''),year=v.get('measurement_year',''),crop=v.get('crop_name',''),source_page=source.get('physical_page',''),source_quote=source.get('source_quote',''),pdf_sha256=source.get('source_pdf_sha256',''),basis=v['status']))
            links.append(dict(paper_id=pid,fact_id=fid,experiment_id=eid,arm_id=arm,arm_observation_id=''))
        allrows['management_evidence'].extend(facts);allrows['fact_links'].extend(links)
    for t,rs in allrows.items():write(out/'exports'/(t+'.csv'),rs)
    if snapshot()!=signed:raise ValueError('Frozen source changed during replay')
    save(out/'build_verified.json',dict(frozen_files=len(signed),frozen_files_unchanged=True,pdf_digests_checked=50,paid_api_calls=0,free_candidates=146,export_rows={k:len(v) for k,v in allrows.items()}))
def build(out):
    """Publish only after all five tables, the joined views and the gate reconcile."""
    from meta50_inventory import run
    from meta50_report import finalize
    out=Path(out).absolute()
    if out.exists():raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent,prefix='.meta50_build_') as working:
        stage=Path(working)/'release'
        project_tables(stage)
        run(stage)
        finalize(stage)
        stage.rename(out)
    print('built',out)
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--out',type=Path,default=OUT);build(ap.parse_args().out)
