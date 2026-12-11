"""Write one offline, interactive review page from native tables and their numeric records."""
from html import escape
import json
from pathlib import Path

from .xml_values import json_records, open_new


STATUS = {
    "structured": "原生网格",
    "image_only": "仅有图片",
    "grid_conflict": "网格冲突，按 XML 原格顺序列出",
    "no_grid": "没有可读的数据网格",
}


def _cell_button(cell):
    key = escape(cell["id"], quote=True)
    label = escape(cell["text"]) or "&#160;"
    title = escape(cell["text"] or "原件中的空单元格", quote=True)
    return f'<button type="button" data-cell="{key}" title="{title}" aria-label="{title}">{label}</button>'


def _grid(table):
    cells = {c["id"]: c for c in table["cells"]}
    if table["status"] != "structured":
        if not cells:
            return ""
        return '<div class="inventory">' + "".join(_cell_button(c) for c in cells.values()) + "</div>"
    grids = []
    for group in table["groups"]:
        parts = ['<table class="physical">']
        if len(table["groups"]) > 1:
            parts.append(f'<caption>表内第 {int(group["group"])} 组</caption>')
        for section in group["sections"]:
            missing = {item["row"]: item["ranges"] for item in section["missing_ranges"]}
            parts.append("<tbody>")
            for row, ids in enumerate(section["rows"], 1):
                parts.append("<tr>")
                pieces = []
                for key in ids:
                    c = cells[key]
                    if c["role"] == "padding":
                        continue
                    start, end = c["col_start"], c["col_end"]
                    tag = "th" if c["role"] in ("column_header", "row_header", "section_header") else "td"
                    down = c["row_end"] - row + 1
                    pieces.append((start, f'<{tag} rowspan="{down}" colspan="{end-start+1}">'
                                   + _cell_button(c) + f"</{tag}>"))
                for start, end in missing.get(row, []):
                    pieces.append((start, f'<td class="absent" colspan="{end-start+1}" '
                                   'title="此位置在 XML 中没有来源格" aria-label="无来源格"></td>'))
                # A rowspan from an earlier origin is already occupying its HTML slots.
                parts.extend(markup for _, markup in sorted(pieces))
                parts.append("</tr>")
            parts.append("</tbody>")
        parts.append("</table>")
        grids.append("".join(parts))
    padding = [c for c in cells.values() if c["role"] == "padding"]
    if padding:
        grids.append("<details><summary>尾部排版空项（无物理列）</summary>"
                     + "".join(_cell_button(c) for c in padding) + "</details>")
    return "".join(grids)


def _panel(record, index):
    t = record["table"]
    name = t["label"] or t["table_id"] or f"第 {index+1} 张表"
    parts = [f'<section class="panel" id="sheet-{index}"><h2>{escape(name)}</h2>',
             f'<p>{escape(t["caption"])}</p>',
             '<p class="meta">' + escape(STATUS.get(t["status"], t["status"])) +
             f'　·　{len(t["cells"])} 个 XML 原格</p>']
    if t["issues"]:
        parts.append('<p class="warning">' + escape(" / ".join(t["issues"])) + "</p>")
    parts.append(_grid(t))
    if t["notes"]:
        parts.append("<details><summary>表注和脚注</summary>")
        for note in t["notes"]:
            parts.append("<p>" + escape(" ".join(filter(None, [note["id"], note["text"]]))) + "</p>")
            parts.append("<details><summary>查看原注 XML</summary><pre>" + escape(note["xml"]) + "</pre></details>")
        parts.append("</details>")
    if t["media"]:
        parts.append("<details><summary>原文中的媒体引用</summary><pre>" +
                     escape(json.dumps(t["media"], ensure_ascii=False, indent=2)) + "</pre></details>")
    parts.append("</section>")
    return "".join(parts)


def _script_data(obj):
    # HTML raw-text script elements end at a literal </script>, even for JSON.
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("&", "\\u0026").replace(
        "<", "\\u003c").replace(">", "\\u003e")


def write_review(source_jsonl: Path, output_html: Path, values_jsonl: Path):
    """Render tables and numeric annotations from one source; refuse mismatched or duplicate origins."""
    source_jsonl, output_html, values_jsonl = map(Path, (source_jsonl, output_html, values_jsonl))
    records = list(json_records(source_jsonl))
    hashes = {r["sha256"] for r in records}
    if len(hashes) > 1:
        raise ValueError("核对页只接受来自同一份原始 XML 的表")
    origins = {}
    for record in records:
        for c in record["table"]["cells"]:
            if c["id"] in origins:
                raise ValueError(f"原格 ID 重复，无法唯一定位：{c['id']}")
            origins[c["id"]] = c
    values = {}
    for v in json_records(values_jsonl):
        key = v["source_cell_id"]
        if v["sha256"] not in hashes or key not in origins or key in values:
            raise ValueError(f"数字记录的来源与单篇表格不一致或原格重复：{key}")
        if v["raw_text"] != origins[key]["text"]:
            raise ValueError(f"数字记录的原文与来源格不一致：{key}")
        item = {k: v[k] for k in ("raw_text", "value", "units", "footnotes", "flags", "field_purpose",
                                    "axis_candidates", "statistic_mentions") if k in v}
        # Keep the numeric display compact even for callers nesting evidence in value.
        if isinstance(item.get("value"), dict):
            item["value"] = item["value"].copy()
        for field in ("inherited_context", "uncertainty_type", "pdf_page", "pdf_location_status"):
            nested = item["value"].pop(field, None) if isinstance(item.get("value"), dict) else None
            if field in v or nested is not None:
                item[field] = v.get(field, nested)
        item["rows"] = [{k: row[k] for k in ("row", "named_descriptors", "candidate_named_descriptors",
                                             "row_header_candidates") if k in row}
                        for row in v.get("row_contexts", [])]
        values[key] = item
    names, panels, details = [], [], []
    for i, r in enumerate(records):
        t = r["table"]
        names.append('<option value="' + str(i) + '">' +
                     escape(t["label"] or t["table_id"] or f"第 {i+1} 张表") + "</option>")
        panels.append(_panel(r, i))
        details.append({
            "cells": t["cells"], "notes": t["notes"],
            "rows": {key: row for g in t["groups"] for key, row in g.get("row_contexts", {}).items()},
        })
    if records:
        first = records[0]
        source = escape(first["xml"]) + "　·　" + escape(first.get("doi") or "无文章 DOI") + \
                 '<br>SHA-256　<code>' + escape(first["sha256"]) + "</code>"
        navigation = '<label for="choice">选择原表</label><select id="choice">' + "".join(names) + '</select>'
    else:
        source = "未登记可读取的原表容器。"
        navigation = ""
    body = _HEAD + '<main><h1>单篇 XML 表格核对</h1><p class="meta">' + source + "</p>" + navigation
    if records:
        body += '<p class="hint">点击原格查看行列归属和原 XML，复制地址可再次定位。绿色标出相关标题和同行条件，斜纹表示没有来源格，可点击的空白表示原件留空。</p>'
    body += '<div class="pane"><div id="sheets">' + "".join(panels) + \
            '</div><aside id="detail" aria-label="单元格核对" tabindex="-1"></aside></div></main>'
    body += '<script id="payload" type="application/json">' + _script_data({"tables": details, "values": values}) + \
            '</script><script>' + _JS + "</script></body></html>"
    with open_new(output_html) as stream:
        stream.write(body)
    return output_html


_HEAD = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>单篇 XML 表格核对</title><style>
*{box-sizing:border-box}body{margin:0;color:#173342;background:#fff;font:16px/1.55 system-ui,sans-serif}
main{max-width:112rem;margin:auto;padding:1rem clamp(.8rem,3vw,2.5rem)}h1{font-size:1.55rem;margin:0}
h2{font-size:1.25rem;margin:.55rem 0 .25rem}h3{font-size:1rem;margin:.6rem 0 .2rem}
p{margin:.4rem 0;overflow-wrap:anywhere}.meta,.hint{color:#4c6269;font-size:.92rem}code,pre{overflow-wrap:anywhere}
select{margin:.5rem .65rem;padding:.3rem;font:inherit}.pane{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(0,1fr);gap:1rem}
.panel{overflow:auto;max-height:75vh;padding:0 .4rem .6rem 0}aside{overflow:auto;max-height:75vh;border-left:2px solid #d2dddf;padding:0 1rem}
table{border-collapse:collapse;margin:.65rem 0;font-size:.91rem}th,td{border:1px solid #b9cace;padding:0;vertical-align:top}
th{background:#e7f1f1}td.absent{background:repeating-linear-gradient(135deg,#fff 0px,#fff 4px,#dce4e6 5px,#dce4e6 6px)}
button{color:inherit;font:inherit;cursor:pointer}.physical button,.inventory button{border:0;background:transparent;text-align:left;display:block;
min-width:2.25rem;width:100%;padding:.3rem .5rem;white-space:pre-wrap}.inventory button{border-bottom:1px solid #dce4e4}
button:focus-visible,select:focus-visible{outline:2px solid #276cac}.physical .selected,.inventory .selected{outline:2px solid #a75219;outline-offset:-2px;background:#fff1d6}
.physical .axis:not(.selected){background:#c4e5dd}pre{background:#f4f7f7;white-space:pre-wrap;font-size:.8rem;padding:.55rem}
.alert{border-left:3px solid #a75219;background:#fff1d6;color:#6e3015;padding:.5rem .7rem}
.contexts{border-left:3px solid #21726b;background:#edf7f4;padding:.3rem .65rem;margin:.6rem 0}
.contexts.pending{border-color:#a75219;background:#fff6e9}
.contexts h3,.contexts p{margin:.2rem 0}.contexts small{display:block;color:#495e67;white-space:pre-wrap}
.ref{background:transparent;border:0;padding:0;color:#0b626a;text-decoration:underline}.warning{color:#8a3b19}
details{margin:.5rem 0}summary{cursor:pointer}.details-line b{margin-right:.5rem}
@media(max-width:830px){.pane{display:block}.panel{max-height:52vh}aside{margin-top:1rem;max-height:none}}
</style></head><body>"""

_JS = r"""
'use strict';
const payload = JSON.parse(document.getElementById('payload').textContent);
const choice = document.getElementById('choice');
const detail = document.getElementById('detail');
const sheets = Array.from(document.querySelectorAll('.panel'));
const flags = {
    no_row_header:'缺行标签', no_column_header:'缺列标题', partial_column_header_span:'上层标题只覆盖本格的一部分',
    unlabelled_parent_slot:'上层标题有未标注位置', missing_column_header_slot:'上层缺标题格',
    unspanned_section_candidate:'区段标题的跨度未明示', paired_stub_unit:'相邻行的名称与单位需合读',
    inferred_row_header:'行标题由排版推断', unresolved_row_axis_candidate:'同行标签有待定候选',
    ambiguous_named_row_descriptor:'同行有重名字段，归属待核',
    standalone_uncertainty_needs_context:'单列误差需要确认对应的主值', statistical_test_section:'统计检验区段',
    candidate_adjacent_error_row:'上一行存在可能对应的主值', candidate_blank_group_stub:'首列留空，前面有可能的组名',
    lsd_row:'最小显著差数行', ambiguous_separators:'逗号用途待核', secondary_meaning_unresolved:'括号内数字含义须查表注',
    section_end_by_indent:'按连续缩进判断上一区段结束', suspect_axis_glyph:'行列标题出现异常符号，须核对 PDF',
    suspect_source_glyph:'原 XML 字形异常，须核对 PDF',
    context_not_measurement:'未作为测量值处理', context_unresolved_note_reference:'表注引用待核',
    context_error_type_conflict:'误差类型有冲突', context_depth_conflict:'土层有冲突',
    context_unit_conflict:'单位有冲突', context_period_conflict:'时期有冲突',
    pdf_table_glyph_unverified:'已定位整表，PDF 中仍有未核字形，详见 pdf_locations.json',
    pdf_table_location_unresolved:'整表页码未确认',
    context_error_type_scope_unresolved:'误差类型的适用范围待核', context_depth_scope_unresolved:'土层适用范围待核',
    context_unit_scope_unresolved:'单位适用范围待核', context_period_scope_unresolved:'时期适用范围待核',
    complex_cell_markup:'原格含换行、数学标记或媒体等复杂内容', unresolved_cell_markup:'原格标记待核',
    unresolved_numeric_expression:'数字表达式未解析', unresolved_trailing_text:'数字后还有待核文字',
    uncertainty_type_unspecified:'正负号后数字的统计含义未确认', printed_code_meaning_unconfirmed:'原文代码含义未确认',
    shared_rows:'数值由多行共用', embedded_media:'原格含图片或外链', math_markup:'原格含数学标记',
    unverified_grid:'物理位置待核', unmapped_trailing_padding:'保留的尾部排版空项',
    multiple_lines:'原格有换行', unresolved_footnote_target:'脚注目标缺失', ambiguous_footnote_target:'脚注对应有歧义'
};
const evidence = {explicit_xml_axes:'XML 明示行列', named_axes:'原文有命名的行列标题',
    layout_inferred:'按排版推断', physical_only:'仅确认物理位置', review_required:'归属需核对'};
const contextFields = {group:'分组', section:'区段', unit:'单位', depth:'土层', period:'时期',
    error_type:'误差类型', summary_block:'汇总区段'};
const contextScopes = {caption:'表题', table_note:'表注', linked_note:'关联脚注', cell_context:'单元格',
    repeated_row_block:'重复行组', section_header:'区段标题', preceding_rows:'上方行',
    methods_sampling:'方法段明确的采样年份', methods_all_tables:'方法段对所有表格的说明'};
const pdfStatuses = {located:'已定位整表', partial:'仅部分匹配，整表位置待核', unresolved:'未能定位',
    excluded:'未纳入定位', not_requested:'未执行定位', archive_table:'来自归档表记录'};
function translated(options, key) {
    return Object.hasOwn(options,key) ? options[key] : String(key ?? '');
}
let index = 0;
let cells = new Map();
let buttons = new Map();
function element(tag, content) {
    const node = document.createElement(tag);
    if (content !== undefined) node.textContent = content;
    return node;
}
function line(label, content) {
    const p = element('p');
    p.className = 'details-line';
    p.append(element('b', label), content);
    detail.append(p);
}
function references(ids) {
    const list = document.createDocumentFragment();
    for (const [n, id] of (ids || []).entries()) {
        if (n) list.append(' › ');
        const c = cells.get(id);
        const a = element('button', c ? c.text || '原件空格' : id);
        a.type = 'button';
        a.className = 'ref';
        a.title = id;
        if (c) a.addEventListener('click', () => navigate(id));
        list.append(a);
    }
    return list;
}
function fold(label, content) {
    const box = element('details');
    box.append(element('summary', label), element('pre', content));
    detail.append(box);
}
function contextEntries(v) {
    const entries = new Map();
    if (!Array.isArray(v?.inherited_context)) return [];
    for (const item of v.inherited_context) {
        if (!item || !item.field) continue;
        const ids = [item.source_id, item.header_id, ...(Array.isArray(item.source_ids) ? item.source_ids : [])].filter(Boolean);
        const key = JSON.stringify([item.field, item.value, item.scope, item.text, item.accepted === true]);
        if (!entries.has(key)) entries.set(key, {...item, ids: new Set()});
        for (const s of ids) entries.get(key).ids.add(s);
    }
    return [...entries.values()];
}
function showContexts(entries, v) {
    for (const accepted of [true, false]) {
        const group = entries.filter(e => (e.accepted === true) === accepted);
        if (!group.length) continue;
        const box = element('section');
        box.className = 'contexts ' + (accepted ? 'bound' : 'pending');
        box.append(element('h3', accepted ? '已绑定的条件' : '候选条件与待核来源'));
        const shown = new Set();
        for (const e of group) {
            const p = element('p');
            box.append(p);
            const alsoBound = !accepted && entries.some(a=>a.accepted===true && a.field===e.field && a.value===e.value);
            p.append(element('b', translated(contextFields, e.field)), '　', String(e.value ?? ''));
            if (alsoBound) p.append('（仅此来源待核）');
            const source = element('small');
            const info = [translated(contextScopes, e.scope)];
            const links = [...e.ids].filter(id => cells.has(id) && id !== e.source_id);
            const primary = cells.get(e.source_id);
            info.push(...[...e.ids].filter(id => !cells.has(id)));
            if (e.text && e.text !== e.value && e.text !== primary?.text && !shown.has(e.text)) {
                const mention = e.field === 'error_type' && (v.statistic_mentions || []).find(m =>
                    m.evidence === 'table_note_candidate' && m.quote && String(e.text).includes(m.quote));
                if (mention) info.push('括号内数字 · 表注线索', mention.quote);
                else if (String(e.text).length > 130) {
                    const full = element('details');
                    full.append(element('summary','查看来源原文'),element('p',e.text));
                    box.append(full);
                } else info.push(e.text);
                shown.add(e.text);
            }
            source.append(info.filter(Boolean).join(' · '));
            if (primary) source.append('　',references([e.source_id]));
            if (links.length) source.append(e.scope==='repeated_row_block' ? '　同版式参照 ' : '　相关原格 ',references(links));
            if (source.textContent) p.append(source);
        }
        detail.append(box);
    }
}
function showPdf(v) {
    const status = v?.pdf_location_status, page = v?.pdf_page;
    if (!status && page == null) return;
    const hasPage = Number.isInteger(Number(page)) && Number(page) > 0;
    const valid = (status === 'located' || status === 'archive_table') && hasPage;
    const message = status === 'located' && !hasPage ? '缺少有效页码，位置待核' :
        translated(pdfStatuses, status) || '定位状态未记录';
    line('PDF 表位置', valid ? '第 ' + page + ' 页 · ' + message : message);
}
function show(id) {
    const c = cells.get(id);
    if (!c) return;
    const table = payload.tables[index];
    const v = payload.values[id];
    const contexts = contextEntries(v);
    const accepted = contexts.filter(e => e.accepted === true);
    const errorBound = accepted.some(e => e.field === 'error_type' && e.value);
    const groupBound = accepted.some(e => e.field === 'group');
    for (const b of buttons.values()) b.classList.remove('axis', 'selected');
    const axes = [...c.row_header_ids, ...c.column_header_ids, ...c.section_header_ids];
    for (const e of accepted) axes.push(e.source_id, e.header_id);
    for (const row of c.shared_row_contexts || []) axes.push(...row.row_header_ids);
    for (const row of v?.rows || []) {
        for (const d of row.named_descriptors || []) {
            axes.push(d.cell.id, ...d.cell.column_headers.map(h => h.id));
        }
    }
    for (const key of axes) buttons.get(key)?.classList.add('axis');
    buttons.get(id)?.classList.add('selected');
    detail.replaceChildren(element('h2', '原格核对'));
    detail.scrollTop = 0;
    line('原格文字', c.text || '原件空格');
    const caution = {
        compound_unresolved:'复合格或含数字的文字，尚未解析为单个数值。请核对原格和表注。',
        plus_minus:'正负号前后分别保留。请查表注确认误差类型。',
        standalone_uncertainty:'单独印刷的正负号及数字，请核对误差行与主值的关系。',
        parenthesized:'括号内外分别保留，需要核实括号的含义。',
        bracketed:'方括号内外分别保留，需要核实方括号的含义。',
        range:'此处为两个端点，请核对范围含义。',
        comparison:'保留原比较符，不能直接按等值取数。',
        code:'保留原文代码，请核对其含义。'
    }[v?.value?.kind];
    const resolved = errorBound && ['plus_minus','parenthesized','bracketed'].includes(v?.value?.kind);
    if (caution && !resolved && v?.field_purpose !== 'descriptor') {
        const alert = element('p', caution);
        alert.className = 'alert';
        detail.append(alert);
    }
    const permalink = element('a', id);
    permalink.href = '#' + encodeURIComponent(id);
    permalink.title = '此链接可以直接打开所选原格';
    line('原格 ID', permalink);
    line('位置', '第 ' + c.group + ' 组 · ' + c.section + ' ' + c.section_index +
        ' · 第 ' + c.row + (c.row_end && c.row_end !== c.row ? ' 至 ' + c.row_end : '') + ' 行 · ' +
        (c.col_start === null ? '无已分配物理列' : '第 ' + c.col_start + ' 至 ' + c.col_end + ' 列'));
    if (c.source_id) line('原 XML ID', c.source_id);
    showPdf(v);
    showContexts(contexts,v);
    if (v?.uncertainty_type && !contexts.some(e => e.field === 'error_type' && e.value === v.uncertainty_type)) {
        line('误差类型记录', String(v.uncertainty_type));
    }
    for (const [key, label] of [
        ['section_header_ids','所在区段'], ['row_header_ids','原表解析的基础行标签'], ['column_header_ids','列标题'],
        ['candidate_row_header_ids','待定同行标签'], ['inferred_row_context_ids','相邻行候选'],
        ['partial_column_header_ids','部分重叠的列标题']
    ]) {
        if (c[key]?.length) line(label, references(c[key]));
    }
    if (c.semantic_evidence) line('原始行列依据', translated(evidence, c.semantic_evidence));
    for (const [key,label] of [['blank_group_stub','首列留空 · 候选组名'],
                               ['adjacent_error_row','误差行 · 候选行名'],['possible_primary_cell','候选主值']]) {
        const links=v?.axis_candidates?.[key];
        const ids=(links || []).map(h=>h.id).filter(s=>!contexts.some(e=>e.field==='group' && e.ids.has(s)));
        if (ids.length) line(label,references(ids));
    }
    const quotes = new Set();
    for (const mention of v?.statistic_mentions || []) {
        if (mention.evidence==='table_note_candidate' && mention.quote && !errorBound &&
            !contexts.some(e=>e.field==='error_type' && String(e.text).includes(mention.quote))) quotes.add(mention.quote);
    }
    for (const quote of quotes) line('括号内数字 · 表注线索',quote);
    for (const row of c.shared_row_contexts || []) {
        line('共享范围第 ' + row.row + ' 行的标签', references(row.row_header_ids));
        if (row.candidate_row_header_ids?.length) line('共享行的待定标签', references(row.candidate_row_header_ids));
    }
    for (const row of v?.rows || []) {
        for (const d of row.named_descriptors || []) {
            const group = document.createDocumentFragment();
            group.append(references([d.cell.id]), '　列头 ', references(d.cell.column_headers.map(h => h.id)));
            line('逐值记录 · 第 ' + row.row + ' 行 · ' + d.name, group);
        }
        if (row.row_header_candidates?.length) {
            line('逐值记录 · 第 ' + row.row + ' 行待定标签', references(row.row_header_candidates.map(h => h.id)));
        }
        for (const d of row.candidate_named_descriptors || []) {
            const ref = document.createDocumentFragment();
            ref.append(references([d.cell.id]), '　列头 ', references(d.cell.column_headers.map(h => h.id)));
            line('逐值记录 · 第 ' + row.row + ' 行待核字段 · ' + d.name, ref);
        }
    }
    for (const key of c.row_context_ids || []) {
        const row = table.rows[key];
        if (row) line('第 ' + row.row + ' 行全部原格', references(row.cell_ids));
    }
    const hints = new Set([...(c.flags || []), ...(v?.flags || [])]);
    if (errorBound) {
        hints.delete('secondary_meaning_unresolved');
        hints.delete('uncertainty_type_unspecified');
    }
    if (groupBound) hints.delete('candidate_blank_group_stub');
    if (caution && !resolved && v?.field_purpose !== 'descriptor') {
        for (const key of ['secondary_meaning_unresolved', 'uncertainty_type_unspecified',
                           'standalone_uncertainty_needs_context', 'unresolved_numeric_expression',
                           'printed_code_meaning_unconfirmed']) hints.delete(key);
    }
    if (v?.field_purpose === 'descriptor') {
        hints.delete('unresolved_numeric_expression');
        hints.delete('secondary_meaning_unresolved');
    }
    if (hints.size) line('待核或排版提示', [...hints].map(f=>translated(flags,f)).join(' / '));
    if (v) {
        if (v.value) {
            const displayed = {...v.value};
            delete displayed.flags;
            line('数字或代码记录', element('code', JSON.stringify(displayed)));
        }
        if (v.units?.length) fold('原件中的单位线索', JSON.stringify(v.units, null, 2));
    }
    const fn = new Set([...(c.footnote_ids || []), ...(c.context_footnote_ids || []),
                        ...(v?.footnotes || []).map(n => n.reference)]);
    for (const n of table.notes) {
        if (n.id && fn.has(n.id)) line('原格或相关标题引用的脚注 ' + n.id, n.text);
    }
    if (v?.footnotes?.length) fold('数字记录关联的脚注', JSON.stringify(v.footnotes, null, 2));
    const otherNotes = table.notes.filter(n => !n.id || !fn.has(n.id));
    if (otherNotes.length) {
        detail.append(element('h3', '表级注释'));
        for (const note of otherNotes) {
            detail.append(element('p', [note.id, note.text].filter(Boolean).join(' ')));
        }
    }
    detail.append(element('h3', '原 XML'), element('pre', c.xml));
}
function selectTable(origin) {
    index = Number(choice.value);
    sheets.forEach((sheet, i) => { sheet.hidden = i !== index; });
    cells = new Map(payload.tables[index].cells.map(c => [c.id, c]));
    buttons = new Map(Array.from(sheets[index].querySelectorAll('button[data-cell]'), b => [b.dataset.cell, b]));
    detail.replaceChildren();
    const first = payload.tables[index].cells.find(c => c.role === 'data' && c.text) || payload.tables[index].cells[0];
    if (origin && cells.has(origin)) {
        show(origin);
        const button = buttons.get(origin);
        const box = button?.closest('details');
        if (box) box.open = true;
        button?.scrollIntoView({block:'nearest', inline:'nearest'});
    } else if (first) show(first.id);
    else detail.append(element('p', '本表没有可点击的来源格。'));
}
function followFragment() {
    let origin;
    try { origin = decodeURIComponent(location.hash.slice(1)); } catch { origin = null; }
    const sheet = sheets.findIndex(s => s.id === origin);
    const target = origin === '' ? 0 : sheet >= 0 ? sheet :
        payload.tables.findIndex(t => t.cells.some(c => c.id === origin));
    if (target < 0) {
        choice.selectedIndex = -1;
        sheets.forEach(s => { s.hidden = true; });
        detail.replaceChildren(element('p', '链接未匹配本文件的表或原格。请检查来源文件，或重新选择原表。'));
        return;
    }
    choice.value = String(target);
    selectTable(origin);
}
function navigate(id) {
    const hash = '#' + encodeURIComponent(id);
    if (location.hash === hash) followFragment();
    else location.hash = hash;
}
if (choice) {
    choice.addEventListener('change', () => navigate(sheets[Number(choice.value)].id));
    document.getElementById('sheets').addEventListener('click', event => {
        const b = event.target.closest('button[data-cell]');
        if (b) navigate(b.dataset.cell);
    });
    window.addEventListener('hashchange', followFragment);
    followFragment();
}
"""


