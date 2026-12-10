from pathlib import Path
import pytest,pymupdf as fitz
from validation import numeric_inventory,retry_decision
from geometry import is_value
from panels import split_panels,save_panels
from region_processing import process_region
from crop_evidence import bounded_crop_box

@pytest.mark.parametrize('a,b',[('-1.2','1.2'),('>40','40'),('≤0.05','0.05'),('1e-3','1e3'),('±2','2')])
def test_numeric_coverage_retains_signs_operators_exponents(a,b):
    assert numeric_inventory(a)!=numeric_inventory(b)

def test_numeric_equivalent_operator_markup():
    assert numeric_inventory('<td>&lt;= 0.05</td>')==numeric_inventory('≤0.05')
    assert numeric_inventory('−1.2')==numeric_inventory('-1.2')

@pytest.mark.parametrize('label',['N2O','CO2','CH4'])
def test_chemical_header_is_not_data(label):assert not is_value(label)

def test_statistical_prefix_and_units_still_count():
    assert is_value('a0.84') and is_value('12kg')

def test_panel_roundtrip_has_separate_shapes(tmp_path):
    raw='<table><tr><td>1</td><td>2</td></tr></table><table><tr><td>3</td></tr></table>'
    assert len(split_panels(raw))==2
    rows=save_panels(raw,tmp_path)
    assert [r['columns'] for r in rows]==[2,1]

@pytest.mark.parametrize('raw',['<table><tr><td>1</td></tr>','<table><tr><td><table></table></td></tr></table>'])
def test_broken_panels_are_rejected(raw):
    with pytest.raises(ValueError):split_panels(raw)

def test_multipanel_pipeline_does_not_invent_source_binding():
    doc=fitz.open();p=doc.new_page()
    raw='<table><tr><td>1</td></tr></table><table><tr><td>2</td></tr></table>'
    r=process_region(raw,p,p.rect,source_sha256='s')
    assert r['candidate']==raw and not r['changes']
    assert r['validation']['panel_count']==2 and not r['retry_decision']['retry']
    assert r['validation']['validation_route']=='multiple_panels_require_separate_binding'

def test_crop_expansion_recovers_touched_glyph_and_is_bounded():
    doc=fitz.open();p=doc.new_page(width=300,height=200);p.insert_text((50,60),'Header',fontsize=12)
    r,ev=bounded_crop_box(p,[49,54,100,63],72)
    assert r.y0<52 and r.y0>=46 and ev['touched_glyphs']>0
    assert r in p.rect

def test_crop_clamps_to_page():
    doc=fitz.open();p=doc.new_page(width=300,height=200)
    r,_=bounded_crop_box(p,[-4,-5,301,204],72)
    assert list(r)==list(p.rect)

def test_cpu_pipeline_keeps_unverified_numeric_difference():
    doc=fitz.open();p=doc.new_page(width=400,height=200)
    for row,values in enumerate([['Group','Value','Error'],['A','1.21','0.03']]):
        for col,value in enumerate(values):p.insert_text((30+col*100,40+row*25),value,fontsize=10)
    raw='<table><tr><td>Group</td><td>Value</td><td>Error</td></tr><tr><td>A</td><td>9.21</td><td>0.03</td></tr></table>'
    r=process_region(raw,p,p.rect,source_sha256='s')
    assert '9.21' in r['candidate']
    assert r['validation']['suspected_content_conflicts'] and not r['retry_decision']['retry']

def test_runtime_modules_have_no_reviewed_answers():
    import re
    for name in ['geometry.py','audit.py','validation.py','panels.py','region_processing.py','crop_evidence.py']:
        text=(Path(__file__).parent/name).read_text(encoding='utf-8')
        assert not re.search(r'[ADN]\d{3,4}_p\d|pixel_adjudication|final_review\.json',text)
