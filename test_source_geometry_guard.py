import json
from pathlib import Path
import pytest
from source_geometry_guard import check_raw,validate_source,canonical

ROOT=Path(__file__).resolve().parents[3]
INPUT=ROOT/'reports/ocr6_L4_repair_v141/input_bundle'
OLD=ROOT/'reports/ocr20_L4_review_20261111/extracted'
def ref(key):return json.loads((INPUT/key/'source_grid.json').read_text(encoding='utf-8'))
def raw(paper,region):return (OLD/paper/region/'raw_table.html').read_text(encoding='utf-8')

def test_expanded_years_block_positional_binding():
    r=check_raw(raw('A5922','p03_table_01'),ref('A5922_p03_table_01'))
    assert not r['structure_valid'] and r['shape'][1]==20 and r['expected_shape'][1]==12

def test_equal_column_count_does_not_hide_shift():
    r=check_raw(raw('A7079','p03_table_01'),ref('A7079_p03_table_01'))
    assert r['structure_valid']
    mismatch=next(v for v in r['mismatches'] if (v['row'],v['column'])==(7,5))
    assert canonical(mismatch['ocr'])=='0.28' and canonical(mismatch['source'])=='0.53'

def test_letter_footnote_is_not_number_or_other_letter():
    assert canonical('MP $ ^{2} $')!=canonical('MP<sup>z</sup>')
    assert canonical('NT $ ^{v} $')!=canonical('NT<sup>y</sup>')

def test_previous_visual_false_positive_remains_a():
    g=ref('A5784_p05_table_01')
    c={(c['row'],c['column']):c for c in g['cells']}
    assert canonical(c[3,6]['html'])=='a0.84a'
    assert canonical(c[4,6]['html'])=='a0.98b'

def test_source_identity_and_unsupported_glyph_guard():
    p=json.loads((INPUT/'A5784_p05_table_01/region_manifest.json').read_text(encoding='utf-8'));g=ref(p['key'])
    validate_source(p,g,p['source_sha256'])
    with pytest.raises(ValueError,match='SHA256'):validate_source(p,g,'0'*64)
    c=next(c for c in g['cells'] if c.get('unsupported_codepoints'));c['source_status']='visible_native_glyphs'
    with pytest.raises(ValueError,match='Unsupported'):validate_source(p,g,p['source_sha256'])

def test_multiline_date_row_collapse_is_blocked():
    assert not check_raw(raw('A7118','p06_table_01'),ref('A7118_p06_table_01'))['structure_valid']

def test_real_bounded_date_retry_preserves_two_distinct_may10_cells():
    from source_geometry_guard import parse_table
    r=ROOT/'reports/ocr6_L4_repair_v141/retry_raw_results'
    summary=json.loads((r/'summary.json').read_text(encoding='utf-8'))
    assert summary['requested_tiles']==['A7118_p06_table_01/tile_02.png']
    table=parse_table((r/'A7118_p06_table_01/tile_02/raw_table.html').read_text(encoding='utf-8'))
    assert (table['rows'],table['columns'])==(5,3)
    assert canonical(table['occupied'][3,2]['html'])=='May10'
    assert canonical(table['occupied'][4,2]['html'])=='May10(300N)'
