import json,re
from pathlib import Path
import pytest,pymupdf
from audit import check,canonical,choose,typography_guard
from geometry import infer
from tiling import make_tiles
ROOT=Path(__file__).resolve().parents[3]
OLD=ROOT/'reports/ocr20_L4_review_20261111/extracted'
CASES=[('A5922','p03_table_01'),('A7079','p03_table_01'),('A7118','p06_table_01'),('A5784','p05_table_01'),('A5922','p08_table_01'),('A5922','p08_table_02')]
def source(paper,region):
    m=json.loads((OLD/paper/'targets.json').read_text(encoding='utf-8'));t=next(t for t in m['targets'] if t['id']==region)
    with pymupdf.open(OLD/paper/'source.pdf') as d:g=infer(d[t['pdf_page']-1],t['source_bbox_points'],t['orientation']['rotation_clockwise'])
    raw=(OLD/paper/region/'raw_table.html').read_text(encoding='utf-8');return g,raw,t
@pytest.mark.parametrize('paper,region',CASES)
def test_infers_without_manual_geometry(paper,region):
    g,raw,t=source(paper,region);assert g['geometry_reliable'],g['reasons']
    result=check(raw,g)
    if paper=='A5922' and region=='p03_table_01':assert 'source_year_sequence_mismatch' in result['issues']
    if paper=='A7079':assert any(d['row']==7 and d['column']==5 for d in result['differences'])
    if paper=='A5784':assert not g['native_text_usable'] and g['invalid_glyph_count']>0
def test_blank_zero_and_marker_are_distinct():
    assert canonical('')!=canonical('0')
    assert canonical('MP<sup>z</sup>')!=canonical('MP<sup>2</sup>')
    assert canonical('u.d.l.')!=canonical('0')
def test_hidden_text_cannot_be_used_as_visible_evidence():
    doc=pymupdf.open();p=doc.new_page();p.insert_text((40,60),'1992 1993 1996',render_mode=3)
    assert not infer(p,p.rect)['geometry_reliable']
def test_conflicting_retry_does_not_override_source_aligned_cell():
    g={'geometry_reliable':True,'rows':1,'columns':1,'cells':[{'row':0,'column':0,'rowspan':1,'colspan':1,'html':'1.2','body':True}]}
    good='<table><tr><td>1.2</td></tr></table>';bad=good.replace('1.2','2.1')
    assert choose(good,bad,g)[0]==good
def test_no_document_specific_constants_in_runtime_modules():
    for name in ['geometry.py','audit.py','tiling.py','structure.py']:
        text=(Path(__file__).parent/name).read_text(encoding='utf-8')
        assert not re.search(r'A\d{4}|source_grid\.json|geometry_profile',text)
def test_repeated_headers_split_date_panels_without_manual_rows(tmp_path):
    from PIL import Image
    g,raw,t=source('A7118','p06_table_01')
    image=OLD/'A7118/page_06/p06_table_01_crop.png'
    tiles,reason=make_tiles(image,g,tmp_path)
    assert [t['global_rows'] for t in tiles]==[list(range(5)),list(range(5,10))]
def test_spanning_section_names_do_not_block_wide_table_splitting(tmp_path):
    g,raw,t=source('A5922','p03_table_01')
    tiles,reason=make_tiles(OLD/'A5922/page_03/p03_table_01_crop.png',g,tmp_path)
    assert len(tiles)>1 and all(t['expected_columns']<g['columns'] for t in tiles)
    assert sorted(set(c for t in tiles for c in t['global_columns']))==list(range(g['columns']))
def test_marker_repair_cannot_change_subscript_identity_or_unit_power():
    for source,bad in [('N<sub>160</sub><sup>z</sup>','N<sub>180</sub><sup>x</sup>'),('11gkg<sup>-1</sup><sup>a</sup>','11gkg<sup>-2</sup><sup>b</sup>')]:
        cells=[{'row':0,'column':i,'rowspan':1,'colspan':1,'html':s,'text':canonical(s),'body':True} for i,s in enumerate([source,'2','3'])]
        g={'geometry_reliable':True,'rows':1,'columns':3,'cells':cells}
        raw='<table><tr><td>'+bad+'</td><td>2</td><td>3</td></tr></table>'
        result,changes=typography_guard(raw,g)
        assert not changes
def test_sparse_cells_keep_their_column_and_zero_is_not_blank():
    doc=pymupdf.open();page=doc.new_page()
    values=[['Treatment','1992','2000'],['A','1.2','5.6'],['B','1.4',''],['C','1.8','2.9'],['D','','3.1']]
    for r,row in enumerate(values):
        for c,text in enumerate(row):
            if text:page.insert_text((40+c*150,50+r*25),text,fontsize=12)
    g=infer(page,[25,30,500,170],dpi=200)
    assert g['geometry_reliable'] and g['columns']==3
    assert next(c['text'] for c in g['cells'] if c['row']==2 and c['column']==2)==''
def test_truncated_html_is_not_accepted_by_parser_recovery():
    from audit import parse
    with pytest.raises(ValueError):parse('<table><tr><td>1.2</td>')
def test_fewer_conflicts_cannot_hide_worse_text_in_an_existing_conflict():
    cells=[{'row':0,'column':i,'rowspan':1,'colspan':1,'html':s,'text':s,'body':True} for i,s in enumerate(['A?name','5','6'])]
    g={'geometry_reliable':True,'rows':1,'columns':3,'cells':cells}
    a='<table><tr><td>Aname</td><td>8</td><td>6</td></tr></table>'
    b='<table><tr><td>A</td><td>5</td><td>6</td></tr></table>'
    assert choose(a,b,g)==(a,'retry_changed_unresolved_conflict_text')
def test_false_superscript_statistical_letter_returns_to_visible_baseline():
    cells=[{'row':0,'column':i,'rowspan':1,'colspan':1,'html':s,'text':s,'body':True} for i,s in enumerate(['1.25a','2','3'])]
    g={'geometry_reliable':True,'rows':1,'columns':3,'cells':cells}
    raw='<table><tr><td>1.25<sup>a</sup></td><td>2</td><td>3</td></tr></table>'
    result,changes=typography_guard(raw,g)
    assert len(changes)==1 and changes[0]['new']=='1.25a' and changes[0]['change_kind']=='marker_position_only'
def test_numeric_ocr_superscript_can_be_rejected_by_visible_letter_footnote():
    cells=[{'row':0,'column':i,'rowspan':1,'colspan':1,'html':s,'text':canonical(s),'body':True} for i,s in enumerate(['MP<sup>z</sup>','2','3'])]
    g={'geometry_reliable':True,'rows':1,'columns':3,'cells':cells}
    result,changes=typography_guard('<table><tr><td>MP<sup>2</sup></td><td>2</td><td>3</td></tr></table>',g)
    assert changes[0]['new']=='MP<sup>z</sup>'

def development_case(code,region):
    out=ROOT/'reports/ocr_general_v150_20261112'
    manifest=json.loads((out/'raw_results'/code/'targets.json').read_text())
    t=next(t for t in manifest['targets'] if t['id']==region)
    with pymupdf.open(out/'input/pdfs'/f'{code}.pdf') as doc:g=infer(doc[t['pdf_page']-1],t['source_bbox_points'],t['orientation']['rotation_clockwise'])
    raw=(out/'raw_results'/code/region/'baseline/raw_table.html').read_text()
    return g,raw

def test_empty_excess_column_is_removed_but_zero_is_not():
    from structure import repair_structure
    from audit import parse
    g,raw=development_case('D014','p03_table_01')
    fixed,changes=repair_structure(raw,g)
    assert parse(fixed)['columns']==14 and changes[0]['change_kind']=='empty_excess_columns_removed'
    altered=raw.replace('<td></td></tr>','<td>0</td></tr>',1)
    assert repair_structure(altered,g)==(altered,[])

def test_unique_whole_rows_restore_bindings_without_changing_values():
    from structure import repair_structure
    from audit import parse
    g,raw=development_case('D019','p02_table_01')
    fixed,changes=repair_structure(raw,g);p=parse(fixed)
    assert p['occupied'][2,1]['html']=='348'
    assert p['occupied'][3,1]['html']=='459'
    assert p['occupied'][4,1]['html']=='536'
    assert p['occupied'][1,0]['colspan']==8
    assert len(changes)==3
    assert repair_structure(fixed,g)==(fixed,[])

def test_ambiguous_or_missing_donor_row_cannot_be_invented():
    from structure import repair_structure
    g,raw=development_case('D019','p02_table_01')
    raw=raw.replace('<td>348</td>','<td>349</td>')
    assert repair_structure(raw,g)==(raw,[])

def test_plus_minus_format_is_normalized_without_dropping_operator():
    assert canonical(r'1.2 \pm 0.3')==canonical('1.2±0.3')
    assert canonical(r'1.2 \pm 0.3')!=canonical('1.2+0.3')
