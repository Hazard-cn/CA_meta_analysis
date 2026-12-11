"""Conservative source-page attribution for one XML article and one local PDF.

A page number is issued only for a complete ruled grid together with its full
caption.  PDF coordinates are unrotated points, measured from the upper left.
Unconfirmed caption evidence never becomes a page attribution.
"""
from collections import Counter, defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import unicodedata

_DOI = r"10\.\d{4,9}/[^\s\"<>]+"
_DOI_PREFIX = r"(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)"
_NUMBER = r"(?:[a-z]*\d+[a-z]?|[ivxlcdm]+)"
_LABEL = re.compile(rf"(?:table\s*)?({_NUMBER})\.?", re.I)
_HEADING = re.compile(rf"^\s*table\s*({_NUMBER})(?=\s|[.:\-–(]|$)[.:]?\s*", re.I)
_CONTINUED = re.compile(
    rf"\btable\s*({_NUMBER})\b[\s.:(,\-–]*(?:continued|cont(?:inued)?[.'’]?d?\b|suite\b)",re.I)
_MARKER = re.compile(r"\b(?:continued\s+(?:on|from|over)|cont['’]?d\s+on)\b", re.I)


def _number(label):
    m = _LABEL.fullmatch(label.strip())
    return m.group(1).casefold() if m else ""


def _unknown(c):
    return (ord(c)<32 and c not in "\t\n\r") or c=="\ufffd"


def _compact(text):
    # Keep signs in place. Degree/ring is a typographic equivalence only;
    # a digit 8 never enters that equivalence class.
    folded=unicodedata.normalize("NFKC",text).replace("−","-").replace("◦","°")
    return "".join(c for c in folded if _unknown(c) or not c.isspace())


def _caption(text):
    return _compact(text).rstrip(".")


def _body(text):
    # Independent token boundaries: "1 23" and "12 3" are different.
    return _compact(text), re.findall(r"\d+(?:[.,]\d+)?",unicodedata.normalize("NFKC",text))


def _font_evidence(page,font,gid,cache):
    """Use only the embedded glyph at the observed index, never a font-name guess."""
    key=("font",page.number,font,gid)
    if key in cache:
        return cache[key]
    cache[key]=None
    try:
        from io import BytesIO
        from fontTools import agl
        from fontTools.cffLib import CFFFontSet
        from fontTools.pens.boundsPen import BoundsPen
        from fontTools.pens.pointInsidePen import PointInsidePen
        candidates={f[0] for f in page.get_fonts() if f[3].split("+")[-1]==font}
        if len(candidates)!=1 or gid<=0:
            return None
        xref=next(iter(candidates))
        _,ext,_,raw=page.parent.extract_font(xref)
        if ext!="cff" or not raw:
            return None
        fonts=CFFFontSet()
        fonts.decompile(BytesIO(raw),None)
        top=fonts[fonts.fontNames[0]]
        name=top.charset[gid]
        glyph=top.CharStrings[name]
        mapped=agl.toUnicode(name)
        info=dict(font_xref=xref,glyph_name=name,mapped=mapped,shape="")
        bounds=BoundsPen(None)
        glyph.draw(bounds)
        if not bounds.bounds:
            return None
        x0,y0,x1,y1=bounds.bounds
        width,height=x1-x0,y1-y0
        if min(width,height)<=0:
            return None
        def ink(x,y):
            pen=PointInsidePen(None,(x0+x*width,y0+y*height))
            glyph.draw(pen)
            return bool(pen.getResult())
        # Horizontal stroke and diagonal cross are separately verified marks.
        # Neither is admitted through the unknown-letter exception.
        if not mapped and width>7*height and all(ink(t/10,.5) for t in range(1,10)):
            info["shape"]="horizontal_stroke"
        elif not mapped and .85<width/height<1.15 and all(
              ink(x/10,y/10)==(x==y or x+y==10)
              for x in (2,5,8) for y in (2,5,8)) and all(
              ink(t/10,t/10) and ink(t/10,1-t/10) for t in (1,3,4,6,7,9)):
            info["shape"]="diagonal_cross"
        elif not mapped and width>2*height:
            return None
        cache[key]=info
        return info
    except (ImportError,ValueError,IndexError,KeyError,TypeError,AttributeError,RuntimeError):
        return None


def _unknown_positions(page,clip,fitz,cache):
    key=("trace",page.number)
    if key not in cache:
        by_origin=defaultdict(list)
        for span in page.get_texttrace():
            if span["type"] not in (0,1):
                continue
            for unicode_value,gid,origin,_ in span["chars"]:
                if unicode_value==0xfffd:
                    by_origin[(span["font"],*map(lambda x:round(x,2),origin))].append(gid)
        cache[key]=by_origin
    raw=page.get_text("rawdict",clip=clip,flags=fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES)
    out=[]
    for b in raw["blocks"]:
        for line in b.get("lines",[]):
            for span in line["spans"]:
                for ch in span["chars"]:
                    if not _unknown(ch["c"]):
                        continue
                    font=span["font"]
                    ids=cache[key].get((font,*[round(x,2) for x in ch["origin"]]),[])
                    if len(ids)!=1:
                        return []
                    data=_font_evidence(page,font,ids[0],cache)
                    if data is None:
                        return []
                    out.append(dict(data, font=font,glyph_index=ids[0],pdf_char=ch["c"],
                                    pdf_code=f"U+{ord(ch['c']):04X}",page=page.number+1,
                                    bbox=_rect(ch["bbox"])))
    return out


def _align(expected,observed,positions,area):
    # No insertions or deletions. A trace-confirmed undecodable letter has
    # to occupy one exact, internally anchored position in the whole stream.
    if len(expected)!=len(observed):
        return None
    matches=[]
    unknown_letters=0
    for i,(wanted,found) in enumerate(zip(expected,observed)):
        if not _unknown(found):
            if wanted!=found:
                return None
            continue
        if len(matches)>=len(positions):
            return None
        data=positions[len(matches)]
        if data["pdf_char"]!=found:
            return None
        if data["mapped"]:
            if _compact(data["mapped"])!=wanted:
                return None
            reason="embedded_glyph_name"
        elif data["shape"]:
            if {"horizontal_stroke":"-","diagonal_cross":"×"}.get(data["shape"])!=wanted:
                return None
            reason="embedded_glyph_outline"
        else:
            if (wanted.isascii() or not wanted.isalpha() or wanted.isnumeric()
                or i<6 or i+6>=len(expected)
                or expected[i-6:i]!=observed[i-6:i] or expected[i+1:i+7]!=observed[i+1:i+7]
                or expected.find(expected[i-6:i+7])!=expected.rfind(expected[i-6:i+7])):
                return None
            reason="unresolved_non_ascii_letter"
            unknown_letters+=1
        matches.append(dict(data,area=area,compact_index=i,xml_context=expected[max(0,i-6):i+7],
                            xml_char=wanted,method=reason,value_verified=False,
                            glyph_unverified=reason=="unresolved_non_ascii_letter"))
    if len(matches)!=len(positions) or unknown_letters>min(4,max(1,len(expected)//100)):
        return None
    return matches


def _location_match(xml,pdf,page,clip,fitz,cache,area):
    # Another source of false matches is an unsupported sign dropping out of
    # the text stream. Require agreement at every position, including signs.
    if _body(xml)[1]!=_body(pdf)[1]:
        return None
    normalized=_caption if area=="caption" else _compact
    want,seen=normalized(xml),normalized(pdf)
    if not any(_unknown(c) for c in seen):
        return [] if want==seen else None
    if len(want)!=len(seen):
        return None
    return _align(want,seen,_unknown_positions(page,clip,fitz,cache),area)


def _records(source):
    if isinstance(source,(str,os.PathLike)):
        with Path(source).open(encoding="utf-8-sig") as f:
            return [json.loads(line) for line in f if line.strip()]
    return list(source)


def _identity(doc, records):
    xml_dois = {str(r.get("doi") or "").strip().casefold() for r in records}
    xml_sha = {r["table"].get("source_sha256","") for r in records}
    xml_doi = next(iter(xml_dois)) if len(xml_dois)==1 else ""
    report = dict(status="unverified", xml_doi=xml_doi, metadata_dois=[], first_page_dois=[])
    if (len(xml_sha)!=1 or not next(iter(xml_sha)) or not re.fullmatch(_DOI,xml_doi)
        or any(r.get("doi_status")!="explicit" or
               r.get("sha256")!=r["table"]["source_sha256"] for r in records)):
        return dict(report,reason="xml_identity_missing_or_conflicting")
    if doc.needs_pass or not doc.page_count:
        return dict(report,reason="pdf_unreadable")
    metadata=doc.metadata or {}
    meta = {m.rstrip(".,;").casefold() for k in ("subject","title","doi")
            for m in re.findall(_DOI,metadata.get(k) or "",re.I)}
    # Check isolated DOI lines only; never search a reference list for a target.
    printed=set()
    for line in doc[0].get_text("text").splitlines():
        if re.fullmatch(r"\s*(?:references|bibliography)\s*",line,re.I):
            break
        m=re.fullmatch(rf"\s*{_DOI_PREFIX}({_DOI})\s*",line,re.I)
        if m:
            printed.add(m.group(1).rstrip(".,;").casefold())
    report.update(metadata_dois=sorted(meta),first_page_dois=sorted(printed))
    if (meta and meta!={xml_doi}) or (printed and printed!={xml_doi}):
        return dict(report,reason="doi_conflict")
    if not meta and not printed:
        return dict(report,reason="no_article_doi_in_pdf")
    return dict(report,status="verified",reason="article_doi_match")


def _rect(box):
    return [round(float(x),3) for x in box]


def _rules(page,fitz,matrix):
    """Collect complete horizontal lines, including thin filled rectangles."""
    found=set()
    for path in page.get_drawings():
        boxes=[path["rect"]]
        for item in path["items"]:
            if item[0]=="l":
                boxes.append(fitz.Rect(item[1],item[2]).normalize())
            elif item[0]=="re":
                boxes.append(item[1])
        for original in boxes:
            box=original*matrix
            if box.width>=65 and box.height<=2:
                found.add((round(box.x0,2),round((box.y0+box.y1)/2,2),round(box.x1,2)))
    return sorted(found,key=lambda b:b[1])


def _scan(doc,fitz):
    anchors=defaultdict(list)
    continued=defaultdict(set)
    for page in doc:
        page_no=page.number+1
        blocks=page.get_text("dict",flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]
        for b in blocks:
            if not b.get("lines"):
                continue
            s="\n".join("".join(span["text"] for span in line["spans"]) for line in b["lines"])
            for m in _CONTINUED.finditer(s):
                continued[m.group(1).casefold()].add(page_no)
            match=_HEADING.match(s)
            if match:
                direction=tuple(b["lines"][0]["dir"])
                if direction in ((1,0),(0,1),(0,-1),(-1,0)):
                    anchors[match.group(1).casefold()].append((page_no,fitz.Rect(b["bbox"]),direction))
    return anchors,continued


def _locate(doc,fitz,table,anchor,cache):
    page_no,box,(dx,dy)=anchor
    page=doc[page_no-1]
    # A landscape grid can be printed sideways on an unrotated journal page.
    # Search in reading coordinates, then map every clip back to PDF points.
    matrix=fitz.Matrix(dx,-dy,dy,dx,0,0)
    inverse=~matrix
    box=box*matrix
    cache_key=(page_no,dx,dy)
    if cache_key not in cache:
        cache[cache_key]=(_rules(page,fitz,matrix),[fitz.Rect(b) for op,b in page.get_bboxlog()
                                           if op=="ignore-text"])
    rules,hidden=cache[cache_key]
    # The heading must start at the left edge of a real horizontal grid border.
    tops=[r for r in rules if abs(r[0]-box.x0)<=9 and
          box.y0+3<r[1]<=box.y0+200 and r[2]>=box.x1-8]
    if not tops:
        return None
    x0,top,x1=tops[0]
    capbox=fitz.Rect(x0-3,box.y0-1,x1+3,top)*inverse
    printed=page.get_text("text",clip=capbox)
    m=_HEADING.match(printed)
    if not m or m.group(1).casefold()!=_number(table["label"]):
        return None
    title=_caption(table["caption"])
    if len(title)<12:
        return None
    caption_text=printed[m.end():]
    title_matches=_location_match(table["caption"],caption_text,page,capbox,fitz,cache,"caption")
    if title_matches is None:
        # Only join a letter-to-letter discretionary hyphen at a PDF line wrap.
        joined=re.sub(r"(?<=[A-Za-z])-[ \t]*\r?\n[ \t]*(?=[a-z])","",caption_text)
        if joined==caption_text:
            return None
        title_matches=_location_match(table["caption"],joined,page,capbox,fitz,cache,"caption")
        if title_matches is None:
            return None
    if any(h.intersects(capbox) for h in hidden):
        return None
    proof=dict(caption_page=page_no,caption_bbox=_rect(capbox),caption_text=printed.strip(),
               full_caption_match=not title_matches,complete_grid_match=False,
               glyphs=title_matches,glyph_unverified=any(x["glyph_unverified"] for x in title_matches))
    cells=[c for c in table["cells"] if c.get("section") in ("thead","tbody","tfoot")]
    grid=" ".join(c["text"] for c in cells)
    signature=_body(grid)
    proof["numeric_token_count"]=len(signature[1])
    body=[c for c in cells if c.get("section")=="tbody" and c["text"].strip()]
    if not body or not any(re.search(r"\d",c["text"]) for c in body):
        return proof
    if any(set(c.get("flags",[])) & {"embedded_media","unresolved_xml_entity"} for c in cells):
        return proof
    # A punctuation-only final row must contribute evidence too. If that
    # evidence would vanish on normalization, decline the single-page claim.
    last_row=max((c.get("group",1),c.get("section_index",1),c["row"]) for c in body)
    if not any(_body(c["text"])[0] for c in body
               if (c.get("group",1),c.get("section_index",1),c["row"])==last_row):
        return proof
    for left,bottom,right in rules:
        if bottom<=top+5 or abs(left-x0)>4 or abs(right-x1)>4:
            continue
        # Rows may have internal horizontal rules. Never accept just a
        # matching prefix, a set of numbers, or a label on its own.
        gridbox=fitz.Rect(x0-2,top,x1+2,bottom)*inverse
        if any(h.intersects(gridbox) for h in hidden):
            return proof
        text=page.get_text("text",clip=gridbox)
        grid_matches=_location_match(grid,text,page,gridbox,fitz,cache,"grid")
        if grid_matches is None:
            continue
        below=page.get_text("text",clip=fitz.Rect(x0-3,bottom-1,x1+3,bottom+20)*inverse)
        if _MARKER.search(text+"\n"+below):
            return proof
        details=title_matches+grid_matches
        # A given unknown print glyph cannot stand for two different letters.
        if len({(d["font_xref"],d["glyph_index"],d["xml_char"]) for d in details})!=len(
            {(d["font_xref"],d["glyph_index"]) for d in details}):
            continue
        proof.update(complete_grid_match=True,glyphs=details,
                     glyph_unverified=any(d["glyph_unverified"] for d in details),
                     region=dict(page=page_no,bbox=_rect(fitz.Rect(x0,box.y0,x1,bottom)*inverse),
                                 grid_bbox=_rect(fitz.Rect(x0,top,x1,bottom)*inverse),
                                 reading_direction=[dx,dy]))
        return proof
    return proof


def locate_tables(tables,pdf):
    """Return a serializable location report for a list or tables.jsonl path.

    Only status 'located' carries pages/regions. Partial evidence can identify
    a caption without establishing a complete table, including its last row.
    The confirmed region covers the caption and grid, not detached footnotes.
    """
    import fitz
    records=_records(tables)
    raw=Path(pdf).read_bytes()
    result=dict(pdf_name=Path(pdf).name,pdf_sha256=sha256(raw).hexdigest(),
                coordinates="unrotated PDF points from upper left, 1-based pages",tables=[])
    counts=Counter(_number(r["table"]["label"]) for r in records)
    cache={}
    with fitz.open(stream=raw,filetype="pdf") as doc:
        identity=result["identity"]=_identity(doc,records)
        if identity["status"]=="verified":
            anchors,continued=_scan(doc,fitz)
        for r in records:
            table=r["table"]; label=_number(table["label"])
            row=dict(ordinal=table["ordinal"],table_id=table["table_id"],label=table["label"],
                     status="unresolved",pages=[],regions=[],evidence={},reason="",value_verified=False)
            result["tables"].append(row)
            if table["status"]!="structured":
                row.update(status="excluded",reason="not_structured")
            elif identity["status"]!="verified":
                row.update(reason=identity["reason"])
            elif not label or counts[label]!=1 or not table["caption"].strip():
                row.update(reason="xml_table_label_or_caption_ambiguous")
            else:
                candidates=[p for a in anchors[label] if (p:=_locate(doc,fitz,table,a,cache))]
                if len(candidates)!=1:
                    row.update(reason="no_unique_caption_and_label",evidence={"matches":len(candidates)})
                    continue
                proof=candidates[0]
                region=proof.pop("region",None)
                row["evidence"]=proof
                if continued[label]:
                    proof["continuation_markers"]=sorted(continued[label])
                    row.update(status="partial",reason="continuation_requires_review")
                elif not region:
                    row.update(status="partial",reason="complete_grid_not_confirmed")
                else:
                    reason=("location_only_unverified_glyph" if proof["glyph_unverified"] else
                            "doi_label_caption_and_complete_grid")
                    row.update(status="located",reason=reason,
                               pages=[region["page"]],regions=[region])
    return result

