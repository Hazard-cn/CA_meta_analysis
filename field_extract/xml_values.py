"""Export traceable digit-bearing XML body cells and reported data codes, independent of PDFs."""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager, nullcontext
import csv
import gzip
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from lxml import etree
from table_evidence import text as value_text
from table_evidence import values as printed
from .xml_inheritance import enrich_value, row_evidence


DIGIT = re.compile(r"\d")
NAMED_FIELD = re.compile(
    r"(?:(?:sampling|study|experimental|cropping|soil|growing|management)\s+)?"
    r"(?:seasons?|years?|crops?|sites?|locations?|treatments?|cultivars?|depths?|layers?|"
    r"units?|stages?|phases?|methods?|scenarios?|models?|identifiers?|id|no\.?|codes?|groups?|"
    r"rotations?|varieties|variety|periods?|systems?|parameters?|variables?|regions?|"
    r"(?:experiment|treatment|sample|plot|site)\s+(?:ID|no\.?|code)|"
    r"calibration\s*(?:or|and|/)\s*(?:evaluation|validation))", re.I)
UNITS = re.compile(r"(?<![A-Za-z])(?:[kcmnµμm]?g|[kcmnµμm]?m|[kcmµμm]?mol|ha|[kmµμ]?L|m[lL]|"
                   r"[kMG]?Pa|dS|ppm|ppb|[kM]?J|[kM]?W|°C|%|‰|t)(?![A-Za-z])", re.I)
STATISTIC = re.compile(r"\b(?:means?|averages?|medians?|standard (?:deviations?|errors?)|"
                       r"std\.?\s*(?:dev|err)\.?|SD|SEM?|LSD|CV|confidence interval|correlation|"
                       r"coefficients?|p[- ]?values?|F[- ]?(?:statistics?|values?)|degrees of freedom|df|"
                       r"sample size|n(?=\s*=))\b", re.I)
FORMATTING = re.compile(r"<(?:[\w.-]+:)?(?:sup|superscript|sub|subscript|xref|cross-ref|cross-refs|"
                        r"br|break|vsp|math|tex-math|formula|glyph|object|img|graphic)\b", re.I)
REFERENCE = {"xref", "cross-ref", "cross-refs"}
MORE_CODES = re.compile(r"(?:n/?a|n/?r|not applicable|not available|not reported|not detected|"
                        r"below detection(?: limit)?|[<>≤]\s*(?:lod|loq|dl))", re.I)


def nonnumeric_code(cell):
    if cell["role"] != "data" or not cell["text"].strip():
        return None
    text = cell["text"]
    rec = printed.parse_line(text)
    if rec and rec["kind"] == "code":
        category = rec["code"]
    elif MORE_CODES.fullmatch(text):
        category = "printed_nonnumeric_code"
    else:
        return None
    return dict(kind="code", raw_code=text, code_category=category, components=[],
                flags=["printed_code_meaning_unconfirmed"])


def value_surface(cell):
    """Keep numeric footnote glyphs and exponent typography distinct from the base."""
    raw = cell["text"]
    if set(cell["flags"]) & {"embedded_media", "math_markup", "unresolved_xml_entity"}:
        return raw, ["complex_cell_markup"]
    if not FORMATTING.search(cell["xml"]):
        return raw, []
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        root = etree.fromstring(cell["xml"].encode(), parser)
    except etree.XMLSyntaxError:
        return raw, ["unresolved_cell_markup"]
    flags = []
    def contents(node):
        tag = etree.QName(node).localname if isinstance(node.tag,str) else ""
        if tag in ("br","break","vsp"):
            return "\x1f"
        if tag in ("hsp","mspace"):
            return " "
        if tag in REFERENCE:
            refs = (node.get("rid") or node.get("refid") or "").split()
            if refs and all(k in cell["footnote_ids"] for k in refs):
                return ""
            flags.append("unresolved_inline_reference")
            return ""
        inner = (node.text or "") + "".join(contents(k)+(k.tail or "") for k in node)
        if tag in ("sup", "superscript") and inner:
            return value_text.superscript(inner) if DIGIT.search(inner) else inner
        if tag in ("sub", "subscript") and DIGIT.search(inner):
            flags.append("numeric_subscript")
        return inner
    value=contents(root)
    if "\x1f" in value:
        parts=[s.strip() for s in value.split("\x1f")]
        while len(parts)>1 and not parts[-1]:
            parts.pop()
        if len(parts)==1:
            return parts[0], flags
        # A parenthesized second component may be printed on a separate
        # line. No rule here joins stacked unlabelled numbers.
        if len(parts)!=2 or not re.fullmatch(r"\([^()]+\)|\[[^\[\]]+\]",parts[1]):
            return raw, ["complex_cell_markup"]
        value=" ".join(parts)
    return value.strip(), flags


def numeric_form(cell):
    text, flags = value_surface(cell)
    if re.search("[₀-₉]", text):
        flags.append("numeric_subscript")
    if flags:
        return dict(kind="compound_unresolved", components=[], flags=flags)
    # Standard <= and >= are semantically identical to the single printed comparator.
    text = re.sub(r"^\s*(<=|>=)", lambda m: {"<=":"≤", ">=":"≥"}[m[1]], text)
    base = dict(kind="compound_unresolved", components=[], flags=[])
    standalone = re.fullmatch(r"±\s*("+printed.NUM+r")\s*(%)?", text.replace("−","-"))
    if standalone:
        part=printed.parse_line(standalone[1])
        if part and part["kind"]=="value":
            return dict(kind="standalone_uncertainty",components=[
                dict(syntax="plus_minus_amount", literal=part["mean_text"],
                     number=part["mean"],percent=bool(standalone[2]))],
                flags=[*part.get("notes",[]),"standalone_uncertainty_needs_context"])
    leading_marks = re.fullmatch(r"("+printed.NUM+r")\s*([a-hA-H]{1,4})\s*±\s*("+printed.NUM+r"%?)",
                                  text.replace("−","-"))
    if leading_marks:
        text=leading_marks[1]+" ± "+leading_marks[3]+leading_marks[2]
    rec = printed.parse_line(text)
    if rec is None or rec["kind"] not in ("value", "censored", "range"):
        base["flags"].append("unresolved_numeric_expression")
        return base
    base["flags"].extend(rec.get("notes", []))
    def component(syntax, literal, number):
        return dict(syntax=syntax, literal=literal, number=number)
    if rec["kind"] == "range":
        canonical = value_text.DASH_RE.sub("-", value_text.fold(text)).strip()
        match = printed.RANGE_RE.fullmatch(canonical)
        if match:
            base.update(kind="range", percent=rec["percent"], components=[
                component("first_endpoint", match["lo"], rec["low"]),
                component("second_endpoint", match["hi"], rec["high"])])
        return base
    if rec.get("suffix"):
        base["flags"].append("unresolved_trailing_text")
        return base
    base.update(kind="scalar", percent=rec["percent"], comparator=rec.get("comparator"),
                printed_letters=rec.get("letters"), printed_marks=rec.get("marks"))
    parts = [component("primary", rec["mean_text"], rec["mean"])]
    parts[0]["percent"] = rec["percent"]
    if rec.get("error_syntax"):
        base["kind"] = "plus_minus"
        parts.append(component("plus_minus_amount", rec["error_text"], rec["error"]))
        base["flags"].append("uncertainty_type_unspecified")
    elif rec.get("secondary_syntax"):
        base["kind"] = "parenthesized" if rec["secondary_syntax"] == "parentheses" else "bracketed"
        parts.append(component("secondary", rec["secondary_text"], rec["secondary_value"]))
    elif rec.get("comparator"):
        base["kind"] = "comparison"
    elif rec.get("letters") or rec.get("marks"):
        base["kind"] = "marked_scalar"
    if len(parts)>1:
        parts[1]["percent"] = bool(re.search(r"(?:±|∓|\+\s*/?\s*-|\(|\[)\s*(?:±\s*)?"
                                             r"[^()\[\]±∓%]+\s*%", text))
    if "multiple_lines" in cell["flags"] and len(parts)==2 and re.search(
            r"<(?:[\w.-]+:)?(?:br|break|vsp)\b[^>]*>(?:</[^>]+>)?\s*[\[(]",cell["xml"]):
        for i,part in enumerate(parts,1):
            part["printed_line"]=i
    if rec.get("secondary_letters"):
        base["secondary_letters"]=rec["secondary_letters"]
    base["components"] = parts
    return base


def unit_candidates(text):
    """Literal unit-like expressions; applicability to a scientific outcome is unassigned."""
    if re.fullmatch(r"[A-Z](?:[-/][A-Z])+",text):
        return []
    parts = re.findall(r"[(\[]([^()\[\]]+)[)\]]", text)
    hits = [p for p in parts if UNITS.search(p)]
    if not hits and UNITS.search(text) and (len(text)<35 and UNITS.match(text.strip()) or text.strip() in ("%","‰")):
        hits.append(text)
    if "%" in text and not any("%" in a for a in hits):
        hits.append("%")
    return list(dict.fromkeys(hits))


def field_name(cell, headers):
    if not headers:
        return ""
    leaf = headers[-1]
    if leaf["col_start"] != cell["col_start"] or leaf["col_end"] != cell["col_end"]:
        return ""
    if leaf.get("factor_definition"):
        return leaf["factor_definition"]
    name = re.sub(r"\s*[(\[][^()\[\]]+[)\]]\s*$", "", leaf.get("text_without_note_marks",leaf["text"])).strip()
    name = re.sub(r",\s*(?:cm|mm|m|days?|years?)$","",name,flags=re.I)
    return name if NAMED_FIELD.fullmatch(name) else ""


_ERROR_STUB = re.compile(r"(?:S\.?E\.?M?\.?|S\.?D\.?|standard (?:deviation|error)(?: of the mean)?)",re.I)
_BRACKET_NOTE = re.compile(
    r"\b(?:numbers?|values?)\s+in\s+(?:the\s+)?(?:brackets?|parenthes[ie]s)\s+"
    r"(?:is|are|represent|represents|indicate|indicates)\s+(?:the\s+)?"
    r"(standard (?:errors?(?: of the mean)?|deviations?)|SEM?|SD)\b",re.I)


def _layout_candidates(table, cells, names):
    """Preserve possible vertical context separately from explicit XML spans."""
    links={}
    for group in table["groups"]:
        for section in group["sections"]:
            if section["section"]!="tbody":
                continue
            previous={}
            group_stub=None
            for ids in section["rows"]:
                row=[cells[k] for k in ids if cells[k]["role"]!="padding"]
                if not row or row[0]["col_start"]!=1 or not any(v["text"] for v in row):
                    previous={}
                    group_stub=None
                    continue
                stub=row[0]
                targets=[v for v in row[1:] if v["role"]=="data" and v["text"] and
                         v["col_start"]==v["col_end"] and v["row"]==v["row_end"]]
                if stub["col_end"]!=1 or stub["row_end"]!=stub["row"] or not targets:
                    previous={}
                    group_stub=None
                    continue
                if _ERROR_STUB.fullmatch(stub["text"]):
                    for v in targets:
                        above=previous.get(v["col_start"])
                        if (above and v["text"].startswith("±") and
                                above["column_header_ids"]==v["column_header_ids"] and
                                above["section_header_ids"]==v["section_header_ids"] and
                                above["row_header_ids"] and DIGIT.search(above["text"])):
                            links[v["id"]]=("adjacent_error_row",above["row_header_ids"],above["id"])
                    previous={}
                    group_stub=None
                    continue
                previous={v["col_start"]:v for v in targets}
                # Empty leading cells are never filled. A repeated named
                # sub-axis plus matching leaf positions can suggest a group.
                if len(row)<3 or not names[row[1]["id"]] or not row[1]["text"]:
                    group_stub=None
                    continue
                signature=(tuple(row[1]["column_header_ids"]),tuple(
                    (v["col_start"],tuple(v["column_header_ids"]),tuple(v["section_header_ids"]))
                    for v in targets))
                if stub["role"]=="row_header" and stub["text"]:
                    group_stub=(stub["id"],signature)
                elif stub["role"]=="blank" and group_stub and signature==group_stub[1]:
                    for v in targets:
                        if v["col_start"]>row[1]["col_end"] and not v["headers"]:
                            links[v["id"]]=("blank_group_stub",[group_stub[0]],None)
                else:
                    group_stub=None
    return links


def iter_values(record):
    """Yield body origins containing a digit or a recognized nonnumeric data-cell code."""
    table = record["table"]
    if table["status"] != "structured":
        return
    cells = {c["id"]: c for c in table["cells"]}
    if len(cells) != len(table["cells"]):
        raise ValueError("重复的 XML 原格 ID")
    sha = table["source_sha256"]
    if record.get("sha256",sha) != sha:
        raise ValueError("原表记录与来源指纹不一致")
    if record.get("ordinal",table["ordinal"]) != table["ordinal"]:
        raise ValueError("原表记录与来源序号不一致")
    def ref(key):
        cell = cells[key]
        return {k:cell[k] for k in ("id","text","role","col_start","col_end","row","row_end",
                                     "text_without_note_marks","factor_definition") if k in cell}
    def path(keys):
        return [refs[k] for k in keys]
    refs = {k:ref(k) for k in cells}
    columns = {k:path(c["column_header_ids"]) for k,c in cells.items()}
    names = {k:field_name(c,columns[k]) for k,c in cells.items()}
    layout_links = _layout_candidates(table,cells,names)
    inherited = row_evidence(table,cells)
    neighbours = {k:dict(**refs[k], column_headers=columns[k]) for k in cells}
    row_index = {rid:row for g in table["groups"] for rid,row in g["row_contexts"].items()}
    note_index = defaultdict(list)
    table_notes = []
    for index,note in enumerate(table["notes"],1):
        table_notes.append(dict(scope="table",note_index=index,id=note["id"],kind=note["kind"],text=note["text"]))
        if note["id"]:
            note_index[note["id"]].append(note)
    for key,c in cells.items():
        if c["section"] != "tbody":
            continue
        code = None if DIGIT.search(c["text"]) else nonnumeric_code(c)
        if not DIGIT.search(c["text"]) and code is None:
            continue
        axes = dict(row=path(c["row_header_ids"]), column=columns[key], section=path(c["section_header_ids"]))
        candidates = {name:path(c.get(attr,[])) for name,attr in (
            ("row","candidate_row_header_ids"),("inferred_row","inferred_row_context_ids"),
            ("partial_column","partial_column_header_ids"))}
        shared = {s["row"]:s for s in c.get("shared_row_contexts",[])}
        rows, descriptor_ids, unit_ids = [], [], []
        flags = list(c["flags"])
        if key in layout_links:
            reason,parents,related=layout_links[key]
            candidates[reason]=path(parents)
            if related:
                candidates["possible_primary_cell"]=path([related])
            flags.append("candidate_"+reason)
        for row_id in c.get("row_context_ids",[]):
            row = row_index[row_id]
            raxis = shared.get(row["row"], {})
            row_keys = raxis.get("row_header_ids",c["row_header_ids"])
            by_name = defaultdict(list)
            for sid in row["cell_ids"]:
                if c.get("panel_stub_id") and sid!=c["panel_stub_id"]:
                    continue
                if sid != key and names[sid] and cells[sid]["text"]:
                    by_name[names[sid].casefold()].append(sid)
            named_context, unresolved_context = [], []
            for members in by_name.values():
                eligible = []
                for sid in members:
                    # A row-spanned result is shared. Shorter fields to its
                    # right can name individual parameters, not the shared model.
                    if (c["row_end"]>c["row"] and cells[sid]["col_start"]>c["col_end"] and
                            (cells[sid]["row"]>c["row"] or cells[sid]["row_end"]<c["row_end"]) and
                            sid not in row_keys):
                        continue
                    ranges = [h for h in columns[sid][:-1] if h["col_start"]<h["col_end"]]
                    same_block = bool(ranges and all(h["col_start"]<=c["col_start"]<=c["col_end"]<=h["col_end"]
                                                      for h in ranges))
                    if ranges and not same_block:
                        continue
                    eligible.append(sid)
                if len(eligible)>1:
                    # A unique, explicit headers attribute may select one repeated descriptor.
                    selected = [sid for sid in eligible if c["headers"] and sid in row_keys]
                    if len(selected)!=1:
                        unresolved_context.extend(dict(name=names[sid], cell=neighbours[sid],
                            evidence="repeated_named_column_unresolved") for sid in eligible)
                        flags.append("ambiguous_named_row_descriptor")
                        continue
                    eligible = selected
                for sid in eligible:
                    if names[sid].casefold() in ("unit","units") and sid not in row_keys:
                        if not any(unit_candidates(h["text"]) for h in columns[key]):
                            unit_ids.append(sid)
                        continue
                    descriptor_ids.append(sid)
                    named_context.append(dict(name=names[sid],cell=neighbours[sid],evidence="same_physical_row_named_column"))
            rows.append(dict(row_context_id=row_id, row=row["row"], row_headers=path(row_keys),
                             row_header_candidates=path(raxis.get("candidate_row_header_ids",c.get("candidate_row_header_ids",[]))),
                             named_descriptors=named_context, candidate_named_descriptors=unresolved_context,
                             cells=[neighbours[i] for i in row["cell_ids"]]))
        value = code if code is not None else numeric_form(c)
        flags.extend(value["flags"])
        owners = dict.fromkeys([key]+unit_ids+[h["id"] for a in axes.values() for h in a]+
                              [h["id"] for r in rows for h in r["row_headers"]]+descriptor_ids+
                              [h["id"] for sid in descriptor_ids for h in columns[sid]])
        units, stats, notes = [], [], []
        if value["kind"] in ("parenthesized","bracketed") and not names[key] and c["role"]=="data":
            for note in table_notes:
                for match in _BRACKET_NOTE.finditer(note["text"]):
                    stats.append(dict(text=match[1],quote=match[0],note_index=note["note_index"],
                                      scope="table",component="secondary",evidence="table_note_candidate"))
        if "%" in c["text"]:
            units.append(dict(text="%", source_cell_id=key, evidence="printed_in_value"))
        for sid in owners:
            owner = cells[sid]
            if (sid!=key or names[key]) and not c.get("test_section"):
                tokens = unit_candidates(owner["text"])
                if names[sid].casefold() in ("unit","units") and owner["text"] and not tokens:
                    tokens = [owner["text"]]
                units.extend(dict(text=u,source_cell_id=sid,evidence="source_context_candidate") for u in tokens)
                stats.extend(dict(text=m[0],source_cell_id=sid,evidence="source_context_candidate")
                             for m in STATISTIC.finditer(owner["text"]))
            for note_id in owner["footnote_ids"]:
                notes.append(dict(owner_id=sid, reference=note_id, targets=note_index[note_id]))
        role = c["role"]
        purpose = ("descriptor" if names[key] or role=="row_header" else
                   "structural_label" if role in ("column_header","section_header") else "unclassified_data")
        if c.get("test_section") and role=="data":
            purpose = "statistical_test"
            flags.append("statistical_test_section")
        elif role=="data" and any(h["text"].upper()=="LSD" for h in axes["row"]):
            purpose = "comparison_threshold"
            flags.append("lsd_row")
        elif role=="data" and value["kind"]=="standalone_uncertainty":
            purpose = "uncertainty_candidate"
        result = dict(sha256=sha, doi=record.get("doi",""), doi_status=record.get("doi_status",""),
                   xml=record.get("xml",""), ordinal=table["ordinal"], table_id=table["table_id"],
                   label=table["label"], caption=table["caption"], source_xpath=table["source_xpath"],
                   table_status=table["status"], source_cell_id=key, xml_element_id=c["source_id"], raw_text=c["text"],
                   raw_xml=c["xml"], group=c["group"], section=c["section"], section_index=c["section_index"],
                   row=c["row"], row_end=c["row_end"], index=c["index"], col_start=c["col_start"], col_end=c["col_end"],
                   role=role, field_purpose=purpose, semantic_evidence=c.get("semantic_evidence","physical_only"),
                   role_evidence=c.get("role_evidence",""), scientific_statistic=None, value=value, axis_paths=axes,
                   axis_candidates=candidates, row_contexts=rows, units=units, statistic_mentions=stats,
                   panel_stub_id=c.get("panel_stub_id"), reference_ids=c["reference_ids"],
                   footnotes=notes, table_notes=table_notes, flags=list(dict.fromkeys(flags)))
        yield enrich_value(record,result,inherited)


@contextmanager
def open_new(output, csv_output=False):
    """Atomically publish a new file; a stream is owned by its caller."""
    if hasattr(output,"write"):
        yield output
        return
    out = Path(output)
    if os.path.lexists(out):
        raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True)
    fd,name = tempfile.mkstemp(dir=out.parent,prefix=".xml-values-",suffix=".tmp")
    os.close(fd)
    tmp = Path(name)
    try:
        opener = gzip.open if out.suffix.lower()==".gz" else open
        with opener(tmp,"wt",encoding="utf-8-sig" if csv_output else "utf8",newline="") as handle:
            yield handle
        if os.name=="nt":
            os.rename(tmp,out)
        else:
            os.link(tmp,out)
    finally:
        tmp.unlink(missing_ok=True)


def json_records(source):
    if hasattr(source,"read"):
        context = nullcontext(source)
    else:
        path = Path(source)
        opener = gzip.open if path.suffix.lower()==".gz" else open
        context = opener(path,"rt",encoding="utf-8-sig")
    with context as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def write_values(source, output):
    """Read xml_file JSONL from path/stream, write JSONL and return source/record counts."""
    tables, kinds, roles, seen = Counter(), Counter(), Counter(), set()
    with open_new(output) as out:
        for record in json_records(source):
            t = record["table"]
            k = t["source_sha256"],t["ordinal"]
            if k in seen:
                raise ValueError("同一 XML 表重复输入")
            seen.add(k)
            tables[t["status"]] += 1
            for row in iter_values(record):
                out.write(json.dumps(row,ensure_ascii=False,separators=(",",":"),allow_nan=False)+"\n")
                kinds[row["value"]["kind"]] += 1
                roles[row["role"]] += 1
    return dict(tables=sum(tables.values()),table_status_counts=dict(tables),values=sum(kinds.values()),
                value_kind_counts=dict(kinds),role_counts=dict(roles))


CSV_FIELDS = ("sha256 doi doi_status xml ordinal table_id label caption source_xpath table_status source_cell_id "
              "xml_element_id group section section_index row row_end index col_start col_end role field_purpose "
              "role_evidence semantic_evidence raw_text value_kind primary_literal row_path column_path section_path "
              "named_descriptors scientific_statistic flags value axis_paths axis_candidates row_contexts units "
              "statistic_mentions reference_ids footnotes table_notes raw_xml "
              "inherited_context uncertainty_type unit_text depth_text period_text panel_stub_id paragraph_ids "
              "pdf_page pdf_location_status pdf_table_pages pdf_table_regions pdf_sha256").split()


def write_values_csv(source, output):
    """Write common scalar columns and every nested evidence field as readable JSON in CSV."""
    count = 0
    with open_new(output,csv_output=True) as out:
        writer = csv.DictWriter(out,fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in json_records(source):
            item = dict(row)
            item["value_kind"] = row["value"]["kind"]
            item["primary_literal"] = next((v["literal"] for v in row["value"]["components"] if v["syntax"]=="primary"),"")
            for ax in ("row","column","section"):
                item[ax+"_path"] = " → ".join(v["text"] for v in row["axis_paths"][ax])
            item["named_descriptors"] = [r["named_descriptors"] for r in row["row_contexts"]]
            for k,v in item.items():
                if isinstance(v,(dict,list)):
                    item[k] = json.dumps(v,ensure_ascii=False,separators=(",",":"))
            writer.writerow(item)
            count += 1
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", type=Path, help="xml_file 导出的逐表 JSONL")
    parser.add_argument("--out","-o",type=Path,required=True,help="新建的逐值 JSONL")
    parser.add_argument("--csv",type=Path,help="另存含嵌套来源记录的新 CSV")
    args = parser.parse_args(argv)
    try:
        if args.csv and (args.csv.resolve()==args.out.resolve() or os.path.lexists(args.csv)):
            raise ValueError("CSV 须使用独立的新文件名")
        stats = write_values(args.tables,args.out)
        if args.csv:
            stats["csv_records"] = write_values_csv(args.out,args.csv)
    except (OSError,ValueError,KeyError) as ex:
        print(f"逐值导出失败：{ex}",file=sys.stderr)
        return 1
    print(json.dumps(stats,ensure_ascii=False))
    return 0


if __name__=="__main__":
    sys.exit(main())

