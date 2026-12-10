import copy
import pytest
from bs4 import BeautifulSoup
from native_recovery import recover_native_cells
from audit import canonical

def fixture():
    vals=[['Alpha','1','2','3','4'],['Beta','5','6','7','8'],['Gamma','9','10','11','12']]
    cells=[]
    for r,row in enumerate(vals):
        for c,v in enumerate(row):
            cells.append({'row':r,'column':c,'rowspan':1,'colspan':1,'html':v,'text':v,'body':True,
                'bbox':[c*50,r*20,(c+1)*50,(r+1)*20],'glyph_bbox':[c*50+5,r*20+2,c*50+30,r*20+17],
                'glyphs':[{'c':x,'size':10,'pdf_bbox':[c*50,r*20,c*50+30,r*20+17]} for x in v],
                'invalid_glyphs':False,'rare_symbol_font':False})
    g={'rows':3,'columns':5,'cells':cells,'body_rows':[0,1,2],'body_geometry_reliable':True,'native_text_usable':True,
       'invalid_glyph_count':0,'unbound_glyph_count':0,'body_alignment_fraction':1.,'header_review_reasons':[]}
    raw='<table>'+''.join('<tr>'+''.join('<td>'+x+'</td>' for x in row)+'</tr>' for row in vals)+'</table>'
    return raw,g

def test_single_missing_cell_with_neighbor_support_is_restored():
    raw,g=fixture();raw=raw.replace('<td>10</td>','')
    fixed,changes,audit=recover_native_cells(raw,g)
    # Three of four values is below the deliberately strict 80% support gate.
    assert fixed==raw and not changes and audit['abstentions']

def test_missing_one_of_five_values_is_restored_with_evidence():
    raw,g=fixture()
    for row in range(3):
        v=str(20+row);g['cells'].append({'row':row,'column':5,'rowspan':1,'colspan':1,'html':v,'text':v,'body':True,
          'bbox':[250,row*20,300,row*20+20],'glyph_bbox':[255,row*20+2,280,row*20+17],
          'glyphs':[{'c':v,'size':10,'pdf_bbox':[250,row*20,280,row*20+17]}],'invalid_glyphs':False,'rare_symbol_font':False})
    g['columns']=6
    soup=BeautifulSoup(raw,'html.parser')
    for row,tr in enumerate(soup.find_all('tr')):
        td=soup.new_tag('td');td.string=str(20+row);tr.append(td)
    raw=str(soup).replace('<td>10</td>','')
    fixed,changes,audit=recover_native_cells(raw,g)
    assert '<td>10</td>' in fixed and len(changes)==1
    assert changes[0]['source_cells'][0]['pdf_glyph_bboxes']
    assert not audit['source_accuracy_verified'] and not audit['analysis_ready']
    assert recover_native_cells(fixed,g)[0]==fixed

@pytest.mark.parametrize('field,value',[('native_text_usable',False),('body_geometry_reliable',False),('invalid_glyph_count',1),('unbound_glyph_count',1),('body_alignment_fraction',.9)])
def test_untrusted_source_abstains(field,value):
    raw,g=fixture();g[field]=value;changed=raw.replace('<td>2</td>','<td>0</td>')
    assert recover_native_cells(changed,g)[0]==changed

def test_repeated_labels_do_not_authorize_binding():
    raw,g=fixture()
    for c in g['cells']:
        if c['column']==0:c['html']=c['text']='Repeated'
    raw=raw.replace('Alpha','Repeated').replace('Beta','Repeated').replace('Gamma','Repeated').replace('<td>2</td>','')
    assert not recover_native_cells(raw,g)[1]

def test_nonmonotonic_labels_abstain_instead_of_sorting_values():
    raw,g=fixture();raw=raw.replace('Alpha','TEMP').replace('Beta','Alpha').replace('TEMP','Beta')
    assert recover_native_cells(raw,g)[0]==raw

def test_major_disagreement_is_not_overwritten():
    raw,g=fixture();raw=raw.replace('<td>9</td>','<td>109</td>').replace('<td>10</td>','<td>110</td>')
    assert recover_native_cells(raw,g)[0]==raw

def test_absent_native_text_never_becomes_zero():
    raw,g=fixture();g['native_text_usable']=False
    assert recover_native_cells(raw.replace('<td>9</td>','<td></td>'),g)[1]==[]

def test_middle_dot_only_changes_comparison_when_convention_repeated():
    from number_comparison import comparison_inventory
    table='<table><tr>'+''.join('<td>'+x+'</td>' for x in ['2·90','3·10','1·55','0·15','0·13','0·10'])+'</tr></table>'
    result=comparison_inventory(table)
    assert result['middle_dot_decimal_comparison'] and '2.90' in result['inventory']
    assert not comparison_inventory('<td>2·3</td>')['middle_dot_decimal_comparison']

def test_source_leading_zero_literal_remains_uninterpreted():
    from number_comparison import source_literal_alerts
    out=source_literal_alerts('<td>0004*</td>')
    assert out[0]['source_literal']=='0004*' and out[0]['normalized_value'] is None

def test_printable_but_non_numeric_source_glyph_cannot_replace_missing_marker():
    raw,g=fixture()
    for c in g['cells']:
        if c['row']==1 and c['column']==2:c['html']=c['text']='e'
    raw=raw.replace('<td>6</td>','<td>–</td>')
    fixed,changes,_=recover_native_cells(raw,g)
    assert fixed==raw and not changes

@pytest.mark.parametrize('literal',['67.l b','85l0 ab','1O.3','851O','123I','1.2.3','5kg2'])
def test_locator_numeric_classification_cannot_authorize_ambiguous_literal_edits(literal):
    from native_recovery import _literal_safe_for_recovery
    assert not _literal_safe_for_recovery(literal)
    raw,g=fixture()
    for c in g['cells']:
        if c['row']==1 and c['column']==2:c['html']=c['text']=literal
    fixed,changes,audit=recover_native_cells(raw,g)
    assert fixed==raw and not changes

@pytest.mark.parametrize('literal',['67.1 b','8510 ab','0.15±0.01','0004*','2.3e-4','n/a','39.8a<sup>c</sup>'])
def test_clean_numeric_and_annotation_literals_remain_eligible(literal):
    from native_recovery import _literal_safe_for_recovery
    assert _literal_safe_for_recovery(literal)

def test_interior_header_changes_schema_and_blocks_global_repair():
    raw,g=fixture()
    for c in g['cells']:
        if c['row']>=1:c['row']+=1
    g['body_rows']=[0,2,3];g['rows']=4
    for col,v in enumerate(['ANOVA','df','P-value']):
        g['cells'].append({'row':1,'column':col,'colspan':1,'rowspan':1,'html':v,'text':v,'body':False})
    _,changes,audit=recover_native_cells(raw,g)
    assert not changes and 'interior_header_or_panel_changes_column_schema' in audit['abstentions']

def test_spanning_row_label_is_not_counted_as_one_physical_column():
    raw,g=fixture();raw=raw.replace('<td>Alpha</td>','<td colspan="2">Alpha</td>')
    assert not recover_native_cells(raw,g)[1]

def test_repeated_year_subheaders_cannot_be_treated_as_numeric_body_rows():
    raw,g=fixture()
    for c in g['cells']:
        if c['row'] in [0,2] and c['column']>0:c['html']=c['text']='2013-14' if c['column']%2 else '2014-15'
    fixed,changes,audit=recover_native_cells(raw,g)
    assert fixed==raw and not changes
    assert 'repeated_year_header_panels_require_separate_binding' in audit['abstentions']

def test_full_width_caption_cannot_be_duplicated_into_header_paths():
    from native_recovery import _header_paths
    g={'columns':4,'cells':[{'row':0,'column':0,'colspan':4,'text':'Effect of systems in 2013 and 2014','html':'Effect of systems in 2013 and 2014'},
      {'row':1,'column':0,'colspan':1,'text':'Treatment','html':'Treatment'},{'row':1,'column':1,'colspan':3,'text':'Yield','html':'Yield'}]}
    header,paths,reason=_header_paths(g,2)
    assert header is None and not paths and reason=='full_width_caption_not_a_column_header_tier'

def test_dense_statistical_rows_keep_column_binding():
    from native_recovery import _footer_annotations
    raw,g=fixture();soup=BeautifulSoup(raw,'html.parser');table=soup.table
    g['cells']=[{'row':3,'column':i,'text':x,'html':x} for i,x in enumerate(['SE','1','2','3','4'])]
    audit={'abstentions':[]};changes=[]
    _footer_annotations(soup,table,g,[({'row':2,'label':'gamma'},None)],audit,changes)
    assert not changes and 'dense_statistical_grid_preserves_existing_columns' in audit['abstentions']

def test_body_spacer_removal_cannot_shift_values_under_unchanged_wider_header():
    raw,g=fixture()
    raw=raw.replace('<td>Alpha</td>','<td>Alpha</td><td></td>').replace('<td>Beta</td>','<td>Beta</td><td></td>').replace('<td>Gamma</td>','<td>Gamma</td><td></td>')
    raw=raw.replace('<table>','<table><tr><td>Characteristic</td><td>Tillage</td><td>A</td><td>B</td><td>C</td><td>D</td></tr>')
    fixed,changes,audit=recover_native_cells(raw,g)
    assert fixed==raw and not changes
    assert any(isinstance(x,dict) and x.get('reason')=='global_grid_width_unsafe_after_native_recovery' for x in audit['abstentions'])
