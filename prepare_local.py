"""Isolate the local adapter and reuse an ABI-compatible PDF wheel already installed."""
from pathlib import Path
import importlib.metadata as md,json,hashlib,shutil
ROOT=Path(__file__).resolve().parents[3];CODE=Path(__file__).parent
OUT=ROOT/'reports/ocr_v160_local_20261112'
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    OUT.mkdir(exist_ok=False);vendor=OUT/'vendor';vendor.mkdir();(OUT/'checks').mkdir()
    src=ROOT/'tools/ocr20_workflow/general_v160'
    names=['geometry.py','audit.py','structure.py','tiling.py','validation.py','panels.py','region_processing.py','crop_evidence.py','run_vl_tables.py','l4_support.py','benchmark_support.py','test_general.py','test_make_rows_recovery.py','test_review_rules.py','test_v160.py']
    hashes={}
    for n in names:shutil.copyfile(src/n,CODE/n);hashes[str(src/n)]=digest(src/n)
    d=md.distribution('pymupdf');base=Path(d.locate_file(''))
    assert md.version('pymupdf')=='1.27.2.2' and 'cp310-abi3-win_amd64' in d.read_text('WHEEL')
    for name in ['pymupdf','pymupdf-1.27.2.2.dist-info']:
        shutil.copytree(base/name,vendor/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    # pytest and pluggy are pure Python. Other dependencies exist in the OCR env.
    testdeps=OUT/'testdeps';testdeps.mkdir()
    for package,modules in [('pytest',['pytest','_pytest']),('pluggy',['pluggy']),('iniconfig',['iniconfig']),('pygments',['pygments'])]:
        dist=md.distribution(package);b=Path(dist.locate_file(''))
        for module in modules:shutil.copytree(b/module,testdeps/module,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        info=next(p for p in dist.files if str(p).endswith('.dist-info/METADATA')).parts[0]
        shutil.copytree(b/info,testdeps/info)
        for p in dist.files:
            if len(p.parts)==1 and str(p).endswith('.py'):shutil.copyfile(b/p,testdeps/p)
    record={'source_hashes':hashes,'pdf_wheel_abi':'cp310-abi3-win_amd64','pymupdf_version':'1.27.2.2','old_environment_modified':False,
            'model_root':'D:/PaddleOCRVL/models','python':'D:/PaddleOCRVL/.venv/Scripts/python.exe',
            'vendor_hashes':{p.relative_to(vendor).as_posix():digest(p) for p in vendor.rglob('*') if p.is_file()}}
    (OUT/'local_environment.json').write_text(json.dumps(record,indent=2),encoding='utf-8')
    print('Isolated local code and PDF dependency prepared; existing model environment unchanged')
if __name__=='__main__':main()
