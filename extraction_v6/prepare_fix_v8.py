"""Freeze v7 evidence before the acceptance repair; never replace prior snapshots."""
import shutil
from pathlib import Path
from .util import ROOT, PAIRING_REPORT, PAIRING_RUNS, read, write, sha256
from .protected_inputs import verify

def main():
    manifest=read(PAIRING_REPORT/'revision_manifest.json')
    assert manifest['revision_id']=='ca-pairing-ocr-20261205-v7-13e89ef55695'
    differences=[p for p,h in manifest['files'].items() if sha256(ROOT/p)!=h]
    assert not differences,differences
    archive=PAIRING_REPORT/'v7';archive.mkdir(exist_ok=False)
    for p in PAIRING_REPORT.iterdir():
        if p.is_file():shutil.copy2(p,archive/p.name)
    code=PAIRING_RUNS/'code_v7';code.mkdir(exist_ok=False)
    for rel in manifest['files']:
        p=ROOT/rel;target=code/rel;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target)
    result=verify(read(PAIRING_REPORT/'protected_inputs_before.json'))
    write(PAIRING_REPORT/'protected_inputs_v8_before.json',result)
    assert result['passed'],result
    print(result,flush=True)

if __name__=='__main__':main()
