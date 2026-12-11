"""Bound row, column, and body-section context for physical XML cell origins."""
from collections import defaultdict
import re


_NUMBER = re.compile(r"^[\s(<>=≤≥≈~±]*[+−-]?(?:\d|[.,]\d)")
_YEAR = re.compile(r"(?:18|19|20)\d{2}\b")
_CATEGORICAL_AXIS = re.compile(
    r"(?:(?:sampling|experimental|study|management|tillage|cropping|rotation|soil|residue|nitrogen|"
    r"fertili[sz]er|nutrient|cover crop|n|p|k)\s+)?"
    r"(?:seasons?|layers?|horizons?|treatments?|provinces?|regions?|sites?|locations?|factors?|"
    r"crops?|cultivars?|species|parameters?|propert(?:y|ies)|characteristics?|variables?|"
    r"soil types?|management|systems?|rotations?|practices?|groups?|units?|names?|classes|class|"
    r"categor(?:y|ies)|phases?|stages?|locations?|codes?|identifiers?|methods?|products?|"
    r"materials?|components?|sources?|operations?|descriptions?|labels?|symbols?|parts?)", re.I)
_QUANTITATIVE_AXIS = re.compile(
    r"(?:(?:soil|sampling|application|experimental|harvest|planting|sowing|measurement|"
    r"n|p|k|nitrogen|fertili[sz]er|irrigation)\s+){0,2}"
    r"(?:periods?|years?|depths?|layers?|doses?|rates?|months?|days?|dates?|time(?:\s+points?)?|replicates?)", re.I)
_DEPTH_RANGE=re.compile(r"\d+(?:\.\d+)?\s*[-–−]\s*\d+(?:\.\d+)?\s*(?:cm|mm|m)",re.I)
_TEST_HEADER = re.compile(r"(?:Pr(?:ob)?\s*[>≥]\s*F|P[- ]?values?)", re.I)
_UNIT = re.compile(r"^\((?=.*(?:\b(?:mg|kg|cm|mm|mol|g|m|ha|ppm|kpa|mpa|days?)\b|(?:mg|kg|cm|mm|mol|ha)[A-Z−⁻⁰-⁹0-9]|%)).+\)$", re.I)
_CODE_HEADER = re.compile(r"(?:(?:treatment|plot|field|sample|site|experiment|trial|group|class|study|"
                          r"location|profile|crop|replicate|observation)\s+)?(?:no\.?|number|id|identifier|code)|"
                          r"(?:treatment|site|plot|sample|experiment|group|class)",re.I)
_MARKER = re.compile(r"(?:[-–—*.†‡+±/]+|n\.?\s*s\.?|n\.?\s*a\.?|n/?d|na/n|nil|missing|not reported|"
                     r"n/a|n/r|nd|bdl|below detection)",re.I)
_MEASURE_HEADER = re.compile(r"\b(?:mean|median|variance|ratio|yield|concentration|probability|"
                             r"standard error|standard deviation|p-value|se|sd)\b|%",re.I)


def _flag(c, name):
    if name not in c["flags"]:
        c["flags"].append(name)


def _unique(ids):
    return list(dict.fromkeys(ids))


def _number(c):
    return bool(_NUMBER.match(c["text"]))


def _label(c):
    return bool(c["text"]) and not _number(c)


def _explicit_row(c):
    return c["source_role"] in ("rowhead","rowheader","rowgroup") or c["scope"] in ("row","rowgroup")


def _overlap(a, b):
    return a["col_start"] <= b["col_end"] and b["col_start"] <= a["col_end"]


def _in_column(label, cell):
    return label["col_start"] <= cell["col_start"] and cell["col_end"] <= label["col_end"]


def _section_row(row, width):
    printed = [c for c in row if c["text"]]
    if len(printed) != 1:
        return None
    c = printed[0]
    if c["col_start"] != 1 or not (_label(c) or _YEAR.fullmatch(c["text"])):
        return None
    # A singleton in a row of all blank observation cells is ambiguous without
    # an explicit group declaration. Such a label is kept as a flagged candidate.
    if c["col_end"]==width or c["source_role"]=="rowgroup" or c["scope"]=="rowgroup":
        return c, True
    if len(row)>1:
        return c, False
    return None


def _body_columns(row, following, group_label):
    values=[c for c in row if c["text"]]
    if not following or len(values)<2:
        return False
    # Column metadata may be embedded in a body after a section title, or may
    # repeat an explicit year pair. Never promote an arbitrary qualitative row.
    if any(_number(c) and not _YEAR.match(c["text"]) for c in values):
        return False
    explicit = any(c["scope"] in ("col","colgroup") or c["source_role"]=="colgroup" for c in values)
    repeated_years = len([c for c in values if _YEAR.match(c["text"])])>=2
    return (explicit or group_label is not None or repeated_years) and any(_number(c) for c in following)


def _column_paths(c, head_rows):
    path = []
    for band in head_rows:
        overlaps=[h for h in band if _overlap(h,c)]
        full=[h for h in overlaps if h["text"] and _in_column(h,c)]
        if any(h["text"] and not _in_column(h,c) for h in overlaps):
            _flag(c,"partial_column_header_span")
            c.setdefault("partial_column_header_ids",[]).extend(h["id"] for h in overlaps if h["text"] and not _in_column(h,c))
        if not full and any(h["text"] for h in band):
            if not overlaps:
                _flag(c,"missing_column_header_slot")
            elif not any(h["text"] for h in overlaps):
                _flag(c,"unlabelled_parent_slot")
        path.extend(h["id"] for h in full)
    return _unique(path)


def _descriptor(c, heads):
    labels=[h for band in heads for h in band if h["col_start"]==c["col_start"]
            and h["col_end"]==c["col_end"] and h["text"]]
    # A unit-only tier augments the heading above it. A substantive outcome
    # heading must stand on its own even if its parent is named "System".
    for label in reversed(labels):
        if label.get("factor_definition"):
            return label["factor_definition"].casefold()
        h=label.get("text_without_note_marks",label["text"]).casefold().strip()
        h=re.sub(r",\s*(?:cm|mm|m|days?|years?)$","",h)
        if _UNIT.fullmatch(h):
            continue
        unit=re.search(r"\s*(\([^()]+\))$",h)
        if unit and _UNIT.fullmatch(unit[1]):
            h=h[:unit.start()].strip()
        if _QUANTITATIVE_AXIS.fullmatch(h) or (_label(c) and _CATEGORICAL_AXIS.fullmatch(h)):
            return h
        return ""
    return ""


def _row_stubs(row_cells, heads):
    stubs = []
    for c in row_cells:
        if _explicit_row(c) or c["tag"]=="th" and c["scope"] not in ("col", "colgroup"):
            if c["text"]:
                stubs.append(c)
            continue
        if not c["text"]:
            continue
        descriptor=_descriptor(c, heads)
        # A numerical axis must occupy the leading descriptor block and leave
        # an actual observation to its right. Never classify by a substring.
        numerical_axis = (_number(c) and (descriptor or (c["col_start"]==1 and _DEPTH_RANGE.fullmatch(c["text"]))) and
                          any(_number(d) and d["col_start"]>c["col_end"] for d in row_cells))
        if numerical_axis or (_label(c) and (descriptor or c["col_start"]==1)):
            stubs.append(c)
            continue
        break
    return stubs


def _in_panel(stub, cell, heads):
    """A repeated leaf under separate spanning headings belongs to its own panel."""
    for band in heads:
        for h in band:
            if (not h["text"] or h["col_start"]==h["col_end"] or
                    not _in_column(h,stub) or _in_column(h,cell)):
                continue
            if any(b["text"] and b["col_start"]<b["col_end"] and _in_column(b,cell) for b in band):
                for tier in heads:
                    labels={k["text"].casefold() for k in tier if k["text"] and
                            k["col_start"]==stub["col_start"] and k["col_end"]==stub["col_end"]}
                    if any(k["text"].casefold() in labels and not _in_column(h,k) for k in tier):
                        return False
    return True


def _paired_stubs(occupied, heads):
    """Recognise adjacent [condition, value] panels even for numeric years.

    Restrict this to alternating, explicitly named pairs. Two repeated
    descriptors in an arbitrary header do not establish a panel boundary.
    Keep an empty local stub as a boundary, never reuse the left panel.
    """
    if len(occupied)<4 or len(occupied)%2 or len(heads)!=1:
        return {}
    band=heads[0]
    if len(band)!=len(occupied) or any(
            h["col_start"]!=h["col_end"] or c["col_start"]!=h["col_start"] or
            c["col_end"]!=h["col_end"] or c["row"]!=c["row_end"]
            for h,c in zip(band,occupied)):
        return {}
    labels=[h["text"].strip().casefold() for h in band]
    if (not re.fullmatch(r"(?:treatments?|sites?|locations?|years?|dates?|periods?|crops?|cultivars?)",labels[0])
            or any(s!=labels[0] for s in labels[::2])
            or any(not s or s==labels[0] or _CATEGORICAL_AXIS.fullmatch(s) or _QUANTITATIVE_AXIS.fullmatch(s)
                   for s in labels[1::2])):
        return {}
    return {v["id"]:h for h,v in zip(occupied[::2],occupied[1::2])}


def _row_path(c, occupied, stubs, heads):
    eligible=[h for h in stubs if h["col_end"]<c["col_start"]]
    # Some tables place the same descriptor (Crop, Treatment, etc.) before
    # each year's measurements. Retain the descriptor of the current block.
    dimensions=defaultdict(list)
    for h in occupied:
        name=_descriptor(h,heads)
        if name and h["text"] and (h in stubs or _label(h)):
            dimensions[name].append(h)
    for matches in dimensions.values():
        if len(matches)<2 and matches[0] in stubs:
            continue
        eligible=[h for h in eligible if h not in matches]
        left=[h for h in matches if h["col_end"]<c["col_start"]]
        if left:
            eligible.append(left[-1])
    return _unique(h["id"] for h in sorted(eligible,key=lambda v:v["col_start"]) if _in_panel(h,c,heads))


def _active_columns(row, prior, year_only):
    # A body subheading replaces stale local labels. Only a genuine common
    # set of year groups can be inherited over a new subheading unambiguously.
    if year_only:
        prior=[band for band in prior if any(_YEAR.search(h["text"]) for h in band)
               and all(not h["text"] or _YEAR.search(h["text"]) for h in band)]
    return prior+[row]


def _linked_headers(c, named):
    ordered, visited=set(), set()
    result=[]
    def visit(key):
        h=named.get(key)
        if h is None or h["group"]!=c["group"]:
            _flag(c,"unresolved_header_reference")
            return
        if key in visited or h is c:
            _flag(c,"cyclic_header_reference")
            return
        if key in ordered:
            return
        visited.add(key)
        for parent in h["headers"]:
            visit(parent)
        visited.remove(key)
        ordered.add(key)
        result.append(h)
    for key in c["headers"]:
        visit(key)
    return result


def _pair_units(records):
    # Promote no unstated vertical span. Offer a typed candidate only when
    # two or more adjacent name/unit pairs repeat the same depth coordinates.
    pairs = []
    for (a, ra), (b, rb) in zip(records,records[1:]):
        if not a or not b or len(a)<3 or len(b)<3 or rb!=ra+1:
            continue
        if (a[0]["col_start"]!=b[0]["col_start"] or a[0]["col_end"]!=b[0]["col_end"] or
                not _label(a[0]) or _UNIT.fullmatch(a[0]["text"]) or not _UNIT.fullmatch(b[0]["text"])):
            continue
        if (a[1]["col_start"]!=b[1]["col_start"] or not _number(a[1]) or not _number(b[1]) or
                a[1]["text"]==b[1]["text"] or not any(_number(c) for c in a[2:]) or not any(_number(c) for c in b[2:])):
            continue
        pairs.append((a,b,(a[1]["text"],b[1]["text"])))
    for a,b,signature in pairs:
        if sum(sig==signature for _,_,sig in pairs)<2:
            continue
        for row in (a,b):
            for c in row[2:]:
                if c["role"]=="data" and c["text"]:
                    _flag(c,"paired_stub_unit")
                    c["inferred_row_context_ids"]=[a[0]["id"],b[0]["id"]]



def _axis_profile(segment, byid):
    """Describe only the contiguous leading fields in one local body section."""
    seen=defaultdict(dict)
    downstream=defaultdict(set)
    for _, members in segment:
        quantitative=[c["col_start"] for c in members if _number(c) and c["role"]!="row_header"]
        last_value=max(quantitative,default=0)
        for c in members:
            if c["text"] and not _MARKER.fullmatch(c["text"]):
                seen[c["col_start"]][c["id"]]=c
                if c["col_end"]<last_value:
                    downstream[c["col_start"]].add(c["id"])
    profile={}
    first_unresolved=False
    for col,samples in sorted(seen.items()):
        values=list(samples.values())
        # Repeated scope or explicit dimensions can be trusted without a corpus
        # dictionary. Numerical candidate fields never authorize later outcomes.
        heads={byid[i]["text"].casefold().strip() for v in values for i in v["column_header_ids"]
               if byid[i]["col_start"]==v["col_start"] and byid[i]["col_end"]==v["col_end"] and byid[i]["text"]}
        declared=all(v["role"]=="row_header" for v in values)
        identifiers=any(_CODE_HEADER.fullmatch(t) for t in heads)
        count=len(downstream[col])
        categorical=all(_label(v) and not _MARKER.fullmatch(v["text"]) for v in values)
        integer_codes=all(re.fullmatch(r"\d+",v["text"]) for v in values)
        id_codes=all(re.fullmatch(r"\d+(?:[.):\-]\s*[A-Za-z][\w -]*)?",v["text"]) or _label(v) for v in values)
        numeric=any(_number(v) for v in values)
        meaningful_names={t for t in heads if not _UNIT.fullmatch(t)}
        measured=any(_UNIT.fullmatch(t) or _MEASURE_HEADER.search(t) or _YEAR.search(t) or
                     any(_UNIT.fullmatch(u) for u in re.findall(r"\([^()]+\)",t)) for t in heads)
        # A nonempty first column with numeric values and no explanatory heading
        # can be a dose/ID or a measurement. Expose it only as a possibility.
        if col==1 and numeric and count and not meaningful_names and not declared:
            profile[col]="unlabelled_numeric_candidate"
            first_unresolved=True
            continue
        if declared:
            profile[col]="existing"
        elif identifiers and id_codes and count:
            profile[col]="named_identifier"
        elif col==1 and integer_codes and count and not measured:
            profile[col]="unlabelled_numeric_candidate"
            first_unresolved=True
        elif categorical and count>=2:
            # Repeated short letters may be significance annotations. A named
            # descriptor takes precedence; unlabelled letters stay candidates.
            short_marks=all(re.fullmatch(r"[a-zA-Z]",v["text"]) for v in values)
            named=all(_descriptor(v,[[byid[i] for i in v["column_header_ids"]]]) for v in values)
            unit_marked=any(_UNIT.fullmatch(t) or _MEASURE_HEADER.search(t) or any(_UNIT.fullmatch(u) for u in re.findall(r"\([^()]+\)",t)) for t in heads)
            profile[col]=("named_category" if named else
                          "qualitative_candidate" if short_marks or first_unresolved or unit_marked else "repeated_qualitative_prefix")
        elif categorical and count:
            profile[col]="qualitative_candidate"
        elif numeric:
            break
        else:
            break
    return profile


def _evidence(c, byid):
    if _explicit_row(c) or c["tag"]=="th":
        return "explicit_xml_role"
    if _descriptor(c,[[byid[i] for i in c["column_header_ids"]]]):
        return "named_descriptor"
    return "leading_label"


def _enrich_segment(segment, byid):
    profile=_axis_profile(segment,byid)
    referenced={key for _,members in segment for c in members for key in c["row_header_ids"]}
    for _,members in segment:
        for h in members:
            if h["role"]=="row_header" and not h.get("role_evidence"):
                h["role_evidence"]=_evidence(h,byid)
            elif h["role"]=="data" and h["id"] in referenced and _label(h) and _evidence(h,byid)=="named_descriptor":
                h["role"]="row_header"
                h["role_evidence"]="named_descriptor"
            elif (h["role"]=="data" and h["text"] and not _MARKER.fullmatch(h["text"]) and
                  profile.get(h["col_start"]) in ("named_identifier","named_category","repeated_qualitative_prefix")):
                kind=profile[h["col_start"]]
                h["role"]="row_header"
                h["role_evidence"]=kind
                h["_new_stub"]=True
    for ri,members in segment:
        for c in members:
            if c["role"]!="data" or not c["text"]:
                continue
            # Explicit data-to-header links are authoritative for this cell.
            # Leave all other physical neighbours available in the row inventory.
            inferred=[];candidates=[]
            for h in members:
                if h["col_end"]>=c["col_start"] or not h["text"] or _MARKER.fullmatch(h["text"]):
                    continue
                if h.get("_new_stub") and not c["headers"]:
                    inferred.append(h["id"])
                elif profile.get(h["col_start"]) in ("qualitative_candidate","unlabelled_numeric_candidate") and h["role"]!="row_header":
                    candidates.append(h["id"])
            shared=next((s for s in c.get("shared_row_contexts",[]) if s["row"]==ri),None)
            labels=shared["row_header_ids"] if shared is not None else c["row_header_ids"]
            if c["row"]==ri or shared is not None:
                labels[:]=sorted(_unique(labels+inferred),key=lambda i:byid[i]["col_start"])
                if shared is not None:
                    shared["candidate_row_header_ids"]=candidates
                if c["row"]==ri:
                    c["row_header_ids"]=list(labels)
                    c["candidate_row_header_ids"]=candidates
            if candidates:
                _flag(c,"unresolved_row_axis_candidate")
            if any(byid[i].get("role_evidence")=="repeated_qualitative_prefix" for i in labels):
                _flag(c,"inferred_row_header")
            if labels and "no_row_header" in c["flags"] and c["row"]==ri:
                c["flags"].remove("no_row_header")


def _row_contexts(group,byid):
    """Keep each original neighbour accessible without declaring it a row label."""
    index={}
    for sec in group["sections"]:
        if sec["section"]!="tbody":
            continue
        segment=[];active=[]
        for ri,ids in enumerate(sec["rows"],1):
            origins=[byid[key] for key in ids if byid[key]["role"]!="padding"]
            active=[c for c in active if c["row_end"]>=ri]+origins
            members=sorted(active,key=lambda c:c["col_start"])
            key=f'g{group["group"]}.tbody{sec["section_index"]}.r{ri}'
            index[key]={"row":ri,"section_index":sec["section_index"],"cell_ids":[c["id"] for c in members]}
            for c in members:
                c.setdefault("row_context_ids",[]).append(key)
            roles={c["role"] for c in origins if c["text"]}
            if roles & {"column_header","section_header"}:
                if segment:
                    _enrich_segment(segment,byid);segment=[]
            elif roles:
                segment.append((ri,members))
        if segment:
            _enrich_segment(segment,byid)
    group["row_contexts"]=index


def _semantic_category(c,byid):
    # This grades XML evidence only. Complete scientific interpretation may need
    # information that neither the table nor its caption supplies.
    if not c["row_header_ids"] or not c["column_header_ids"]:
        return "physical_only"
    if c["flags"]:
        return "review_required"
    row=[byid[i].get("role_evidence","") for i in c["row_header_ids"]]
    declared_column=all(byid[i]["section"]=="thead" or byid[i]["scope"] in ("col","colgroup")
                        for i in c["column_header_ids"])
    if c["headers"] or (declared_column and all(r=="explicit_xml_role" for r in row)):
        return "explicit_xml_axes"
    if declared_column and all(r in ("explicit_xml_role","named_descriptor","named_identifier","named_category") for r in row):
        return "named_axes"
    return "layout_inferred"


def bind_context(group, byid):
    base=[]
    # head_rows include preceding rowspans so lower rows do not introduce
    # fictitious missing headings. Duplicated references are removed per cell.
    for sec in group["sections"]:
        if sec["section"]!="thead":
            continue
        live=[]
        for ri, ids in enumerate(sec["rows"],1):
            row=[byid[i] for i in ids if byid[i]["role"]!="padding"]
            for h in row:
                h["role"]="column_header" if h["text"] else "blank"
            live=[h for h in live if h["row_end"]>=ri]+row
            base.append(sorted(live,key=lambda v:v["col_start"]))
    explicit_ids={c["source_id"]:c for c in byid.values() if c["source_id"]}
    for sec in group["sections"]:
        if sec["section"]=="tfoot":
            for ids in sec["rows"]:
                for i in ids:
                    byid[i]["role"]="footnote"
            continue
        if sec["section"]!="tbody":
            continue
        rows=[[byid[i] for i in ids if byid[i]["role"]!="padding"] for ids in sec["rows"]]
        group_label=None
        inherited_explicit=False
        after_group=False
        local=[]
        live=[]
        records=[]
        shared=[]
        leading=True
        html_rowgroup=None
        test_band=None
        indent_run=0
        for ri,row in enumerate(rows,1):
            live=[c for c in live if c["row_end"]>=ri]+row
            occupied=sorted(live,key=lambda c:c["col_start"])
            nonblank=[c for c in row if c["text"]]
            if test_band and (ri>test_band[1] or not nonblank):
                test_band=None
            # A local test heading may occupy the rest of the row next to a
            # row-spanned factor. Its scope ends with that factor.
            if len(nonblank)==1 and _TEST_HEADER.fullmatch(nonblank[0]["text"]):
                h=nonblank[0]
                parents=[p for p in occupied if p["row"]<ri and p["col_end"]<h["col_start"]]
                if parents and h["col_end"]==group["width"] and h["col_end"]>h["col_start"]:
                    test_band=(h,min(p["row_end"] for p in parents))
                    for item in row:
                        item["role"]="section_header" if item is h else "blank"
                    continue
            declared_group=[c for c in row if c["scope"]=="rowgroup" and c["text"]]
            if declared_group:
                html_rowgroup=declared_group[0]
            implicit_head=leading and nonblank and all(c["tag"]=="th" and not _explicit_row(c) for c in nonblank)
            if implicit_head:
                for c in row:
                    c["role"]="column_header" if c["text"] else "blank"
                local.append(occupied)
                continue
            leading=False
            maybe_group=_section_row(occupied,group["width"])
            if maybe_group:
                test_band=None
                indent_run=0
                group_label,inherited_explicit=maybe_group
                for c in row:
                    c["role"]="section_header" if c is group_label else "blank"
                if not inherited_explicit:
                    _flag(group_label,"unspanned_section_candidate")
                after_group=True
                local=[]
                continue
            # A repeated leading hsp is layout evidence of indented children.
            # End their span on return to the parent's level, before processing
            # the first unindented sibling. Spaces internal to units do not count.
            if (group_label and nonblank and nonblank[0]["col_start"]==1 and
                    nonblank[0]["col_end"]==1 and len(nonblank)>1):
                if nonblank[0].get("indent_sp",0)>group_label.get("indent_sp",0):
                    indent_run+=1
                else:
                    if indent_run>=2 and _label(nonblank[0]):
                        group_label=None
                        local=[]
                        after_group=False
                        for item in row:
                            _flag(item,"section_end_by_indent")
                    indent_run=0
            if _body_columns(row,rows[ri] if ri<len(rows) else [],group_label if after_group else None):
                for c in row:
                    c["role"]="column_header" if c["text"] else "blank"
                local=[row]
                after_group=False
                continue
            after_group=False
            head_rows=_active_columns(local[-1],base,True) if local and base else base+local
            stubs=_row_stubs(occupied,head_rows)
            paired=_paired_stubs(occupied,head_rows)
            for prior in shared:
                if prior["row"]<ri<=prior["row_end"]:
                    prior["shared_row_contexts"].append(dict(row=ri,row_header_ids=_row_path(prior,occupied,stubs,head_rows)))
            for c in row:
                if not c["text"]:
                    c["role"]="blank" if "embedded_media" not in c["flags"] else "data"
                elif c in stubs:
                    c["role"]="row_header"
                if c["headers"]:
                    refs=_linked_headers(c,explicit_ids)
                    c["column_header_ids"]=[h["id"] for h in refs if not _explicit_row(h) and h["role"]=="column_header"]
                    c["row_header_ids"]=[h["id"] for h in refs if _explicit_row(h) or h["role"]=="row_header"]
                    if any(h["id"] not in c["column_header_ids"]+c["row_header_ids"] for h in refs):
                        _flag(c,"unclassified_header_reference")
                else:
                    c["column_header_ids"]=_column_paths(c,head_rows)
                    c["row_header_ids"]=_row_path(c,occupied,stubs,head_rows)
                    if c["id"] in paired:
                        h=paired[c["id"]]
                        c["panel_stub_id"]=h["id"]
                        c["row_header_ids"]=[h["id"]] if h["text"] and not _MARKER.fullmatch(h["text"]) else []
                    elif paired:
                        c["panel_stub_id"]=c["id"]
                        c["row_header_ids"]=[]
                        if c["text"] and not _MARKER.fullmatch(c["text"]):
                            c["role"]="row_header"
                            c["role_evidence"]="named_descriptor"
                if group_label:
                    c["section_header_ids"]=[group_label["id"]]
                    if not inherited_explicit:
                        _flag(c,"unspanned_section_candidate")
                if html_rowgroup and html_rowgroup is not c:
                    c["section_header_ids"]=_unique([html_rowgroup["id"],*c["section_header_ids"]])
                if test_band and _in_column(test_band[0],c):
                    c["section_header_ids"]=_unique([*c["section_header_ids"],test_band[0]["id"]])
                    c["test_section"]=True
                if c["role"]=="data":
                    if not c["column_header_ids"]:
                        _flag(c,"no_column_header")
                    if not c["row_header_ids"]:
                        _flag(c,"no_row_header")
                    if c["row_end"]>c["row"]:
                        _flag(c,"shared_rows")
                        c["shared_row_contexts"]=[dict(row=ri,row_header_ids=list(c["row_header_ids"]))]
                        shared.append(c)
            if nonblank:
                records.append((row,ri))
        _pair_units(records)
    _row_contexts(group,byid)
    for c in byid.values():
        if c["group"]!=group["group"]:
            continue
        # A separate unit column is metadata for an adjacent measurement.
        # It does not define a treatment in a subsequent, independently
        # labelled panel that supplies its own units.
        if (c["role"]=="data" and not c["headers"] and
                any(byid[i]["col_start"]<byid[i]["col_end"] and
                    any(_UNIT.fullmatch(u) for u in re.findall(r"\([^()]+\)",byid[i]["text"]))
                    for i in c["column_header_ids"])):
            for context in [c,*c.get("shared_row_contexts",[])]:
                context["row_header_ids"]=[i for i in context["row_header_ids"]
                    if not any(byid[k]["text"].casefold() in ("unit","units")
                               for k in byid[i]["column_header_ids"])]
        axes=[byid[key] for attr in ("column_header_ids","row_header_ids","section_header_ids")
              for key in c[attr]]
        c["context_footnote_ids"]=_unique(key for h in [c,*axes] for key in h["footnote_ids"])
        if any(h["flags"] and set(h["flags"]) & {"embedded_media","unresolved_xml_entity","nested_table","unresolved_footnote_target","ambiguous_footnote_target"} for h in axes):
            _flag(c,"incomplete_axis_content")
        if any("suspect_source_glyph" in h["flags"] for h in axes):
            _flag(c,"suspect_axis_glyph")
        if c["role"]=="data":
            c["semantic_evidence"]=_semantic_category(c,byid)
            c.setdefault("candidate_row_header_ids",[])
        c.pop("_new_stub",None)

