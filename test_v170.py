import json
from pathlib import Path
import pymupdf as fitz
from numeric_tokens import numeric_inventory
from cloud_batch import select_pending,bounded_batches,checkpoint
from region_review import localization_flags

def test_fragmented_superscript_keeps_negative_unit():
    assert numeric_inventory('<td>kg<sup>−</sup><sup>1</sup></td>')=={'-1':1}

def test_fragmented_subscript_keeps_decimal():
    assert numeric_inventory('<td>LSD<sub>0</sub><sub>.</sub><sub>0</sub><sub>5</sub></td>')=={'0.05':1}

def test_numeric_footnote_not_joined_to_value():
    assert numeric_inventory('<td>1<sup>2</sup></td>')=={'1':1,'2':1}

def test_short_numeric_row_is_alarm_not_repaired():
    from table_shape_guard import table_shape_guard
    raw='<table><tr><th colspan="4">Header</th></tr><tr><td>1</td><td>2</td><td>3</td></tr></table>'
    r=table_shape_guard(raw)
    assert r[0]['unoccupied_columns_zero_based']==[3] and not r[0]['automatic_edit']

def test_rowspan_occupancy_not_falsely_missing():
    from table_shape_guard import table_shape_guard
    raw='<table><tr><td rowspan="2">A</td><td>1</td><td>2</td><td>3</td></tr><tr><td>4</td><td>5</td><td>6</td></tr></table>'
    assert not table_shape_guard(raw)

def test_context_evidence_keeps_original_detection(tmp_path):
    from region_review import enrich_manifest
    doc=fitz.open();doc.new_page(width=300,height=200);pdf=tmp_path/'source.pdf';doc.save(pdf);doc.close()
    (tmp_path/'page_01').mkdir();path=tmp_path/'targets.json'
    box=[30,30,130,100]
    path.write_text(json.dumps({'source_sha256':'abc','targets':[{'id':'p01_table_01','kind':'table','pdf_page':1,'source_bbox_points':box}]}))
    enrich_manifest(path,pdf)
    r=json.loads(path.read_text())['targets'][0]
    assert r['source_bbox_points']==box and Path(r['context_file']).exists()
    assert r['context_bbox_points']==[6,6,154,124] and not r['source_accuracy_verified']


def test_missing_dash_cannot_make_next_cell_negative():
    result=numeric_inventory('<table><tr><td>-</td><td>1 339.40</td><td>2±0.3</td></tr></table>')
    assert result=={'1339.40':1,'2':1,'±0.3':1}


def test_operators_and_duplicates_not_erased():
    assert numeric_inventory('<td>&lt;= 0.05</td><td>−1.2</td><td>−1.2</td>')=={'≤0.05':1,'-1.2':2}


def test_batch_bounds_and_source_reuse():
    rows=[{'sha256':str(i),'pages':n} for i,n in enumerate([10,40,30,80,5])]
    pending,reused=select_pending(rows,{'0':{'archive':'prior'}})
    assert [len(b) for b in bounded_batches(pending,4,60)]==[1,1,1,1]
    assert len(reused)==1


def test_same_code_not_identity():
    pending,reused=select_pending([{'code':'A','sha256':'new'}],{'old':{'code':'A'}})
    assert len(pending)==1 and not reused


def test_checkpoint_preserves_unmodified_source(tmp_path):
    a=tmp_path/'a';b=tmp_path/'b';a.mkdir();(a/'x.json').write_text('{"done":1}')
    checkpoint(a,b)
    assert (b/'x.json').read_bytes()==(a/'x.json').read_bytes()
    (a/'x.json').write_text('{"done":2}');checkpoint(a,b)
    assert json.loads((b/'x.json').read_text())['done']==2 and (a/'x.json').exists()


def test_possible_logo_is_flagged_not_dropped():
    item={'id':'f','kind':'figure','pdf_page':1,'source_bbox_points':[530,30,570,60]}
    flags=localization_flags(item,fitz.Rect(0,0,600,800),[item])
    assert 'small_first_page_image_possible_publisher_decoration' in flags
    assert item['source_bbox_points']==[530,30,570,60]


def test_overlapping_regions_are_queued_not_joined():
    a={'id':'a','kind':'table','pdf_page':2,'source_bbox_points':[0,0,100,100]}
    b={'id':'b','kind':'figure','pdf_page':2,'source_bbox_points':[10,10,90,90]}
    assert 'overlap_with_b' in localization_flags(a,fitz.Rect(0,0,600,800),[a,b])
