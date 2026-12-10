from pathlib import Path
import json,ast,zipfile,hashlib,shutil
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_general_v150_20261112';INPUT=OUT/'input_final';OLD=ROOT/'reports/ocr20_L4_20261111/runner_v140'
def subset(file,names,imports):
    source=file.read_text(encoding='utf-8');tree=ast.parse(source)
    return imports+'\n\n'+'\n\n'.join(ast.get_source_segment(source,n) for n in tree.body if isinstance(n,(ast.FunctionDef,ast.Assign)) and ((isinstance(n,ast.FunctionDef) and n.name in names) or (isinstance(n,ast.Assign) and any(getattr(x,'id','') in names for x in n.targets))))+'\n'
def main():
    INPUT.mkdir(exist_ok=True);(INPUT/'pdfs').mkdir(exist_ok=True)
    for p in (OUT/'input/pdfs').glob('*.pdf'):shutil.copyfile(p,INPUT/'pdfs'/p.name)
    shutil.copyfile(OUT/'selection_manifest.json',INPUT/'sample_manifest.json')
    for name in ['geometry.py','audit.py','tiling.py','structure.py','run_dev20.py','scan_dev20.py']:
        shutil.copyfile(Path(__file__).parent/name,INPUT/name)
    (INPUT/'run_vl_tables.py').write_text(subset(OLD/'run_vl_tables.py',{'MODEL_ASSETS','MODEL_BASE','dump','digest','orientation','prepare_models','cell_map','export_cells','crop_table','scan'},'from pathlib import Path\nfrom collections import Counter\nimport hashlib,html,csv,json,math,time,tarfile,urllib.request'),encoding='utf-8')
    (INPUT/'l4_support.py').write_text(subset(OLD/'l4_support.py',{'native_text_quality'},'import re'),encoding='utf-8')
    (INPUT/'benchmark_support.py').write_text(subset(OLD/'benchmark_support.py',{'model_precision'},'from collections import Counter\nimport math'),encoding='utf-8')
    setup=json.loads((ROOT/'reports/ocr6_L4_repair_v141/runtime_setup_sources.json').read_text(encoding='utf-8'))
    for name in ['install.py','prefetch.py','supervisor.py']:
        s=setup[name].replace('/content/ocr6_v141','/content/ocr_general_v150').replace('run_region_ocr.py','run_dev20.py')
        s=s.replace("e.MODEL_ASSETS=[x for x in e.MODEL_ASSETS if x[0]=='PaddleOCR-VL-1.6_infer']\n",'')
        # Match locally regression-tested coordinate semantics.
        s=s.replace('pymupdf==2.1','pymupdf==1.27.2.2')
        (INPUT/name).write_text(s,encoding='utf-8')
    (INPUT/'session_template.json').write_text(json.dumps({'balance_before_user_reported':139.72,'rate_cu_per_hour_user_reported':1.94,'other_sessions_user_reported':False,'balance_adjusted_user_reported':False}))
    sums={p.relative_to(INPUT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in INPUT.rglob('*') if p.is_file() and p.name!='SHA256SUMS.json'}
    (INPUT/'SHA256SUMS.json').write_text(json.dumps(sums,indent=2))
    with zipfile.ZipFile(OUT/'dev20_input_v150_final.zip','w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(INPUT.rglob('*')):
            if p.is_file():z.write(p,p.relative_to(INPUT).as_posix())
    print(json.dumps({'bytes':(OUT/'dev20_input_v150_final.zip').stat().st_size,'sha256':hashlib.sha256((OUT/'dev20_input_v150_final.zip').read_bytes()).hexdigest(),'files':len(sums)}))
if __name__=='__main__':main()
