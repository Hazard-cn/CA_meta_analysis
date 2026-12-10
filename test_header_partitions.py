import pymupdf as fitz
from bs4 import BeautifulSoup
from header_partitions import repair_repeated_headers,partition_alerts
from semantic_roles import role_review


def fixture():
    d=fitz.open();p=d.new_page(width=700,height=300)
    p.insert_text((20,30),'Treatment',fontsize=10)
    p.insert_text((130,30),'Alpha',fontsize=10);p.insert_text((410,30),'Beta',fontsize=10)
    names=['Crop','Labour','Product','Amount']*2
    for i,n in enumerate(names):p.insert_text((130+i*70,50),n,fontsize=10)
    raw='<table><tr><td rowspan="2">Treatment</td><td colspan="3">Alpha</td><td colspan="5">Beta</td></tr><tr>'+''.join('<td>'+n+'</td>' for n in names)+'</tr>'
    for i in range(3):
        vals=['R'+str(i)]+[str(i*8+j+1) for j in range(8)]
        for j,v in enumerate(vals):p.insert_text(((20 if j==0 else 130+(j-1)*70),80+i*20),v,fontsize=10)
        raw+='<tr>'+''.join('<td>'+v+'</td>' for v in vals)+'</tr>'
    return d,p,raw+'</table>'


def test_source_confirmed_partition_preserves_every_body_cell():
    d,p,raw=fixture();new,changes,e=repair_repeated_headers(raw,p,p.rect)
    assert e['applied'] and changes[0]['new_spans']==[4,4]
    a=BeautifulSoup(raw,'html.parser');b=BeautifulSoup(new,'html.parser')
    assert [str(r) for r in a.find_all('tr')[1:]]==[str(r) for r in b.find_all('tr')[1:]]
    assert not partition_alerts(new);d.close()


def test_scanned_pdf_does_not_authorize_partition_guess():
    d,p,raw=fixture();empty=d.new_page();new,changes,e=repair_repeated_headers(raw,empty,empty.rect)
    assert new==raw and not changes and partition_alerts(raw);d.close()


def test_wrong_source_parent_label_abstains():
    d,p,raw=fixture();bad=raw.replace('Alpha','Gamma');new,changes,e=repair_repeated_headers(bad,p,p.rect)
    assert new==bad and not changes;d.close()


def test_prefix_match_cannot_authorize_wrong_child_literal():
    d,p,raw=fixture();bad=raw.replace('Amount','Amounts');new,changes,e=repair_repeated_headers(bad,p,p.rect)
    assert new==bad and not changes;d.close()


def test_interior_footer_schema_kept_separate():
    d,p,raw=fixture();raw=raw.replace('</table>','<tr><td>LSD</td><td colspan="3">2</td><td colspan="5">3</td></tr></table>')
    new,changes,e=repair_repeated_headers(raw,p,p.rect)
    assert new==raw and not changes and 'body_or_footer_has_independent_merged_schema' in e['abstentions'];d.close()


def test_role_hints_are_not_confirmed_errors_or_duplicated_values():
    raw='<table><tr><td>0-5</td><td>20</td><td>a</td><td>A</td><td>30</td><td>b</td><td>B</td></tr><tr><td>Mean across depth</td><td colspan="6">25</td></tr><tr><td>LSD</td><td>2</td></tr><tr><td></td><td>1</td><td>2</td><td>3</td></tr></table>'
    r=role_review(raw)
    assert [x['kind'] for x in r['alerts']]==['separate_value_and_statistical_letter_columns','unlabeled_numeric_row_requires_wrapped_cell_or_row_scope_review']
    assert all(not x['confirmed_error'] and not x['automatic_edit'] for x in r['alerts'])
    assert [x['role'] for x in r['row_roles']]==['summary_or_marginal_mean_candidate','statistical_footer_candidate']
    assert not r['expanded_cells_are_observations']
