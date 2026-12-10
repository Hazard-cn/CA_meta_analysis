"""Offline byte-integrity receipts. No credential paths are opened."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import subprocess
from .util import ROOT, RUN, STEP2, CODE, PAIRING_REPORT, PAIRING_RUNS, read, write, sha256
from .identity_sources import ARCHIVE, INDEX, POOL, FACTS

def snapshot(paths):
    paths=sorted({str(Path(p).resolve()) for p in paths if Path(p).is_file()})
    # Reject secrets before opening files, including unexpected manifest entries.
    paths=[p for p in paths if not any(t in Path(p).name.casefold() for t in ('credential','api_key','api-key','.env','secret'))]
    with ThreadPoolExecutor(max_workers=4) as pool:
        hashes=dict(zip(paths,pool.map(sha256,paths)))
    tags=subprocess.run(['git','show-ref','--tags'],cwd=ROOT,capture_output=True,text=True,check=True).stdout
    return {'files':hashes,'git_tags':tags,'files_hashed':len(hashes),'scope':'all production files; selected prior run trees; all indexed figure results; all catalogue/native/table/PDF inputs for selected papers'}

def baseline(identities):
    paths=[POOL,INDEX,FACTS,ARCHIVE/'paper_catalog.json',ROOT/'.orca-team/specs/pairing-ocr-claude-final.md']
    paths.extend((ROOT/'production_extraction').rglob('*'))
    paths.extend(RUN.rglob('*')); paths.extend(STEP2.rglob('*'))
    for run in identities.facts['table_runs']:
        for paper in run['papers']:
            p=paper.get('observations_file')
            if p:paths.extend(Path(p).parent.rglob('*'))
    for paper in identities.index['papers']:
        paths.append(Path(paper['paper_path'])/'paper_status.json')
        for fig in paper['figures']:paths.append(fig['source_result_path'])
    # All source-bearing files of every selected development paper, never OCR writes.
    ids=set(identities.facts['intersections']['d'])|set(identities.facts['dev30_ids'])|set(identities.facts['table_paper_ids'])
    ids.update(f['paper_id'] for f in identities.facts['figures'] if f['source_branch'] in ('A','B'))
    for pid in ids:
        p=identities.resolve(pid)
        for a in p['identity']['archive']:
            folder=ARCHIVE/a['directory']
            paths.extend(folder.rglob('*.json'));paths.extend(folder.rglob('*.html'));paths.extend(folder.rglob('*.txt'));paths.append(folder/'source.pdf')
        for pool in p['identity']['pool']:paths.append(pool['pdf_path'])
    return snapshot(paths)

def verify(before):
    after=snapshot(before['files'])
    changed=[p for p,h in before['files'].items() if after['files'].get(p)!=h]
    return {'files_checked':len(before['files']),'changed_files':changed,'changed_count':len(changed),
            'git_tags_unchanged':after['git_tags']==before['git_tags'],'passed':not changed and after['git_tags']==before['git_tags']}

if __name__=='__main__':
    import argparse,shutil
    from .identity_sources import IdentitySources
    parser=argparse.ArgumentParser();parser.add_argument('--verify',action='store_true');args=parser.parse_args()
    dest=PAIRING_REPORT/'protected_inputs_before.json'
    if args.verify:
        result=verify(read(dest));write(PAIRING_REPORT/'protected_inputs_after.json',result);print(result)
    else:
        if dest.exists():raise SystemExit('Baseline already exists; refusing replacement')
        back=PAIRING_RUNS/'code_before';back.mkdir(parents=True,exist_ok=True)
        for f in CODE.rglob('*.py'):
            t=back/f.relative_to(CODE);t.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(f,t)
        result=baseline(IdentitySources());write(dest,result);print({'files_hashed':result['files_hashed']})
