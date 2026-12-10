import json,hashlib
from pathlib import Path
import pymupdf as fitz
from PIL import Image
from geometry import infer
from validation import validate,retry_decision

ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr31_rule_review_20261112_side'

def page_with(rows,caption=False):
    doc=fitz.open();page=doc.new_page(width=450,height=350)
    if caption:page.insert_text((30,30),'Table Caption larger than body',fontsize=11)
    for r,row in enumerate(rows):
        for c,text in enumerate(row):
            if text:page.insert_text((30+c*120,60+r*25),text,fontsize=8)
    return doc,page

def test_one_row_numeric_table_has_independent_header_evidence():
    doc,p=page_with([['Group','Value','Error'],['A','1.21','0.03']])
    g=infer(p,p.rect)
    assert g['short_table_evidence']['data_rows']==1
    assert g['geometry_reliable']
    doc.close()

def test_larger_caption_does_not_hide_smaller_body():
    doc,p=page_with([['Group','Value','Error'],['A','1.2','0.3'],['B','2.2','0.4'],['C','3.2','0.5']],True)
    g=infer(p,p.rect)
    assert len(g.get('body_rows',[]))>=3
    doc.close()

def test_scanned_table_is_capability_gap_not_ocr_error():
    doc=fitz.open();p=doc.new_page()
    d=validate('<table><tr><td>1.2</td></tr></table>',p,p.rect,image=Image.new('RGB',(100,100),'white'))
    assert d['validation_route']=='pixel_review_required'
    assert not d['automatically_confirmed_ocr_errors'] and not d['automatic_gpu_retry']
    assert d['source_accuracy_verified'] is False
    doc.close()

def test_one_row_wrong_value_is_still_flagged():
    doc,p=page_with([['Group','Value','Error'],['A','1.21','0.03']])
    d=validate('<table><tr><td>Group</td><td>Value</td><td>Error</td></tr><tr><td>A</td><td>9.21</td><td>0.03</td></tr></table>',p,p.rect)
    assert d['suspected_content_conflicts']
    assert d['native_numeric_coverage']['missing_occurrences'].get('1.21')==1
    assert not d['automatic_gpu_retry']
    doc.close()

def test_no_retry_without_hash_bound_pixel_finding():
    for review in [None,{'classification':'confirmed_ocr_error'},
        {'source_sha256':'s','ocr_sha256':'o','classification':'rule_alert_without_substantive_error_found','findings':[1],'resolution':'targeted_ocr_retry'}]:
        assert not retry_decision({},review,source_sha256='s',ocr_sha256='o')['retry']
    good={'source_sha256':'s','ocr_sha256':'o','classification':'confirmed_ocr_error','findings':[{'old':None,'source':'6.80'}],'resolution':'targeted_ocr_retry'}
    assert retry_decision({},good,source_sha256='s',ocr_sha256='o')['retry']
    assert not retry_decision({},good,source_sha256='s',ocr_sha256='different')['retry']

def test_header_ambiguity_does_not_authorize_legacy_grid_repairs():
    d=json.loads((OUT/'recheck/D020_p04_table_01/diagnostics.json').read_text())
    assert d['geometry']['body_geometry_reliable']
    assert d['geometry']['header_review_reasons']
    assert not d['geometry']['geometry_reliable']
    assert not d['legacy_diagnostics']['positional_binding']

def test_six_region_allowlist_excludes_five_scans():
    r=json.loads((OUT/'pixel_adjudication.json').read_text())['records']
    assert len(r)==31 and sum(x['retry_decision']['retry'] for x in r)==6
    scans=[x for x in r if x['paper']=='D018']
    assert len(scans)==5 and all(not x['retry_decision']['retry'] for x in scans)

def test_native_inventory_catches_missing_last_column_and_duplicates():
    for key,value in [('D020_p04_table_01','0.4324'),('D012_p09_table_01','6.80')]:
        d=json.loads((OUT/'recheck'/key/'diagnostics.json').read_text())
        assert value in d['native_numeric_coverage']['missing_occurrences']
    d=json.loads((OUT/'recheck/D012_p11_table_01/diagnostics.json').read_text())
    assert d['native_numeric_coverage']['extra_occurrences']['208']==1

def test_original_runtime_modules_are_untouched():
    originals=ROOT/'tools/ocr20_workflow/general_v150'
    hashes=json.loads((OUT/'baseline_code_hashes.json').read_text())
    assert all(hashlib.sha256((originals/name).read_bytes()).hexdigest()==sha for name,sha in hashes.items())
