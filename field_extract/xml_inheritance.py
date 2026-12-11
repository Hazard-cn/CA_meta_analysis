"""Physical row-block evidence. Never fill a blank source cell or classify an arm."""
from collections import defaultdict
import re

from .xml_caption_context import caption_context
from .xml_method_evidence import apply_methods


_SUMMARY = re.compile(r"(?:mean|average|total|subtotal)s?", re.I)
_BOUNDARY = re.compile(r"(?:grand\s+|overall\s+|all\s+)?(?:total|subtotal|overall|pooled|"
                       r"grand mean|all sites|all treatments)|(?:S\.?E\.?M?|S\.?D|LSD|CV|"
                       r"Pr\s*>|p[- ]?value|HSD|F[- ]?test)\b.*", re.I)


def _signature(targets):
    return tuple((v["col_start"], tuple(v["column_header_ids"]), tuple(v["section_header_ids"]))
                 for v in targets)


def _parts(row):
    """Only a real leading blank, followed by a row label and aligned leaves."""
    if len(row)<3 or any(v["row"]!=v["row_end"] or v["col_start"]!=v["col_end"]
                        or v["col_start"]!=k or v["headers"] or v.get("test_section")
                        for k,v in enumerate(row,1)):
        return None
    stub, sub, *targets = row
    if (stub["role"] not in ("blank","row_header") or sub["role"]!="row_header" or
            not sub["text"] or _BOUNDARY.fullmatch(sub["text"]) or
            any(v["role"] not in ("data","blank") for v in targets) or
            not any(v["role"]=="data" and v["text"] for v in targets)):
        return None
    return (tuple(stub["column_header_ids"]),tuple(sub["column_header_ids"]),_signature(targets))


def _repeated(rows, links):
    # Verify matching consecutive blocks, with different non-empty parents,
    # identical ordered child labels and the same physical section and columns.
    run=[]
    def flush():
        groups=defaultdict(list)
        for block in run:
            labels=tuple(r[1]["text"].casefold() for r in block)
            if len(labels)>1 and len(set(labels))==len(labels):
                groups[labels].append(block)
        for blocks in groups.values():
            if len({b[0][0]["text"].casefold() for b in blocks})<2:
                continue
            for block in blocks:
                origin=block[0][0]
                for row in block[1:]:
                    for v in row[2:]:
                        if v["role"]!="data" or row[1]["id"] not in v["row_header_ids"]:
                            continue
                        links[v["id"]].append(dict(
                            field="group", value=origin["text"], source_id=origin["id"],
                            text=origin["text"], scope="repeated_row_block", accepted=True,
                            blank_id=row[0]["id"], first_row=origin["row"], last_row=block[-1][0]["row"],
                            source_ids=[b[0][0]["id"] for b in blocks], child_ids=[r[1]["id"] for r in block]))
        run.clear()
    previous=None
    for row in rows:
        signature=_parts(row)
        if not signature or signature!=previous:
            flush()
        previous=signature
        if not signature:
            continue
        if row[0]["role"]=="row_header" and row[0]["text"]:
            run.append([row])
        elif run and row[0]["role"]=="blank" and not row[0]["text"]:
            run[-1].append(row)
        else:
            flush()
    flush()


def _summaries(rows,links):
    """Disambiguate repeated summary labels by their preceding physical rows.

    A block lists printed labels only. It does not identify the population
    used by the authors or imply that the cells were used in an average.
    """
    preceding=[]
    summaries=defaultdict(list)
    for row in rows:
        if not row or row[0]["col_start"]!=1 or any(
                v["row"]!=v["row_end"] or v.get("test_section") or v["headers"] for v in row):
            preceding=[]
            continue
        first=row[0]
        if first["role"]!="row_header" or _BOUNDARY.fullmatch(first["text"]):
            preceding=[]
            continue
        if not _SUMMARY.fullmatch(first["text"]):
            preceding.append(row)
            continue
        data=row[1:]
        stop=first["col_end"]
        if (preceding and data and
                all(v["role"] in ("data","blank") for v in data) and
                all(_signature([v for v in a if v["col_start"]>stop])==_signature(data)
                    for a in preceding)):
            labels=[[v for v in a if v["col_end"]<=stop and v["role"]=="row_header" and v["text"]]
                    for a in preceding]
            if all(labels):
                text=" / ".join(" | ".join(v["text"] for v in a) for a in labels)
                e=dict(field="summary_block", value=text, source_id=first["id"], text=first["text"],
                       source_ids=[v["id"] for a in labels for v in a], scope="preceding_rows",
                       first_row=preceding[0][0]["row"],last_row=preceding[-1][0]["row"],accepted=True)
                summaries[first["text"].casefold(),_signature(data)].append((e,data))
        preceding=[]
    for items in summaries.values():
        if len(items)>1:
            for evidence,targets in items:
                for c in targets:
                    if c["role"]=="data":
                        links[c["id"]].append(evidence)


def row_evidence(table,cells):
    links=defaultdict(list)
    for g in table["groups"]:
        for s in g["sections"]:
            if s["section"]!="tbody":
                continue
            rows=[[cells[k] for k in ids if cells[k]["role"]!="padding"] for ids in s["rows"]]
            _repeated(rows,links)
            _summaries(rows,links)
    return links


def _linked_marks(v):
    # A linked star survives separately from an exponent or footnote letter.
    # Preserve it as a printed symbol only, without assigning a p-value.
    if not v["value"].get("components") or v["value"].get("printed_marks"):
        return
    printed=re.findall(r"[*∗]{1,4}",v["raw_text"])
    if len(printed)!=1:
        return
    targets=[f for f in v["footnotes"] if f["owner_id"]==v["source_cell_id"] and len(f["targets"])==1]
    matches=[f for f in targets if re.match(re.escape(printed[0])+r"(?![*∗])",f["targets"][0]["text"].lstrip())
             and re.search(r"\bsignifican|\bp\s*[<>=≤≥]", f["targets"][0]["text"],re.I)]
    if len(matches)==1:
        v["value"]["printed_marks"]=printed[0]
        v["value"]["mark_reference"]=matches[0]["reference"]


def enrich_value(record,v,links):
    """Maintain literal axes separately from additional evidence and PDF scope."""
    context=list(links.get(v["source_cell_id"],()))
    context.extend(dict(field="section", value=h["text"], text=h["text"], source_id=h["id"],
                        scope="section_header", accepted="unspanned_section_candidate" not in v["flags"])
                   for h in v["axis_paths"]["section"])
    resolved=caption_context(record,v)
    apply_methods(record,v,resolved)
    v["paragraph_ids"]=record.get("paragraph_ids",[])
    context.extend(resolved["evidence"])
    v.update(inherited_context=context, uncertainty_type=resolved["error_type"],
             unit_text=resolved["unit"], depth_text=resolved["depth"], period_text=resolved["period"])
    for e in context:
        if e["field"]=="unit" and e["accepted"] and not any(
                u["text"]==e["value"] and u.get("source_cell_id")==e["source_id"] for u in v["units"]):
            unit=dict(text=e["value"],source_id=e["source_id"],scope=e["scope"],evidence="inherited_context")
            if e["scope"]=="cell_context":
                unit["source_cell_id"]=e["source_id"]
            v["units"].append(unit)
    if v["uncertainty_type"]:
        for flags in (v["flags"],v["value"]["flags"]):
            if "uncertainty_type_unspecified" in flags:
                flags.remove("uncertainty_type_unspecified")
    if any(e["field"]=="group" and e["accepted"] for e in context):
        v["axis_candidates"].pop("blank_group_stub",None)
        v["flags"]=[f for f in v["flags"] if f!="candidate_blank_group_stub"]
    v["flags"]=list(dict.fromkeys(v["flags"]+[f for f in resolved["flags"] if f!="context_not_measurement"]))
    _linked_marks(v)
    loc=record.get("pdf_location") or {}
    pages=loc.get("pages",[])
    status=loc.get("status","not_requested")
    if loc.get("evidence",{}).get("glyph_unverified"):
        v["flags"].append("pdf_table_glyph_unverified")
    if status in ("partial","unresolved"):
        v["flags"].append("pdf_table_location_unresolved")
    v.update(pdf_page=pages[0] if status in ("located","archive_table") and len(pages)==1 else None,
             pdf_location_status=status, pdf_table_pages=pages, pdf_table_regions=loc.get("regions",[]),
             pdf_sha256=record.get("pdf_sha256"))
    return v
