from pathlib import Path
from datetime import datetime,timezone
import ast,json,hashlib,shutil,zipfile
ROOT=Path(__file__).resolve().parents[3];CODE=Path(__file__).parent
OUT=ROOT/'reports/ocr_v160_new10_20261112';INPUT=OUT/'input'
RUNTIME=['geometry.py','audit.py','structure.py','tiling.py','validation.py','panels.py','region_processing.py','crop_evidence.py','run_vl_tables.py','l4_support.py','benchmark_support.py','scan_new10.py','run_new10.py']
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    assert not (OUT/'new10_input_v160.zip').exists(),'Frozen package already exists'
    for n in RUNTIME:
        ast.parse((CODE/n).read_text(encoding='utf-8'));shutil.copyfile(CODE/n,INPUT/n)
    for n in ['install.py','prefetch.py','supervisor.py']:
        s=(ROOT/'reports/ocr_general_v150_20261112/input_final'/n).read_text(encoding='utf-8')
        s=s.replace('/content/ocr_general_v150','/content/ocr_v160_new10').replace('run_dev20.py','run_new10.py')
        (INPUT/n).write_text(s,encoding='utf-8');ast.parse(s)
    sums={p.relative_to(INPUT).as_posix():digest(p) for p in INPUT.rglob('*') if p.is_file() and p.name!='SHA256SUMS.json'}
    (INPUT/'SHA256SUMS.json').write_text(json.dumps(sums,indent=2))
    with zipfile.ZipFile(OUT/'new10_input_v160.zip','w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(INPUT.rglob('*')):
            if p.is_file():z.write(p,p.relative_to(INPUT).as_posix())
    with zipfile.ZipFile(OUT/'new10_input_v160.zip') as z:
        assert z.testzip() is None
        assert len([n for n in z.namelist() if n.endswith('.pdf')])==10
        assert not any('test_' in n or 'adjudication' in n or 'reference' in n for n in z.namelist())
    meta={'version':'1.6.0','frozen_at':datetime.now(timezone.utc).isoformat(),'sha256':digest(OUT/'new10_input_v160.zip'),
          'bytes':(OUT/'new10_input_v160.zip').stat().st_size,'files':len(sums),'runtime_code_sha256':{n:sums[n] for n in RUNTIME},
          'tests_passed':56,'prior_regions_replayed':31,'new_papers':10,'source_accuracy_verified':False}
    (OUT/'frozen_release.json').write_text(json.dumps(meta,indent=2));print(json.dumps({k:v for k,v in meta.items() if k!='runtime_code_sha256'}))
if __name__=='__main__':main()
