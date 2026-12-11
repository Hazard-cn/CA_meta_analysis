"""Resolve literal table context for a single value. Never infer missing methods or n."""
import re
import unicodedata


_DASH = r"[-‐‑‒–−]"
_NUMBER = r"\d+(?:\.\d+)?"
_RANGE = rf"{_NUMBER}\s*{_DASH}\s*{_NUMBER}"
_YEAR = rf"(?:19|20)\d\d(?:\s*(?:{_DASH}|/)\s*(?:\d\d){{1,2}})?"
_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
_DATE = re.compile(rf"(?:(?:\d{{1,2}}\s+)?{_MONTH}(?:/{_MONTH})?\s+)?{_YEAR}|(?:Year|Season|Day|Week|Month)\s+\d+", re.I)
_PERIOD = re.compile(rf"\b(?:reference period|in|during|season of|measured in|sampled in)\s+({_YEAR})(?![\d/])", re.I)
_DEPTH = re.compile(rf"(?<![\d.<>≥≤])({_RANGE}|{_NUMBER})\s*(cm|mm|m)\b(?![−⁻^-]\d)", re.I)
_DEPTH_WORD = re.compile(r"\b(?:depths?|layers?)\b", re.I)
_SIZE_CLASS = re.compile(r"\b(?:diameter|particle size|aggregate size|size class|pore size|sieve|aperture)\b", re.I)
_ERROR = re.compile(r"\b(?:[Ss]\.?\s*[Ee]\.?(?:[Mm]\.?)?|[Ss]\.?\s*[Dd]\.?|(?i:standard (?:errors?(?: of (?:the )?mean)?|deviations?)))\b")
_PM = re.compile(r"(?:±|\+/?-)\s*(?:the\s+)?(?:\d+\s*)?$", re.I)
_BRACKETS = re.compile(r"\b(?:parenthes[ie]s|brackets?)\b", re.I)
# Restrict recognition to whole printed unit expressions. Never expand a chemical
# element in a header into a qualifier on the unit, and preserve original spelling.
_BASE = r"(?:[kcmμµnuM]?g|[kcmμµn]?m|[kcmμµn]?mol|[mμµ]?L|t|ha|[kM]?Pa|dS|[kM]?J|[kM]?W|°C|%|‰|ppm|ppb|s|h|d|yr|years?|days?)"
_UNIT = re.compile(rf"(?:per\s+)?{_BASE}(?:[⁻−-]?[123¹²³])?(?:(?:\s+|[/·])(?:{_BASE}(?:[⁻−-]?\d+|[⁻−-]?[¹²³])?|C|N|P|K|CO2-C|N2O-N|dry|soil(?:[−-]1)?|mass|water|\d+))*")
_PAREN = re.compile(r"[(\[]([^()[\]]+)[)\]]")
_NON_MEASURE = re.compile(
    r"^(?:CV|LSD|HSD|p[ -]?values?|probabilit(?:y|ies)(?: values?)?|significance|ANOVA|"
    r"F[ -]?(?:test|values?)|degrees of freedom|df|(?-i:n)|R²|R2|RMSE|P\s*[<=>])(?=[^a-z]|$)", re.I)
_NON_MEASURE_TABLE = re.compile(r"\b(?:correlation (?:matrix|coefficients?)|analysis of variance|statistical analysis of|ANOVA (?:table|results))\b", re.I)


def _key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).replace("−", "-").replace("–", "-"))


def _clean(cell):
    return cell.get("text_without_note_marks") or cell["text"]


def _tokens(text):
    # Keep elemental labels distinct. These aliases are used only for explicit
    # named groups in captions, never added to a numeric unit.
    synonyms = {"C": "carbon", "N": "nitrogen", "P": "phosphorus", "K": "potassium"}
    return {synonyms.get(word, word.lower().rstrip("s")) for word in re.findall("[A-Za-z]+", text)
            if len(word) > 1 or word in synonyms}


def _topic(prefix, headings):
    """A caption segment must identify at least one substantive axis term."""
    words = _tokens(prefix) - {"total", "soil", "and", "or", "the", "mean", "average", "of",
                                 "value", "in", "at", "layer", "depth", "to", "for", "with", "by"}
    return any((words & h) and (h <= words or words <= h) for h in headings)


def _units(text):
    """Find parenthesized units, excluding particle/depth ranges and ± labels."""
    for hit in _PAREN.finditer(text):
        token = re.split(r"±|\+/-", hit[1])[0].strip()
        if re.fullmatch(r"[A-Z][A-Z0-9-]*,\s*[%‰]", token):
            token = token[-1]
        if _UNIT.fullmatch(token):
            yield hit.start(), hit.end(), token


def _error_mentions(text, kind, local):
    for hit in _ERROR.finditer(text):
        before = text[:hit.start()]
        name = "SD" if re.search(r"(?i)deviation|^s\.?\s*d", hit[0]) else "SE"
        pm = bool(_PM.search(before))
        bracket = bool(_BRACKETS.search(text))
        explicit = pm and kind in ("plus_minus", "standalone_uncertainty")
        if not pm and bracket and re.search(
                r"(?i)\b(?:in (?:the )?(?:parenthes[ie]s|brackets?)|(?:parentheses|brackets) "
                r"(?:show|indicate|represent))\b", text):
            explicit = kind in ("parenthesized", "bracketed")
        if local and _key(hit[0]) == _key(text) and hit[0]!="Se" and kind in ("scalar", "standalone_uncertainty"):
            explicit = True
        if re.search(r"(?i)\b(?:not|except|excluding|without)\b", text):
            explicit = False
        yield name, explicit


def _sources(table, value):
    """Only directly referenced notes can supply a local fact."""
    seen = set()
    headings = list(h for path in value.get("axis_paths", {}).values() for h in path)
    rows = value.get("row_contexts", [])
    for row in rows:
        headings.extend(row.get("row_headers", []))
        headings.extend(d["cell"] for d in row.get("named_descriptors", []))
    for h in headings:
        if h["id"] not in seen:
            seen.add(h["id"])
            yield "cell_context", h["id"], _clean(h), h["text"]
    for link in value.get("footnotes", []):
        if len(link.get("targets", [])) != 1:
            continue
        note = link["targets"][0]
        sid = link["reference"]
        if sid and sid not in seen:
            seen.add(sid)
            yield "linked_note", sid, note["text"], note["text"]
    if table.get("caption"):
        yield "caption", table.get("table_id") or str(table.get("ordinal", "")), table["caption"], table["caption"]
    for index, note in enumerate(table.get("notes", []), 1):
        # A JATS wrapper's text includes its nested, locally referenced
        # footnotes. Never broadcast the concatenated text across columns.
        if re.search(r"<(?:[\w.-]+:)?(?:fn|footnote|table-footnote)\b",note.get("xml","")):
            continue
        if not note.get("id") and note.get("kind") in ("legend","table-wrap-foot"):
            yield "table_note", f"note:{index}", note["text"], note["text"]


def caption_context(record, value):
    """Return literal unit, depth, period and error_type with their sources.

    A missing fact stays None. Flags report ambiguous scope or conflicting
    evidence. A printed SE/SD is not evidence of the number of field replicates.
    """
    table = record["table"]
    for source, key in (("source_sha256", "sha256"), ("ordinal", "ordinal"), ("table_id", "table_id")):
        if source in table and key in value and table[source] != value[key]:
            raise ValueError("表格证据与来源不一致")
    result = dict(unit=None, depth=None, period=None, error_type=None, evidence=[], flags=[])
    kind = value.get("value", {}).get("kind", "")
    sources = list(_sources(table, value))
    local = [s[2] for s in sources if s[0] == "cell_context"]
    if (value.get("role", "data") != "data" or
            value.get("field_purpose", "unclassified_data") not in ("unclassified_data", "uncertainty_candidate") or
            kind in {"code", "compound_unresolved"} or _NON_MEASURE_TABLE.search(table.get("caption", "")) or
            any(_NON_MEASURE.match(h.strip()) for h in local)):
        result["flags"].append("context_not_measurement")
        return result
    if any(len(f.get("targets", [])) != 1 for f in value.get("footnotes", [])):
        result["flags"].append("context_unresolved_note_reference")
    heads = [_tokens(_PAREN.sub("", h)) - {"total", "soil", "mean", "average"} for h in local]
    possible = {key: [] for key in ("unit", "depth", "period", "error_type")}

    def add(field, literal, eligible=True, **binding):
        e = dict(field=field, value=literal, scope=scope, source_id=sid, text=raw, accepted=False)
        e.update(binding)
        if e not in result["evidence"]:
            result["evidence"].append(e)
            if eligible:
                possible[field].append(e)

    # Repeated side-by-side labels (e.g. Treatment | Yield, repeated) must
    # never make the first crop's row year describe the other crop.
    repeated_dates = set()
    for row in value.get("row_contexts", []):
        with_date = [c for c in row.get("cells", []) if c.get("column_headers") and _DATE.fullmatch(_clean(c))]
        for c in with_date:
            path = [_clean(h) for h in c["column_headers"]]
            linked = row.get("row_headers", [])
            adjacent = (len(linked) == 1 and linked[0]["id"] == c["id"] and
                        c.get("col_end") is not None and c["col_end"] + 1 == value.get("col_start"))
            if not adjacent and any(c["id"] != b["id"] and path == [_clean(h) for h in b["column_headers"]]
                                    for b in with_date):
                repeated_dates.add(c["id"])
    for scope, sid, text, raw in sources:
        direct = scope == "cell_context"
        if direct and _DATE.fullmatch(text):
            add("period", text, sid not in repeated_dates)
        elif not direct:
            periods = list(_PERIOD.finditer(text))
            for m in periods:
                distinct = len(re.findall(_YEAR, text)) == 1 or m[0].lower().startswith("reference period")
                applicable = scope != "table_note" and distinct and not re.search(r"(?i)\bet al\.", text[:m.start()])
                add("period", m[1], applicable)
        for error, eligible in _error_mentions(text, kind, direct):
            if kind in ("plus_minus", "standalone_uncertainty", "parenthesized", "bracketed") or direct:
                add("error_type", error, eligible)
        depths = [m for m in _DEPTH.finditer(text) if _DEPTH_WORD.search(
            re.split("[;,]", text[:m.start()])[-1] + " " + re.split("[;,]", text[m.end():])[0])
            or direct and _DEPTH.fullmatch(text) and not any(_SIZE_CLASS.search(x) for x in local)]
        for m in depths:
            before = text[:m.start()]
            left = re.split("[;,]", before)[-1]
            if direct or len(depths) == 1:
                eligible = True
            elif scope == "linked_note" and not before.count(";") and re.fullmatch(r"(?i)(?:\S+\s+)?at\s*", left.strip()):
                # A note can state a general layer first, then list exceptions.
                exceptions = [s for s in text.split(";")[1:] if _DEPTH.search(s) and _DEPTH_WORD.search(s)]
                eligible = not any(_topic(s.split(" at ")[0], heads) for s in exceptions)
            else:
                eligible = _topic(left, heads)
            add("depth", m[0], eligible)
        units = list(_units(text))
        if direct and _UNIT.fullmatch(text) and text not in ("t", "m", "d", "h", "s"):
            units.append((0, len(text), text))
        if direct and not units:
            tail = re.search(r"(?<!\w)((?:[μµumkM]?g|t|[μµ]?mol) (?:[NCPK] )?(?:ha|kg|g|m|L)[−-]\d(?: yr[−-]1)?)$", text)
            if tail:
                units.append((tail.start(), tail.end(), tail[1]))
        last = 0
        for start, stop, unit in units:
            topic = text[last:start]
            last = stop
            if _DEPTH_WORD.search(topic) or (_SIZE_CLASS.search(topic) and len(units) == 1
                                             and re.fullmatch(r"(?:mm|cm|μm|µm|m)", unit)
                                             and re.search(r"(?i)\b(?:size|class|sieve|aperture)\b", topic)):
                continue
            mixed = (len(units)>1 or re.search(r"(?i)^\s*[,;]?\s*(?:and|or)\b", text[stop:]) or
                     re.search(r"(?i)\b(?:and|or)\b",topic) and
                     not re.search(r"(?i)\b(?:contents?|concentrations?|fluxes|yields?|rates?)\s*$",topic))
            eligible = direct or (not mixed and scope == "caption") or _topic(topic, heads)
            if scope == "table_note" and not re.search(r"(?i)\b(?:all (?:values|data)|units?)\b", text):
                eligible = False
            add("unit", unit, eligible)
        if scope in ("linked_note", "table_note"):
            for m in re.finditer(r"(?i)\b(?:reported|expressed|given|shown|presented)\s+(?:in|as)\s+([^;.,]+)", text):
                subject = re.split("[;,.]", text[:m.start()])[-1].strip()
                unit = m[1].strip()
                if unit.lower() in ("percent", "percentage", "percentages"):
                    unit = "%"
                if _UNIT.fullmatch(unit):
                    add("unit", unit, _topic(subject, heads) or bool(re.fullmatch(
                        r"(?i)(?:all )?(?:values|data|results|measurements)(?: are| were)?", subject)))

    # Link bare ranges to the explicitly named depth column, never to a value unit.
    for row in value.get("row_contexts", []):
        for d in row.get("named_descriptors", []):
            c = d["cell"]
            if not _DEPTH_WORD.search(d["name"]) or not re.fullmatch(rf"{_RANGE}|{_NUMBER}", c["text"]):
                continue
            for h in c.get("column_headers", []):
                m = re.search(r"(?i)\((cm|mm|m)\)", h["text"])
                if m:
                    scope, sid, raw = "cell_context", c["id"], c["text"]
                    add("depth", f"{raw} {m[1]}", header_id=h["id"], header_text=h["text"])
    # A broad note applying to several variables may describe the full soil
    # layer, while the actual row gives a narrower sublayer. Keep the row
    # only when containment is explicit in the same length unit.
    bounds = re.compile(rf"({_NUMBER})\s*{_DASH}\s*({_NUMBER})\s*(cm|mm|m)", re.I)
    local_depths = [e for e in possible["depth"] if e["scope"] == "cell_context"]
    if len(local_depths) == 1:
        inner = bounds.fullmatch(local_depths[0]["value"])
        for entry in possible["depth"][:]:
            if entry["scope"] != "linked_note" or ";" not in entry["text"]:
                continue
            outer = bounds.fullmatch(entry["value"])
            if (outer and inner and inner[3] == outer[3] and
                    float(outer[1]) <= float(inner[1]) < float(inner[2]) <= float(outer[2]) and
                    _key(outer[0]) != _key(inner[0])):
                possible["depth"].remove(entry)
    for field, candidates in possible.items():
        all_hits = [e for e in result["evidence"] if e["field"] == field]
        choices = {_key(e["value"]) for e in candidates}
        if field == "error_type" and len({e["value"] for e in all_hits}) > 1:
            result["flags"].append("context_error_type_conflict")
        elif len(choices) > 1:
            result["flags"].append(f"context_{field}_conflict")
        elif len(choices) == 1:
            result[field] = candidates[0]["value"]
            for e in candidates:
                e["accepted"] = True
        elif all_hits:
            result["flags"].append(f"context_{field}_scope_unresolved")
    return result
