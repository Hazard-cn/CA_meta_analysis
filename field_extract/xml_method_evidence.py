"""Narrow, auditable links between XML body paragraphs and measured table rows."""
from collections import Counter, defaultdict
import re

_METHODS=re.compile(r"\b(?:methods?|methodology|experimental procedures?)\b",re.I)
_LAYER=re.compile(r"(\d+(?:\.\d+)?)\s*[-−–]\s*(\d+(?:\.\d+)?)\s*(cm|mm|m)\b",re.I)
_DATED=re.compile(
    r"(?:soil )?samples for (?:the (?:determination|analysis|measurement) of )?"
    r"(?P<names>[A-Za-z ,\-]{3,150}?) were (?:taken|collected) from (?:the )?"
    r"(?P<layer>\d+(?:\.\d+)?\s*[-−–]\s*\d+(?:\.\d+)?\s*(?:cm|mm|m)) "
    r"(?:soil )?(?:layer|depth) once in (?P<year>(?:19|20)\d\d)\.?",re.I)
_YEAR=re.compile(r"\b(?:19|20)\d\d\b")
_RESTRICTION=re.compile(r"\b(?:except|only|excluding|from|in|at|of|with|by|or|field|site|plot|"
                        r"year|replicates?|treatments?|during|after|before|but|control)\b",re.I)
_ALL=re.compile(r"(?:in all tables,? (?:values|data|results)|(?:all )?(?:values|data|results) in all tables)"
                r" (?:are|were) (?:presented|expressed|reported|given|shown) as means? ?± ?"
                r"(SE|SEM|SD|standard errors?(?: of the mean)?|standard deviations?)\.?",re.I)


def _normal(text):
    return re.sub(r"^soil\s+",""," ".join(text.lower().split()))


def _names(subject):
    if _RESTRICTION.search(subject):
        return []
    result=[]
    for term in re.split(r",\s*|\s+and\s+",re.sub(r",\s+and ",", ",subject)):
        term=_normal(term)
        if term in ("c","n","p","k") and result and result[-1].startswith("total "):
            term="total "+term
        if term in ("total c","total n","total p","total k"):
            term="total "+dict(c="carbon",n="nitrogen",p="phosphorus",k="potassium")[term[-1]]
        if len(term)<3:
            return []
        result.append(term)
    return result


def index_paragraphs(paragraphs,sha):
    """Preserve literal cross-references independently of any resolved statements."""
    links=defaultdict(list)
    facts=[]
    timed=[]
    for p in paragraphs:
        if p["sha256"]!=sha:
            raise ValueError("段落来源指纹与原表不一致")
        for target in set(p["reference_ids"]):
            links[target].append(p["paragraph_id"])
        if not any(_METHODS.search(s) for s in p["section_path"]):
            continue
        for sentence in re.split(r"(?<=[.?!])\s+",p["text"]):
            sentence=sentence.strip()
            source=dict(source_id=p["paragraph_id"],section_path=p["section_path"],
                        source_xpath=p["source_xpath"],text=sentence)
            match=_DATED.fullmatch(sentence)
            if match:
                names=_names(match["names"])
                if names:
                    facts.append(dict(**source,field="period",scope="methods_sampling",kind="sampling_year",
                                      value=match["year"],layer=match["layer"],names=names))
            elif _YEAR.search(sentence) and re.search(r"\bsampl\w*|\bcollect\w*",sentence,re.I):
                timed.append(sentence)
            declaration=_ALL.fullmatch(sentence)
            if declaration:
                sd=declaration[1].casefold().startswith(("sd","standard dev"))
                facts.append(dict(**source,field="error_type",scope="methods_all_tables",value="SD" if sd else "SE"))
    for f in facts:
        if f["field"]=="period":
            f["other_years"]=[s for s in timed if any(y!=f["value"] for y in _YEAR.findall(s)) and
                              any(name in _normal(s) for name in f["names"])]
    return links,facts


def link_tables(records,paragraphs,sha):
    links,facts=index_paragraphs(paragraphs,sha)
    keys=[{r["table"].get(k) for k in ("table_id","wrapper_id")} - {"",None} for r in records]
    freq=Counter(x for ids in keys for x in ids)
    for r,ids in zip(records,keys,strict=True):
        if r["sha256"]!=sha:
            raise ValueError("论文与表格来源不一致")
        r["paragraph_ids"]=sorted({pid for x in ids if freq[x]==1 for pid in links.get(x,())})
        # Avoid repeatedly exporting unrelated methods paragraphs with every table.
        if facts:
            r["method_evidence"]=[{k:v for k,v in f.items() if k!="other_years"} |
                ({"conflicting_date":bool(f["other_years"])} if "other_years" in f else {})
                for f in facts]


def _matching_axis(v,f):
    """Require an exact named outcome or an explicitly footnoted abbreviation."""
    for h in v["axis_paths"]["section"]+v["axis_paths"]["column"]+v["axis_paths"]["row"]:
        name=re.sub(r"\s*\([^()]*\)$","",h.get("text_without_note_marks") or h["text"]).strip()
        if _normal(name) in f["names"]:
            return dict(header_id=h["id"],header_text=h["text"])
        if not re.fullmatch(r"[A-Z]{2,8}",name):
            continue
        expansions=[]
        for link in v["footnotes"]:
            if link["owner_id"]!=h["id"] or len(link["targets"])!=1:
                continue
            for m in re.finditer(r"\b"+re.escape(name)+r"\s*[:=]\s*([A-Za-z -]+)(?=[.;,]|$)",
                                 link["targets"][0]["text"]):
                expansions.append((_normal(m[1]),link["reference"]))
        if len(expansions)==1 and expansions[0][0] in f["names"]:
            return dict(header_id=h["id"],header_text=h["text"],alias_note_id=expansions[0][1])
    return None


def apply_methods(record,v,resolved):
    """Only bind an explicitly named sampling event, never an inferred harvest year."""
    if "context_not_measurement" in resolved["flags"] or not record.get("method_evidence"):
        return
    errors=[]
    dates=[]
    for f in record["method_evidence"]:
        if f["field"]=="error_type" and v["value"]["kind"]=="plus_minus":
            errors.append(dict(f,accepted=False))
        if f["field"]!="period" or not resolved["depth"]:
            continue
        match=_matching_axis(v,f)
        if not match:
            continue
        outer,inner=_LAYER.fullmatch(f["layer"]),_LAYER.fullmatch(resolved["depth"])
        if outer and inner and outer[3]==inner[3] and (
                float(outer[1])<=float(inner[1])<float(inner[2])<=float(outer[2])):
            dates.append(dict(f,**match,accepted=False))
    for field,hits in (("period",dates),("error_type",errors)):
        if not hits:
            continue
        prior=[e for e in resolved["evidence"] if e["field"]==field]
        resolved["evidence"].extend(hits)
        if prior:
            if field=="error_type" and len({e["value"] for e in prior+hits})>1:
                resolved[field]=None
                for e in prior:
                    e["accepted"]=False
                resolved["flags"].append("context_error_type_conflict")
            # Do not erase a more specific table date.
            continue
        if (len(hits)==1 and not hits[0].get("conflicting_date") and
                "context_unresolved_note_reference" not in resolved["flags"] and
                "unspanned_section_candidate" not in v["flags"]):
            hits[0]["accepted"]=True
            resolved[field]=hits[0]["value"]
        else:
            resolved["flags"].append(f"context_{field}_scope_unresolved")
