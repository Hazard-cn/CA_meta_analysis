import pytest
import pymupdf as fitz
from output_checks import output_checks
from region_processing import process_region

def table(*rows):
    return '<table>'+''.join('<tr>'+''.join('<td>'+c+'</td>' for c in r)+'</tr>' for r in rows)+'</table>'

def test_duplicate_alarm_preserves_source_and_may_be_legitimate():
    raw=table(['A','1.2','-'],['A','1.2','-'])
    issues=output_checks(raw)
    assert len(issues)==1 and issues[0]['rows_zero_based']==[0,1]
    assert not issues[0]['confirmed_error'] and not issues[0]['automatic_edit']
    doc=fitz.open();page=doc.new_page()
    r=process_region(raw,page,page.rect,source_sha256='fixture')
    assert r['candidate']==raw and not r['changes']
    assert r['validation']['output_shape_alerts']==issues
    assert not r['retry_decision']['retry']

@pytest.mark.parametrize('raw',[
    table(['A','1.2','-'],['B','1.2','-']),
    table(['A','1.2','-'],['A','1.3','-']),
    table(['Group','Mean','SD'],['Group','Mean','SD']),
    table(['A','1.2','-'])+table(['A','1.2','-']),
])
def test_do_not_merge_distinct_rows_headers_or_panels(raw):
    assert output_checks(raw)==[]

def test_bad_exponent_is_reported_without_guessing_value():
    bad=table(['TOC (g kg $ ^{{-1)}} $)','2','3'])
    good=table(['TOC (g kg $ ^{{-1}} $)','2','3'])
    assert output_checks(bad)[0]['kind']=='parenthesis_inside_numeric_exponent'
    assert not output_checks(good)

def test_positive_parenthesized_footnote_is_not_unit_error():
    assert not output_checks(table(['Treatment $ ^{{1)}} $','Year','Mean']))
