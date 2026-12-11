"""Deterministic parsing of a cell's text into value components.

One physical cell can yield several value records (stacked lines, slash pairs, two
numbers that look like merged columns). The parser reports what the text says; it
does not decide whether parentheses hold an SE, SD, CV or n.
"""
import math
import re

from . import text as tx

DECIMAL = r"(?:\d+(?:[.,·]\d+)*|[.,·]\d+)"
POWER = r"10\s*\^\s*[+-]?\d+"
NUM = rf"[-+]?(?:{POWER}|{DECIMAL}(?:[eE][+-]?\d+|\s*[×xX*]\s*{POWER})?)"
LETTERS_OK = re.compile(r"^(?:[a-hA-H]{1,4}|[a-h]{1,3}[A-H]{1,3}|[A-H]{1,3}[a-h]{1,3})$")
VALUE_RE = re.compile(
    r"^(?P<cmp>[<>≤≥~≈]\s*)?(?P<mean>" + NUM + r")\s*(?P<pct>%)?"
    r"(?:\s*(?:±|\+/-|\+-|\+\s*/\s*-|∓)\s*(?P<pm>" + NUM + r")\s*%?"
    r"|(?:\s*(?P<first_letters>[a-hA-H]{1,4}))?\s*\(\s*(?P<paren_pm>±)?\s*(?P<paren>" + NUM + r")"
    r"\s*(?P<paren_pct>%)?\s*(?P<second_letters>[a-hA-H]{1,4})?\s*\)"
    r"|\s*\[\s*(?P<brack_pm>±)?\s*(?P<brack>" + NUM + r")\s*(?P<brack_pct>%)?\s*\])?"
    r"\s*(?:[(\[]\s*(?P<pletters>[A-Za-z]{1,4}(?:[\s,]+[A-Za-z]{1,4})?)\s*[)\]])?"
    r"\s*(?P<letters>[A-Za-z]{1,4}(?:[\s,]+[A-Za-z]{1,4})?)?"
    r"\s*(?P<marks>[*†‡§¶#]+)?\s*(?P<letters2>[A-Za-z]{1,4})?\s*$")
RANGE_RE = re.compile(r"^(?P<lo>" + NUM + r")\s*(?:-|to|~)\s*(?P<hi>" + NUM + r")\s*(?P<pct>%)?$")
CODES = [
    ("dash", re.compile(r"^-{1,3}$")),
    ("undefined_code", re.compile(r"^(?:n\.?\s?[da]\.?|nm|×|x|/|\?)$", re.I)),
    ("missing", re.compile(r"^(?:_+|\.{2,}|…|not\s+determined|not\s+measured|null)$", re.I)),
    ("significance", re.compile(r"^(?:ns|NS|n\.\s?s\.?|N\.\s?S\.?|\*{1,4}|†|‡)$")),
    ("trace", re.compile(r"^(?:tr\.?|trace|Tr\.?)$")),
    ("below_detection", re.compile(r"^(?:<\s*(?:LOD|LOQ|DL|MDL|d\.l\.)|bdl|BDL|b\.d\.l\.|ND\*|<\s*dl)$", re.I)),
]
YEAR_RE = re.compile(r"^(?:19|20)\d{2}(?:\s*[-/]\s*(?:(?:19|20)?\d{2}))?(?:\s*[a-z*]{0,2})?$")
DEPTH_RE = re.compile(r"^[<>≤≥]?\s*\d+(?:\.\d+)?\s*(?:-|to)?\s*(?:\d+(?:\.\d+)?)?\s*(?:cm|mm|m)\b.*$|"
                      r"^\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?$")
# Dates need '/' or a full day-month-year form: "13.7" or "1.46" are numbers, not dates.
DATE_RE = re.compile(r"^\d{1,2}/\d{1,2}(?:/\d{2,4})?$|^\d{1,2}[.-]\d{1,2}[.-](?:19|20)?\d{2}$|"
                     r"^(?:\d{1,2}\s*[-.]?\s*)?(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
                     r"(?:\s*[-.]?\s*\d{1,4})?$", re.I)


def _num(token):
    """Float for a numeric token plus parse notes; None when the separators are ambiguous."""
    notes = []
    t = re.sub(r"\s+", "", token.replace("·", "."))
    exponent = ""
    power = re.fullmatch(r"([+-]?)(?:(.+?)[×xX*])?10\^([+-]?\d+)", t)
    if power:
        t = power[1] + (power[2] or "1")
        exponent = "e" + power[3]
    elif re.search(r"[eE]", t):
        t, exp = re.split("[eE]", t)
        exponent = "e" + exp
    if exponent:
        notes.append("scientific_notation")
    if re.fullmatch(r"[+-]?[1-9]\d{0,2},\d{3}", t):
        # '1,242' can be 1242 or 1.242. The other reading remains in raw_native.
        return None, notes + ["ambiguous_separators"]
    if re.fullmatch(r"[+-]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?", t):
        notes.append("thousands_separator_removed")
        t = t.replace(",", "")
    elif "," in t:
        if re.fullmatch(r"[+-]?\d*,\d+", t):
            notes.append("decimal_comma_assumed")
            t = t.replace(",", ".")
        else:
            return None, notes + ["ambiguous_separators"]
    try:
        value = float(t + exponent)
        if not math.isfinite(value) or (value == 0 and re.search(r"[1-9]", t)):
            return None, notes + ["number_out_of_range"]
        return value, notes
    except ValueError:
        return None, notes + ["not_a_number"]


def classify_label(plain):
    t = tx.DASH_RE.sub("-", plain).strip()
    if YEAR_RE.match(t):
        return "year"
    if DATE_RE.match(t):
        return "date"
    if DEPTH_RE.match(t):
        return "depth_or_range_label"
    return None


def parse_line(line):
    t = tx.DASH_RE.sub("-", tx.fold(line)).strip()
    t = re.sub(r"(?<=\d)\s*[·•]\s*(?=\d)", ".", t)
    if not t:
        return None
    for code, regex in CODES:
        if regex.match(t):
            rec = dict(kind="code", code=code, raw=line)
            if code in ("dash", "undefined_code"):
                rec["notes"] = ["printed_code_meaning_unresolved"]
            return rec
    m = VALUE_RE.match(t)
    if m:
        mean, notes = _num(m.group("mean"))
        err_tok = m.group("pm") or m.group("paren") or m.group("brack")
        syntax = "plus_minus" if m.group("pm") else "parentheses" if m.group("paren") else "brackets" if m.group("brack") else None
        err = None
        if err_tok:
            err, n2 = _num(err_tok)
            notes += n2
        letters = " ".join(x for x in (m.group("first_letters"), m.group("pletters"),
                                       m.group("letters"), m.group("letters2")) if x) or None
        rec = dict(kind="value", raw=line, mean=mean, mean_text=m.group("mean"), error=err,
                   error_text=err_tok, error_syntax=syntax, comparator=(m.group("cmp") or "").strip() or None,
                   percent=bool(m.group("pct")), letters=None, suffix=None,
                   marks=m.group("marks") or None, notes=notes)
        if syntax in ("parentheses", "brackets") and not (m.group("paren_pm") or m.group("brack_pm")):
            # A second printed number may be another metric, treatment, n or error.
            rec.update(secondary_value=err, secondary_text=err_tok, secondary_syntax=syntax,
                       secondary_letters=m.group("second_letters"),
                       secondary_percent=bool(m.group("paren_pct") or m.group("brack_pct")),
                       error=None, error_text=None, error_syntax=None)
            notes.append("secondary_meaning_unresolved")
        if letters:
            compact = re.sub(r"[\s,]+", "", letters)
            if LETTERS_OK.match(compact) or compact in ("ns", "NS"):
                rec["letters"] = letters
            else:
                rec["suffix"] = letters
                rec["notes"].append("unrecognised_suffix_text")
        if rec["comparator"]:
            rec["kind"] = "censored" if rec["comparator"] in ("<", ">", "≤", "≥") else "value"
        return rec
    m = RANGE_RE.match(t)
    if m:
        lo, n1 = _num(m.group("lo"))
        hi, n2 = _num(m.group("hi"))
        return dict(kind="range", raw=line, low=lo, high=hi, percent=bool(m.group("pct")), notes=n1 + n2)
    return None


FRACTION_GROUP = re.compile(r"(?<=\.\d{3})[ \t]+(?=\d{1,3}\b(?![.,·]\d))")


def parse_cell(plain, counterpart=None):
    """List of value records for a cell's plain text; empty list for a blank cell."""
    text = (plain or "").strip()
    if not text:
        return []
    joined = FRACTION_GROUP.sub("", text)
    corroborated = (joined != text and counterpart and not FRACTION_GROUP.search(counterpart)
                    and tx.key(joined) == tx.key(counterpart))
    lines = [x.strip() for x in (joined if corroborated else text).split("\n") if x.strip()]
    records = []
    for line in lines:
        rec = parse_line(line)
        if rec is None:
            if FRACTION_GROUP.search(line):
                candidate = parse_line(FRACTION_GROUP.sub("", line))
                if candidate and candidate["kind"] in ("value", "censored"):
                    candidate.update(raw=line, mean=None, mean_text=line, error=None, secondary_value=None,
                                     notes=["ambiguous_fractional_spacing"])
                    records.append(candidate)
                else:
                    records.append(dict(kind="text", raw=line, notes=["ambiguous_fractional_spacing"]))
                continue
            # A trailing letter-only line belongs to the value above it (stacked significance letters).
            if records and records[-1]["kind"] == "value" and re.fullmatch(r"[A-Za-z]{1,4}[*†‡]*", line):
                records[-1]["letters"] = ((records[-1]["letters"] or "") + " " + line).strip()
                continue
            split = _split_multi(line)
            if split:
                records.extend(split)
                continue
            notes = ["unresolved_numeric_superscript"] if re.search(r"\d\s*\^\s*[+−-]?\d", tx.fold(line)) else []
            records.append(dict(kind="text", raw=line, notes=notes))
        else:
            records.append(rec)
    if corroborated:
        for rec in records:
            rec.setdefault("notes", []).append("fractional_spacing_joined_with_counterpart")
    if len([r for r in records if r["kind"] in ("value", "censored", "range", "code")]) > 1:
        for r in records:
            r.setdefault("notes", []).append("multiple_values_in_cell")
    return records


def _split_multi(line):
    t = tx.DASH_RE.sub("-", line).strip()
    if re.fullmatch(r"-?\d+\.\d+\s*/\s*-?\d+\.\d+", t):
        parts = [x.strip() for x in t.split("/")]
        note = "slash_separated_values"
    elif re.fullmatch(r"(?:-?\d+(?:\.\d+)?[a-hA-H*]{0,3}\s+){1,5}-?\d+(?:\.\d+)?[a-hA-H*]{0,3}", t) and not YEAR_RE.match(t):
        parts = t.split()
        note = "space_separated_numbers_possible_merged_columns"
    else:
        return None
    out = []
    for p in parts:
        rec = parse_line(p)
        if rec is None:
            return None
        rec.setdefault("notes", []).append(note)
        out.append(rec)
    return out


def value_like(plain):
    """True when every part of the text parses as a value, range or value code.

    Years, dates and depth ranges also parse as values here; structure.py decides from
    context (position, header text, repetition) whether such a column is a label column.
    """
    t = (plain or "").strip()
    if not t:
        return False
    recs = parse_cell(t)
    return bool(recs) and all(r["kind"] in ("value", "censored", "range", "code") for r in recs)
