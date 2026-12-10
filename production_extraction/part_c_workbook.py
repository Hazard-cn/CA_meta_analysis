"""Build the human Part C workbook from locked, validated routing outputs."""
import argparse
import json
from pathlib import Path

from part_c_common import CHECKERS, STATUSES, load_packets, read_json, sha256
from part_c_check import ACCEPTED_LABELS, read_locked, checker_gap_gate, route_with_gap


def cell_text(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if isinstance(value, str):
        # Escape only XML-illegal C0 controls at the workbook display boundary.
        return ''.join(f'\\u{ord(char):04X}' if ord(char) < 32 and char not in '\t\n\r'
                       else char for char in value)
    return value


def literal(cell, value):
    value = cell_text(value)
    cell.value = value
    if isinstance(value, str):
        cell.data_type = 's'


def append_values(sheet, values):
    row_number = 1 if sheet.max_row == 1 and sheet.max_column == 1 and sheet['A1'].value is None else sheet.max_row + 1
    for col, value in enumerate(values, 1):
        literal(sheet.cell(row_number, col), value)
    return row_number


def dropdown(sheet, column, first, last, values):
    from openpyxl.worksheet.datavalidation import DataValidation
    rule = DataValidation(type='list', formula1='"' + ','.join(values) + '"', allow_blank=True)
    rule.errorTitle = 'Use a listed value / 请选择列表值'
    rule.error = 'Use pending when undecided / 未决定时选择 pending'
    rule.showErrorMessage = True
    sheet.add_data_validation(rule)
    if last >= first:
        rule.add(f'{column}{first}:{column}{last}')


def format_sheet(sheet, header_row, widths):
    from openpyxl.styles import Alignment, Font, PatternFill
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = f'G{header_row+1}' if len(widths) > 8 else f'A{header_row+1}'
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width
    for row in sheet.iter_rows():
        for cell in row:
            cell.font = Font(name='Calibri', size=11)
            cell.alignment = Alignment(vertical='top', wrap_text=True)
    for cell in sheet[header_row]:
        cell.fill = PatternFill('solid', fgColor='203864')
        cell.font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    sheet.row_dimensions[header_row].height = 42
    for number in range(header_row+1, sheet.max_row+1):
        sheet.row_dimensions[number].height = 120
    sheet.print_options.horizontalCentered = False
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = 'landscape'
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A3
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = f'1:{header_row}'


def build_workbook(packets, routed, sample, decisions, output, gap_decision_path=None):
    """Pure local builder; caller verifies locks. No source decisions are written."""
    items = [i for p in packets for i in p['items']]
    validations = {c:{r['item_id']:r['answers'][c] for r in routed['items']} for c in CHECKERS}
    gap_gate = checker_gap_gate(items,validations,gap_decision_path or
        Path(output).parent/'GAP_DECISION.json')
    items_by_id = {i['item_id']:i for i in items}
    for row in routed['items']:
        affected = any(row['item_id'] in ids for ids in gap_gate['fallback_item_ids'].values())
        if affected or row.get('fallback_checker') or row['label']=='two_model_fallback':
            expected = route_with_gap(items_by_id[row['item_id']], row['answers'], gap_gate)
            if any(row.get(key) != expected[key] for key in ('label','reasons','action','fallback_checker')):
                raise ValueError('Fallback routing inconsistent; regenerate routing with the gap decision')  # raise-class: input_integrity
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill
    from openpyxl.utils import get_column_letter
    workbook = Workbook()
    instructions = workbook.active
    instructions.title = 'Instructions'
    notes = [
        ('Part C source check / Part C 原文核对',),
        ('中文', 'English'),
        ('按论文逐篇核对原始 PDF，填写人工判断、改正值、页码、位置和原文摘录。', 'Work paper by paper from the PDF. Enter your status, correction, page, location and quote.'),
        ('盲抽查行不显示模型答案。先独立核对，再填写结果。', 'Blind spot-check rows contain no model answers; judge them independently.'),
        ('三模型一致仅标记 model_3of3_unverified，不属于人工核验。', 'Three-model consensus is model_3of3_unverified, not human verification.'),
        ('经授权的两模型一致标记 two_model_fallback，抽中盲查时才进入核对行，不属于人工核验。', 'Authorized two-model agreement is two_model_fallback; accepted items appear only when sampled for blind review and are not human verified.'),
        ('任何建议改正均需人工确认，包括三模型一致的改正。未决定填 pending。', 'Every proposed correction needs human confirmation, including unanimous ones. Use pending when undecided.'),
        ('not_in_paper 只在提取值为空时算正确；should_be_unclear 只在提取值为空或 unclear 时算正确。', 'not_in_paper is correct only for a blank extracted value; should_be_unclear only for blank or unclear.'),
        ('记录每篇开始时间、结束时间和实际操作分钟数。', 'Record start time, end time and active minutes for each paper.'),
        ('任何盲抽查错误会将同字段或同 BD 表的全部一致项目转人工复核。', 'One wrong blind spot-check escalates every accepted item of that field or BD table.'),
        ('只有本人核对对应表格裁剪后才可对 BD 选择 verify_all。', 'Choose verify_all for BD only after your own crop check; otherwise use per_record or pending.'),
        ('Decisions 页只附原文证据，不提供模型建议。未解决项继续保留警报。', 'The Decisions tab contains source evidence only, with no recommendations. Pending items retain their flags.'),
        ('本文件不自动修改原数据、决定文件或标记已验证。source_accuracy_verified=false；analysis_ready=false。', 'This workbook does not write source data or decision files. source_accuracy_verified=false; analysis_ready=false.'),
        ('状态：ok、wrong、not_in_paper、should_be_unclear、cannot_tell；暂缓填 pending。页码是 PDF 物理页码。', 'Statuses: ok, wrong, not_in_paper, should_be_unclear, cannot_tell; use pending to defer. Pages are physical PDF pages.'),
        ('保留 item_id；分组判断覆盖所有成员。如成员不同，在成员差异列逐项说明。', 'Keep item_id unchanged. A group judgment covers every member; list differing members in member overrides.'),
    ]
    for row in notes:
        append_values(instructions, row)
    format_sheet(instructions, 2, {'A': 85, 'B': 85})
    instructions.freeze_panes = 'A3'
    by_id = {r['item_id']: r for r in routed['items']}
    blind = set(sample['item_ids'])
    if len(blind) != len(sample['item_ids']) or any(i not in by_id or by_id[i]['label'] not in ACCEPTED_LABELS for i in blind):
        raise ValueError('Blind sample must contain unique accepted items')  # raise-class: input_integrity
    model_columns = ['status', 'correct_value', 'physical_page', 'location', 'quote', 'member_overrides', 'validation_errors']
    headers = ['item_id', 'review_type', 'entity / field', 'members / context', 'extracted_value', 'allowed_values / unit',
               'human_status', 'human_correct_value', 'human_page', 'human_location', 'human_quote', 'human_member_overrides', 'routing_reason']
    headers += [checker+'_'+field for checker in CHECKERS for field in model_columns]
    for packet in sorted(packets, key=lambda p: p['paper_id']):
        sheet = workbook.create_sheet(packet['paper_id'])
        append_values(sheet, [packet['paper_id'], packet.get('title', '')])
        append_values(sheet, ['PDF', packet.get('pdf_path', '')])
        append_values(sheet, ['Start / 开始', None, 'End / 结束', None, 'Active minutes / 实际分钟', None])
        sheet['B3'].number_format = sheet['D3'].number_format = 'yyyy-mm-dd hh:mm'
        sheet['F3'].number_format = '0.0'
        append_values(sheet, ['Blank means not assessed / 空白表示未核对'])
        header = append_values(sheet, headers)
        for item in packet['items']:
            result = by_id[item['item_id']]
            if result['label'] != 'to_user' and item['item_id'] not in blind:
                continue
            is_blind = item['item_id'] in blind
            context = {'members': item['members']}
            for key in ('bd_context', 'cell_location', 'table_region_id', 'extracted_bd_rows', 'question'):
                if key in item:
                    context[key] = item[key]
            row = [item['item_id'], 'blind_spot_check' if is_blind else result['action'], item['entity']+' / '+item['field'],
                   context, item['extracted_value'], {'allowed_values': item.get('allowed_values', []), 'unit': item.get('unit', '')},
                   None, None, None, None, None, None, None if is_blind else ';'.join(result['reasons'])]
            for checker in CHECKERS:
                validated = result['answers'][checker]
                answer = validated['answer'] or {}
                row += [None]*len(model_columns) if is_blind else [validated['errors'] if f == 'validation_errors' else answer.get(f) for f in model_columns]
            number = append_values(sheet, row)
            for col in range(7, 13):
                sheet.cell(number, col).fill = PatternFill('solid', fgColor='FFF2CC')
        dropdown(sheet, 'G', header+1, sheet.max_row, list(STATUSES)+['pending'])
        widths = {get_column_letter(i+1): (55 if name.endswith('quote') else 25) for i, name in enumerate(headers)}
        widths.update(A=26, B=22, C=30, D=60, E=42, F=35, M=35)
        format_sheet(sheet, header, widths)
        if sheet.max_row > header:
            sheet.auto_filter.ref = f'A{header}:{get_column_letter(len(headers))}{sheet.max_row}'
    sheet = workbook.create_sheet('Decisions')
    append_values(sheet, ['Scientific decisions / 科研决定', 'Quotes only; no model recommendations / 仅原文证据，无模型建议'])
    header = append_values(sheet, ['decision_id', 'paper_id', 'question', 'options', 'human_decision', 'human_reason', 'source/crop check performed', 'gpt_evidence', 'gemini_evidence', 'claude_evidence'])
    for decision in decisions:
        row = [decision['decision_id'], decision['paper_id'], decision['question'], ' | '.join(decision['options']), 'pending', None, None]
        for checker in CHECKERS:
            evidence = routed.get('decision_evidence', {}).get(checker, {}).get(decision['paper_id'], {})
            if 'evidence_bd_table' in decision or 'evidence_item_id' in decision:
                related = [item for packet in packets for item in packet['items'] if
                           ('evidence_bd_table' in decision and item.get('bd_table') == decision['evidence_bd_table']) or
                           ('evidence_item_id' in decision and item['item_id'] == decision['evidence_item_id'])]
                quotes = []
                for item in related:
                    value = by_id[item['item_id']]['answers'][checker]
                    answer = value['answer'] or {}
                    quotes.append({'item_id':item['item_id'], 'valid':value['valid'], 'errors':value['errors'],
                                   **{k:answer.get(k) for k in ('physical_page','location','quote')}})
                row.append(quotes)
            else:
                row.append(evidence.get('decisions', {}).get(decision.get('evidence_decision_id', decision['decision_id']), {'status': 'no_model_evidence_requested'}))
        row_number = append_values(sheet, row)
        dropdown(sheet, 'E', row_number, row_number, decision['options'])
    format_sheet(sheet, header, {'A': 30, 'B': 18, 'C': 65, 'D': 40, 'E': 22, 'F': 45, 'G': 30, 'H': 65, 'I': 65, 'J': 65})
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)
    return {'paper_tabs': len(packets), 'routed': sum(r['label'] == 'to_user' for r in routed['items']), 'blind': len(blind), 'decisions': len(decisions)}


def build_from_files(root, output):
    root = Path(root)
    packets, _ = load_packets(root)
    routing = read_json(root/'routing/routing.json')
    if routing['packet_manifest_sha256'] != sha256(root/'PACKET_MANIFEST.json'):
        raise ValueError('Routing was generated against another packet')  # raise-class: input_integrity
    for checker in CHECKERS:
        read_locked(root, checker, packets)
        if routing['lock_sha256'][checker] != sha256(root/'locks'/f'{checker}.json'):
            raise ValueError('Routing was generated against another lock')  # raise-class: input_integrity
    return build_workbook(packets, routing, read_json(root/'routing/spot_check.json'), read_json(root/'DECISIONS.json'), output,
                          root/'routing/GAP_DECISION.json')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--packet', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    build_from_files(args.packet, args.output)
