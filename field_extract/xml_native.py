"""Read publisher table cells, their exact origins and explicit CALS / JATS spans.

The SHA-256 identifies the immutable source bytes. Each origin keeps a namespace-
complete XML fragment, including attributes, inline markup, and significant spaces.
The human-readable text is a convenience projection, never a replacement for XML.
"""
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
import re

from lxml import etree

if __package__:
    from .xml_native_context import bind_context
else:
    from xml_native_context import bind_context


def _tag(node):
    return node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""


def _children(node, *names):
    return [c for c in node if _tag(c) in names]


def _first(node, name):
    return next((c for c in node if _tag(c) == name), None)


def _fragment(node):
    try:
        return etree.tostring(node, method="c14n", exclusive=True).decode()
    except etree.C14NError:
        return etree.tostring(node, encoding="unicode", with_tail=False)


def _text(node, omit_footnotes=()):
    if node is None:
        return ""
    def content(e):
        kind = _tag(e)
        if not kind:
            return "&" + e.name + ";" if isinstance(e, etree._Entity) else ""
        if omit_footnotes and kind in ("xref", "cross-ref", "cross-refs"):
            refs = (e.get("rid") or e.get("refid") or "").split()
            if refs and all(i in omit_footnotes for i in refs):
                return ""
        if kind in ("br", "vsp", "break"):
            return "\n"
        if kind in ("hsp", "mspace"):
            return " "
        if kind in ("alt-text", "alt-title", "annotation", "annotation-xml"):
            return ""
        # Avoid duplicating a TeX rendering and a MathML rendering of the same value.
        if kind == "alternatives":
            main = next((v for v in e if _tag(v) == "math"), None)
            main = next((v for v in e if _tag(v) == "tex-math"), None) if main is None else main
            return content(main) if main is not None else ""
        lead = e.text or ""
        return lead + "".join(content(c) + (c.tail or "") for c in e)
    return " ".join(content(node).split())


def _id(node):
    return node.get("id") or node.get("{http://www.w3.org/XML/1998/namespace}id", "")


def _note(node):
    return dict(id=_id(node), kind=_tag(node), text=_text(node), xml=_fragment(node))


def _refs(cell):
    ids = []
    for e in cell.iter():
        if _tag(e) in ("xref", "cross-ref", "cross-refs"):
            ids.extend((e.get("rid") or e.get("refid") or "").split())
    return list(dict.fromkeys(ids))


def _positive(raw, default=None):
    if raw is None:
        return default
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _specs(node, names, spans, width, issues):
    names, spans = names.copy(), spans.copy()
    current = 0
    seen = set()
    for col in _children(node, "colspec"):
        n = _positive(col.get("colnum"), current + 1)
        key = col.get("colname")
        if not n or n <= current or n > width or key and key in seen:
            issues.append("invalid_column_specification")
            continue
        current = n
        if key:
            names[key] = n
            seen.add(key)
    for s in _children(node, "spanspec"):
        if s.get("spanname"):
            spans[s.get("spanname")] = (s.get("namest"), s.get("nameend"))
    return names, spans


def _sections(node, cals):
    if cals:
        return [(_tag(s), s, _children(s, "row")) for s in _children(node, "thead", "tbody", "tfoot")]
    result, loose = [], []
    for c in node:
        tag = _tag(c)
        if tag == "tr":
            loose.append(c)
        elif tag in ("thead", "tbody", "tfoot"):
            if loose:
                result.append(("tbody", node, loose))
                loose = []
            result.append((tag, c, _children(c, "tr")))
    if loose:
        result.append(("tbody", node, loose))
    return result


def _span(e, cals, cursor, r, count, names, spans):
    if not cals:
        down = _positive(e.get("rowspan"), 1)
        across = _positive(e.get("colspan"), 1)
        if down == 0:  # HTML rowspan=0 ends at the end of this row group.
            down = count - r + 1
        if not down or not across:
            return None
        return cursor, cursor + across - 1, r + down - 1
    start, end = e.get("namest"), e.get("nameend")
    span_name = e.get("spanname")
    if span_name:
        if span_name not in spans or start or end or e.get("colname"):
            return None
        start, end = spans[span_name]
    if bool(start) != bool(end):
        return None
    start = start or e.get("colname")
    lo = names.get(start) if start else cursor
    hi = names.get(end) if end else lo
    down = _positive(e.get("morerows"), 0)
    if lo is None or hi is None or down is None:
        return None
    return lo, hi, r + down


def _html_width(node):
    # The header can reserve more space than later rows explicitly occupy.
    def declared(col):
        return _positive(col.get("span"), 1) or 1
    w = 0
    for child in _children(node, "colgroup", "col"):
        cols = _children(child, "col")
        w += sum(declared(c) for c in cols) if cols else declared(child)
    return w


def _layout_padding(e):
    if e.attrib or (e.text or "").strip() or (e.tail or "").strip():
        return False
    for child in e:
        name=child.tag
        if name not in ("{http://www.elsevier.com/xml/common/dtd}hsp",
                        "{http://www.elsevier.com/xml/common/dtd}vsp"):
            return False
        if set(child.attrib)!={"sp"} or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)",child.get("sp","")):
            return False
        if len(child) or (child.text or "").strip() or (child.tail or "").strip():
            return False
    return True


def _group(node, g, prefix, data, issues, note_map):
    cals = _tag(node) == "tgroup"
    width = _positive(node.get("cols")) if cals else _html_width(node)
    if cals and not width:
        issues.append("missing_declared_width")
    width = width or 0
    names, spans = _specs(node, {}, {}, width, issues) if cals else ({}, {})
    section_counts = Counter()
    group = dict(group=g, width=width, sections=[])
    for kind, sec, rows in _sections(node, cals):
        section_counts[kind] += 1
        sn = section_counts[kind]
        local_names, local_spans = _specs(sec, names, spans, width, issues) if cals else ({}, {})
        # Intervals keep large or invalid XML spans from materializing giant grids.
        occupied = [[] for _ in rows]
        rows_cells = []
        for r, row in enumerate(rows, 1):
            cursor, origins = 1, []
            entries = _children(row, "entry") if cals else _children(row, "td", "th")
            padding_from = len(entries) + 1
            if cals:
                for idx in range(len(entries)-1,-1,-1):
                    tail = entries[idx]
                    if not _layout_padding(tail):
                        break
                    padding_from = idx + 1
            has_vertical = bool(occupied[r-1])
            row_valid = True
            for i, e in enumerate(entries, 1):
                for l, u in sorted(occupied[r-1]):
                    if l <= cursor <= u:
                        cursor = u + 1
                cid = f"{prefix}.g{g}.{kind}{sn}.r{r}.e{i}"
                pos = _span(e, cals, cursor, r, len(rows), local_names, local_spans)
                flags = []
                l, u, end = pos or (None, None, None)
                valid = pos is not None and cursor <= l <= u and r <= end <= len(rows) and (not cals or u <= width)
                # Several publisher exports append empty XML entries after an
                # already complete horizontal row. Keep their original ordinals
                # without creating spurious columns or discarding source XML.
                padding = (cals and i>=padding_from and cursor>width and width>0 and row_valid and not has_vertical
                           and sum(b-a+1 for a,b in occupied[r-1])==width)
                if valid:
                    valid = not any(left <= u and l <= right for other in occupied[r-1:end] for left, right in other)
                if padding:
                    l, u, end = None, None, None
                    flags.append("unmapped_trailing_padding")
                elif not valid:
                    row_valid = False
                    flags.append("invalid_cell_span")
                    issues.append(f"{cid}:invalid_cell_span")
                else:
                    has_vertical |= end>r
                    for other in occupied[r-1:end]:
                        other.append((l, u))
                    group["width"] = max(group["width"], u)
                    cursor = u + 1
                refs = _refs(e)
                sub = {_tag(c) for c in e.iterdescendants()}
                text = _text(e)
                if re.search(r"[\uFFFD\uE000-\uF8FF]|(?<=\d)\s*[≿≾][mм]\b",text):
                    flags.append("suspect_source_glyph")
                media = bool(sub & {"graphic", "inline-graphic", "inline-figure", "glyph", "link", "object", "img"})
                if media:
                    flags.append("embedded_media")
                if any(not isinstance(c.tag, str) and isinstance(c, etree._Entity) for c in e.iterdescendants()):
                    flags.append("unresolved_xml_entity")
                if sub & {"table", "entrytbl"}:
                    flags.append("nested_table")
                    issues.append(f"{cid}:nested_table")
                if sub & {"math", "tex-math", "formula"}:
                    flags.append("math_markup")
                if sub & {"br", "vsp", "break"}:
                    flags.append("multiple_lines")
                scope = e.get("scope", "")
                role = e.get("role", "")
                foot = [key for key in refs if key in note_map]
                if any(len(note_map[key]) != 1 for key in foot):
                    flags.append("ambiguous_footnote_target")
                if any(_tag(x)=="xref" and x.get("ref-type") in ("fn","table-fn") and
                       any(key not in note_map for key in (x.get("rid") or "").split()) for x in e.iter()):
                    flags.append("unresolved_footnote_target")
                cell = dict(id=cid, group=g, section=kind, section_index=sn, row=r, index=i,
                            col_start=l, col_end=u, row_end=end, text=text, xml=_fragment(e),
                            source_id=_id(e), tag=_tag(e), source_role=role, scope=scope,
                            headers=e.get("headers", "").split(), reference_ids=refs, footnote_ids=foot,
                            flags=flags, role="padding" if padding else "data", column_header_ids=[], row_header_ids=[],
                            section_header_ids=[], inferred_row_context_ids=[])
                if foot:
                    cell["text_without_note_marks"] = _text(e, foot)
                if (len(e) and _tag(e[0])=="hsp" and not (e.text or "").strip()
                        and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",e[0].get("sp",""))):
                    cell["indent_sp"]=float(e[0].get("sp"))
                data.append(cell)
                origins.append(cid)
            rows_cells.append(origins)
        group["sections"].append(dict(section=kind, section_index=sn, row_count=len(rows),
                                      rows=rows_cells, missing_ranges=[]))
        group["sections"][-1]["_occupied"] = occupied
    for sec in group["sections"]:
        for r, intervals in enumerate(sec.pop("_occupied"), 1):
            holes = []
            start = 1
            for l, u in sorted(intervals):
                if start < l:
                    holes.append([start, l-1])
                start = max(start, u+1)
            if start <= group["width"]:
                holes.append([start, group["width"]])
            if holes:
                sec["missing_ranges"].append(dict(row=r, ranges=holes))
    return group


def _tables(root):
    # A JATS wrapper owns its caption, resource alternatives and footnotes. Never
    # flatten nested HTML tables into their parent or treat a TEI facsimile as JATS.
    def visit(e):
        tag = _tag(e)
        if tag == "table-wrap":
            candidates = [t for t in e.iterdescendants() if _tag(t) in ("table","tgroup") and
                          not any(_tag(p) in ("table","tgroup") for p in t.iterancestors() if p is not e and e in p.iterancestors())]
            if not candidates:
                yield e, e, False
            for t in candidates:
                yield e, t, len(candidates)>1
            return
        if tag == "table" and not e.tag.startswith("{http://www.tei-c.org/"):
            yield e, e, False
            return
        for child in e:
            yield from visit(child)
    yield from visit(root)


def parse_xml_tables(path_or_bytes):
    """Return all publisher tables, including unavailable or conflicting containers.

    Coordinates are one-based inclusive within group and section. JSON null slot
    coordinates indicate invalid provenance. Only the status 'structured' may be
    used as a source of physical grid positions. Semantic flags require review.
    """
    raw = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    digest = sha256(raw).hexdigest()
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.fromstring(raw, parser)
    note_map = defaultdict(list)
    for e in root.iter():
        if _tag(e) in ("fn", "footnote", "table-footnote") and _id(e):
            note_map[_id(e)].append(e)
    records = []
    for ordinal, (wrapper, t, multiple) in enumerate(_tables(root), 1):
        prefix = f"{digest[:16]}.t{ordinal}"
        tid = _id(t) or _id(wrapper) or f"table-{ordinal}"
        issues, cells, groups = [], [], []
        if multiple:
            issues.append("multiple_table_alternatives")
        if _tag(t) == "tgroup":
            parts = [t]
        else:
            parts = _children(t, "tgroup")
            if not parts and _children(t, "thead", "tbody", "tfoot", "tr"):
                parts = [t]
        for idx, part in enumerate(parts, 1):
            groups.append(_group(part, idx, prefix, cells, issues, note_map))
        note_elems = [e for e in wrapper.iterdescendants() if _tag(e) in ("fn","table-footnote","footnote","legend","source","table-wrap-foot")]
        for c in cells:
            for key in c["footnote_ids"]:
                note_elems.extend(note_map[key])
        notes = [_note(e) for e in dict.fromkeys(note_elems)]
        media = [dict(tag=_tag(e), attrs=dict(e.attrib)) for e in wrapper.iterdescendants()
                 if _tag(e) in ("graphic","inline-graphic","inline-figure","link","glyph","img")]
        if issues:
            status = "grid_conflict"
        elif any(c["text"] for c in cells if c["section"]=="tbody"):
            status = "structured"
        elif media:
            status = "image_only"
        else:
            status = "no_grid"
        counts = Counter(c["source_id"] for c in cells if c["source_id"])
        if any(n>1 for n in counts.values()):
            issues.append("duplicate_cell_source_id")
            status = "grid_conflict"
        byid = {c["id"]:c for c in cells}
        if status == "structured":
            # Keep the literal abbreviated heading. Only a unique table-note
            # definition of a design factor can additionally name its axis.
            aliases = defaultdict(set)
            for note in notes:
                for key, meaning in re.findall(
                        r"(?:^|[;.])\s*([A-Z]{1,4})\s*[:,=]\s*([^;.]+)", note["text"]):
                    aliases[key].add(meaning.strip())
            for cell in cells:
                if cell["section"] != "thead":
                    continue
                meanings = aliases.get(cell.get("text_without_note_marks",cell["text"]))
                if meanings and len(meanings)==1:
                    meaning = next(iter(meanings))
                    if re.fullmatch(r"tillage(?: practice| system)?|(?:crop |straw )?residue (?:retention|removal|management)(?: level| rate)?|irrigation (?:level|rate)|nitrogen (?:level|rate)", meaning, re.I):
                        cell["factor_definition"] = meaning
            for g in groups:
                bind_context(g, byid)
        else:
            for c in cells:
                c["flags"].append("unverified_grid")
        label_node, cap_node = _first(wrapper,"label"), _first(wrapper,"caption")
        records.append(dict(table_id=tid, wrapper_id=_id(wrapper), ordinal=ordinal,
                            label=_text(label_node), caption=_text(cap_node),
                            caption_xml=_fragment(cap_node) if cap_node is not None else "",
                            source_sha256=digest, source_xpath=root.getroottree().getpath(t),
                            status=status, issues=issues,
                            normalizations=[{"cell_id":c["id"], "rule":"unmapped_trailing_padding"}
                                            for c in cells if c["role"]=="padding"],
                            groups=groups, cells=cells, notes=notes, media=media))
    counts = Counter(r["table_id"] for r in records)
    for rec in records:
        if counts[rec["table_id"]]>1:
            rec["issues"].append("duplicate_table_id")
            rec["status"]="grid_conflict"
    return records

