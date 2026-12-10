"""Create the independent v1.6 code base from recorded local predecessors."""
from pathlib import Path
import ast, hashlib, json, shutil

ROOT = Path(__file__).resolve().parents[3]
CODE = Path(__file__).parent
OUT = ROOT/'reports/ocr_v160_new10_20261112'

def main():
    OUT.mkdir(exist_ok=False)
    (OUT/'checks').mkdir()
    side = ROOT/'reports/ocr31_rule_review_20261112_side/code'
    own = ROOT/'reports/ocr_make_rows_fix_20261112/code'
    old = ROOT/'tools/ocr20_workflow/general_v150'
    history = {}
    for folder, names in [(side, ['geometry.py','audit.py','structure.py','tiling.py','validation.py','test_review_rules.py']),
                          (own, ['test_make_rows_recovery.py']), (old, ['test_general.py'])]:
        for name in names:
            src = folder/name
            history[str(src)] = hashlib.sha256(src.read_bytes()).hexdigest()
            shutil.copyfile(src,CODE/name)
    text = (CODE/'geometry.py').read_text(encoding='utf-8')
    source = (own/'geometry.py').read_text(encoding='utf-8')
    node = next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=='make_rows')
    old_node = next(n for n in ast.parse(text).body if isinstance(n,ast.FunctionDef) and n.name=='make_rows')
    text = text.replace(ast.get_source_segment(text,old_node),ast.get_source_segment(source,node))
    text = text.replace("VERSION='1.5.1-side-review31'","VERSION='1.6.0'")
    # Formula labels (N2O, CO2, CH4) are not numeric body observations.
    text = text.replace('bool(VALUE.fullmatch(text))','bool(STRICT_VALUE.fullmatch(text))')
    (CODE/'geometry.py').write_text(text,encoding='utf-8')
    p=CODE/'validation.py';p.write_text(p.read_text(encoding='utf-8').replace("VERSION='1.5.1-side-review31'","VERSION='1.6.0'"),encoding='utf-8')
    p=CODE/'test_review_rules.py'
    s=p.read_text(encoding='utf-8').replace("OUT=Path(__file__).resolve().parents[1];ROOT=OUT.parents[1]", "ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr31_rule_review_20261112_side'")
    p.write_text(s,encoding='utf-8')
    for name in ['run_vl_tables.py','l4_support.py','benchmark_support.py']:
        src=ROOT/'reports/ocr_general_v150_20261112/input_final'/name
        shutil.copyfile(src,CODE/name);history[str(src)]=hashlib.sha256(src.read_bytes()).hexdigest()
    (OUT/'source_code_provenance.json').write_text(json.dumps(history,indent=2),encoding='utf-8')
    print('Independent v1.6 base created')

if __name__=='__main__':main()
