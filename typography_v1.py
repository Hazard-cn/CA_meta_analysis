"""Conservative, source-grounded correction of numeric significance stars.

Only numeric cells with explicit superscript asterisks are candidates. A change
requires one matching, visibly drawn source cell in the same PDF table region,
with equal font size and baseline. Units, letters and uncertain cases stay raw.
"""
from collections import Counter, defaultdict
from hashlib import sha256
import html
from pathlib import Path
import re
from statistics import median

from bs4 import BeautifulSoup
import pymupdf

VERSION = '1.0.0'
NUM = r'[+\-]?(?:\d+(?:\.\d*)?|\.\d+)'
LATEX_STAR = re.compile(rf'(?P<number>{NUM})\s*\^\s*(?P<open>\{{+)\s*(?P<stars>\*{{1,3}})\s*(?P<close>\}}+)')
PLAIN_STAR = re.compile(rf'(?P<number>{NUM})\s*(?P<stars>\*{{1,3}})')


def canonical(text):
    return re.sub(r'\s+', '', text).replace('−', '-').replace('–', '-')


def candidate(cell):
    """Return exact numeric literal and star count; never interpret letter powers."""
    text = cell.get_text(' ', strip=True)
    supers = cell.find_all('sup')
    if supers:
        if len(supers) != 1 or cell.find_all(True) != supers:
            return None
        stars = supers[0].get_text(strip=True)
        match = PLAIN_STAR.fullmatch(text)
        if match and stars == match['stars']:
            return {'number': match['number'], 'stars': stars}
        return None
    if cell.find(True):
        return None
    match = LATEX_STAR.fullmatch(text.replace('$', '').strip())
    if match and len(match['open']) == len(match['close']):
        return {'number': match['number'], 'stars': match['stars']}
    return None


class SourceTypography:
    def __init__(self, pdf_path, expected_sha256=None):
        self.path = str(Path(pdf_path).resolve())
        self.sha256 = sha256(Path(self.path).read_bytes()).hexdigest()
        if expected_sha256 and self.sha256 != expected_sha256:
            raise ValueError('Source PDF hash differs from the detection manifest.')
        self.doc = pymupdf.open(self.path)
        self.visible = {}

    def close(self):
        self.doc.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def visible_chars(self, page_index):
        if page_index not in self.visible:
            index = defaultdict(list)
            for span in self.doc[page_index].get_texttrace():
                # Invisible OCR layers do not establish typography of the scanned image.
                if span['type'] not in (0, 1) or span.get('opacity', 0) < 0.9:
                    continue
                for char in span['chars']:
                    index[chr(char[0])].append(char[2])
            self.visible[page_index] = index
        return self.visible[page_index]

    def evidence(self, page_number, bbox_points, number, stars):
        page_index = page_number - 1
        if not 0 <= page_index < len(self.doc):
            raise ValueError('PDF page is out of range.')
        clip = pymupdf.Rect(bbox_points)
        if clip.is_empty or clip.is_infinite:
            raise ValueError('A finite, nonempty source-table region is required.')
        wanted = canonical(number + stars)
        matches = []
        for block in self.doc[page_index].get_text('rawdict', clip=clip)['blocks']:
            for line in block.get('lines', []):
                chars = [{**c, 'size': s['size']} for s in line['spans'] for c in s['chars'] if not c['c'].isspace()]
                if canonical(''.join(c['c'] for c in chars)) == wanted:
                    matches.append((line, chars))
        if len(matches) != 1:
            return {'decision': 'review_required', 'reason': 'source_not_found' if not matches else 'ambiguous_source_cells', 'matching_source_cells': len(matches)}
        line, chars = matches[0]
        visible = self.visible_chars(page_index)
        if not all(any(abs(c['origin'][0]-xy[0]) <= 0.2 and abs(c['origin'][1]-xy[1]) <= 0.2 for xy in visible.get(c['c'], [])) for c in chars):
            return {'decision': 'review_required', 'reason': 'source_text_not_visibly_drawn', 'matching_source_cells': 1}
        normal = (-line['dir'][1], line['dir'][0])
        values = [c for c in chars if c['c'] != '*']
        markers = [c for c in chars if c['c'] == '*']
        baseline = lambda cs: median(c['origin'][0]*normal[0]+c['origin'][1]*normal[1] for c in cs)
        font = median(c['size'] for c in values)
        ratio = median(c['size'] for c in markers)/font
        shift = baseline(markers)-baseline(values)
        evidence = {'matching_source_cells': 1, 'source_text': ''.join(c['c'] for c in chars), 'source_bbox': list(line['bbox']), 'text_direction': list(line['dir']), 'number_font_size_pt': font, 'marker_font_ratio': ratio, 'marker_baseline_shift_pt': shift, 'visible_source_text_verified': True}
        if 0.98 <= ratio <= 1.02 and abs(shift) <= max(0.15, font*0.025):
            return {**evidence, 'decision': 'inline', 'reason': 'same_visible_font_size_and_baseline'}
        if ratio <= 0.88 and shift <= -0.12*font:
            return {**evidence, 'decision': 'keep_superscript', 'reason': 'source_superscript_confirmed'}
        return {**evidence, 'decision': 'review_required', 'reason': 'typography_not_decisive'}


def guard_table_html(raw_html, source, page_number, bbox_points):
    soup = BeautifulSoup(raw_html, 'html.parser')
    entries = []
    for table_index, table in enumerate(soup.find_all('table')):
        for row_index, row in enumerate(table.find_all('tr')):
            for cell_index, cell in enumerate(row.find_all(['td', 'th'], recursive=False)):
                parsed = candidate(cell)
                if parsed:
                    entries.append((cell, {'table_index': table_index, 'html_row_index': row_index, 'html_cell_index': cell_index, 'before': cell.decode_contents(), **parsed}))
    counts = Counter(canonical(x['number']+x['stars']) for _, x in entries)
    changes = []
    for cell, entry in entries:
        if counts[canonical(entry['number']+entry['stars'])] > 1:
            evidence = {'decision': 'review_required', 'reason': 'ambiguous_ocr_cells'}
        else:
            evidence = source.evidence(page_number, bbox_points, entry['number'], entry['stars'])
        if evidence['decision'] == 'inline':
            value = entry['number']+' '+entry['stars']
            cell.clear()
            cell.append(value)
            action = 'corrected'
        elif evidence['decision'] == 'keep_superscript':
            action = 'preserved'
        else:
            action = 'review_required'
        changes.append({**entry, 'after': cell.decode_contents(), 'action': action, 'evidence': evidence})
    corrected = sum(x['action']=='corrected' for x in changes)
    # Return byte-identical HTML when no modification was justified.
    result = str(soup) if corrected else raw_html
    audit = {'guard_version': VERSION, 'source_pdf': source.path, 'source_sha256': source.sha256, 'pdf_page': page_number, 'source_table_bbox_points': list(bbox_points), 'raw_html_sha256': sha256(raw_html.encode()).hexdigest(), 'output_html_sha256': sha256(result.encode()).hexdigest(), 'candidate_cells': len(changes), 'corrected_cells': corrected, 'preserved_superscript_cells': sum(x['action']=='preserved' for x in changes), 'review_required_cells': sum(x['action']=='review_required' for x in changes), 'changes': changes, 'scope': 'Only explicit numeric significance-star superscripts. No numbers, star counts, unit exponents, footnote letters, or plain-letter significance markers are inferred or replaced.'}
    return result, audit


def preview_html(table_html, title='表格格式校正副本'):
    from latex2mathml.converter import convert
    soup = BeautifulSoup(table_html, 'html.parser')
    for tag in soup.find_all(True):
        if tag.name not in ['table', 'thead', 'tbody', 'tr', 'td', 'th', 'sup', 'sub']:
            tag.unwrap()
        else:
            tag.attrs = {k:v for k,v in tag.attrs.items() if k in ['rowspan','colspan']}
    def math(match):
        try:
            return convert(match[1])
        except Exception:
            return html.escape(match[0])
    body = re.sub(r'\$([^$]+)\$', math, str(soup)).replace('\\n', '<br>')
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>'+html.escape(title)+'</title><style>body{padding:24px;color:#203447;font:16px/1.7 "Microsoft YaHei",sans-serif}table{border-collapse:collapse;width:100%;font-size:14px}td,th{border:1px solid #cbd5e1;padding:8px}tr:first-child{background:#edf3f8}h1{font-size:24px}</style><h1>'+html.escape(title)+'</h1><p>格式校正副本。原始输出另行保留；未解决项目见随附核对记录。</p>'+body+'</html>'
