"""Regression tests for missing small-font body rows, not relaxed geometry gates."""
import pytest
from geometry import make_rows


def word(text, x, baseline, size, scale=1):
    result = []
    for i, char in enumerate(text):
        left = x + i * size * .5
        result.append({
            'c': char, 'x0': left * scale, 'x1': (left + size * .45) * scale,
            'y0': (baseline - size * .8) * scale,
            'y1': (baseline + size * .2) * scale,
            'origin': [left * scale, baseline * scale], 'size': size * scale,
            'font': 'synthetic', 'pdf_bbox': [left, baseline-size*.8, left+size*.45, baseline+size*.2],
        })
    return result


@pytest.mark.parametrize('scale', [1, 2, 4])
def test_large_caption_cannot_hide_smaller_body_or_split_annotations(scale):
    chars = word('LongCaption' * 30, 0, 20, 22, scale)
    for row, label in enumerate('ABC'):
        y = 100 + row * 28
        chars += word(label, 0, y, 16, scale)
        chars += word('1.25', 180, y, 16, scale)
        chars += word('a', 213, y-6, 10, scale)
        chars += word('N', 300, y, 16, scale)
        chars += word('2', 309, y+5, 10, scale)
    rows, unbound = make_rows(chars)
    assert unbound == 0
    assert len(rows) == 4
    assert [r['tokens'][0]['text'] for r in rows[1:]] == list('ABC')
    for row in rows[1:]:
        assert [t['text'] for t in row['tokens']] == [row['tokens'][0]['text'], '1.25a', 'N2']
        assert '<sup>a</sup>' in row['tokens'][1]['html']
        assert '<sub>2</sub>' in row['tokens'][2]['html']
    assert sum(len(r['chars']) for r in rows) == len(chars)


def test_multiple_body_font_sizes_recover_without_rewriting_characters():
    chars = word('LargeTitle' * 30, 0, 20, 24)
    for y, size in [(100, 16), (150, 12), (200, 10)]:
        chars += word('Group', 0, y, size) + word('0.00', 180, y, size)
    rows, unbound = make_rows(chars)
    assert unbound == 0
    assert len(rows) == 4
    assert all(r['tokens'][-1]['text'] == '0.00' for r in rows[1:])
    assert sorted(id(c) for r in rows for c in r['chars']) == sorted(map(id, chars))


def test_recovered_small_font_uses_local_spacing_for_column_gap():
    chars = word('Caption' * 50, 0, 20, 30)
    # A 9-point gap is a column separator at size 10, but not at size 30.
    chars += word('12', 0, 100, 10) + word('34', 19, 100, 10)
    rows, unbound = make_rows(chars)
    assert unbound == 0
    assert [t['text'] for t in rows[-1]['tokens']] == ['12', '34']


def test_isolated_small_marker_is_not_promoted_to_an_independent_row():
    chars = word('LargeTitle' * 30, 0, 20, 24)
    chars += word('a', 0, 100, 8)
    rows, unbound = make_rows(chars)
    assert len(rows) == 1 and unbound == 1


def test_empty_input_keeps_contract():
    assert make_rows([]) == ([], 0)
