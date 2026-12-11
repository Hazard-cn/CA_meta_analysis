"""Traceable narrative paragraphs from scholarly XML, independent of the PDF.

Only the main article's body is in scope. The text is a whitespace-normalized
projection for searching. The raw XML preserves the source element and inline
markup, including any embedded material omitted from the search projection.
The positional XPath counts element children only and requires no namespace map.
"""
from hashlib import sha256
import json
from pathlib import Path

from lxml import etree

from .xml_file import article_doi
from .xml_native import _fragment, _id, _tag, _text
from .xml_values import open_new


_PARAGRAPHS = {"p", "para", "simple-para"}
_EXCLUDED = {
    "front", "head", "back", "tail", "abstract", "abstract-sec", "trans-abstract",
    "sub-article", "response", "ref-list", "ref", "bibliography", "bibliography-sec",
    "table-wrap", "table-wrap-group", "table", "tgroup", "fig", "fig-group", "figure",
    "caption", "legend", "fn", "fn-group", "footnote", "table-footnote", "table-wrap-foot",
    "supplementary-material", "inline-supplementary-material", "supplementary-materials",
    "app", "app-group", "appendix", "appendices", "ack", "acknowledgment",
    "acknowledgments", "conflict-of-interest", "permissions", "author-notes",
}


def _xpath(position):
    return "".join(f"/*[{n}]" for n in position)


def _child_text(node, *names):
    return next((_text(c) for c in node if _tag(c) in names), "")


def _walk(node, position=(1,), body=False, sections=(), list_labels=()):
    tag = _tag(node)
    if tag in _EXCLUDED:
        return
    body = body or tag == "body"
    if body and tag in {"sec", "section"}:
        sections = (*sections, dict(id=_id(node), label=_child_text(node, "label"),
                                    title=_child_text(node, "title", "section-title"),
                                    source_xpath=_xpath(position)))
    if body and tag == "list-item":
        list_labels = (*list_labels, _child_text(node, "label"))
    if body and tag in _PARAGRAPHS:
        yield node, position, sections, list_labels
    elements = (child for child in node if isinstance(child.tag, str))
    for index, child in enumerate(elements, 1):
        yield from _walk(child, (*position, index), body, sections, list_labels)


def _project(node):
    references, flags = [], []

    def content(e):
        tag = _tag(e)
        if not tag:
            if isinstance(e, etree._Entity):
                flags.append("unresolved_xml_entity")
                return "&" + e.name + ";"
            return ""
        if tag in _EXCLUDED:
            flags.append("embedded_nonprose_omitted")
            return " "
        if e is not node and tag in _PARAGRAPHS:
            flags.append("nested_paragraph_separate")
            return " "
        if tag in {"xref", "cross-ref", "cross-refs", "float-anchor"}:
            references.extend((e.get("rid") or e.get("refid") or "").split())
        if tag in {"br", "break", "hsp", "vsp", "mspace"}:
            return " "
        if tag in {"graphic", "inline-graphic", "glyph", "img", "inline-figure"}:
            flags.append("embedded_media")
            return " "
        if tag in {"sup", "sub", "inf", "superscript", "subscript"}:
            flags.append("inline_script_markup")
        if tag in {"math", "tex-math", "formula", "inline-formula", "disp-formula"}:
            flags.append("math_markup")
        if tag in {"annotation", "annotation-xml", "alt-text", "alt-title"}:
            return ""
        if tag == "alternatives":
            # Avoid rendering both formula representations as one expression.
            for name in ("math", "tex-math"):
                for child in e:
                    if _tag(child) == name:
                        return content(child)
            flags.append("unresolved_alternatives")
            return " "
        if tag == "label" and _tag(e.getparent()) == "list-item":
            return " "
        return (e.text or "") + "".join(content(child) + (child.tail or "") for child in e)

    text = " ".join(content(node).split())
    return text, list(dict.fromkeys(references)), list(dict.fromkeys(flags))


def iter_paragraphs(raw: bytes, source_name=""):
    """Yield one source record per non-empty body paragraph, in document order."""
    fingerprint = sha256(raw).hexdigest()
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.fromstring(raw, parser)
    doi, doi_status = article_doi(raw)
    ordinal = 0
    for node, position, sections, list_labels in _walk(root):
        text, refs, flags = _project(node)
        if not text:
            continue
        ordinal += 1
        # The address stays stable if future releases include more paragraph types.
        paragraph_id = fingerprint[:16] + ".p" + ".".join(map(str, position))
        yield dict(paragraph_id=paragraph_id, ordinal=ordinal, xml=source_name, sha256=fingerprint,
                   doi=doi, doi_status=doi_status, source_xpath=_xpath(position),
                   xml_element_id=_id(node), tag=_tag(node), page=None,
                   section_path=[s["title"] or s["label"] for s in sections],
                   sections=list(sections), list_labels=list(list_labels), text=text,
                   raw_xml=_fragment(node), reference_ids=refs, flags=flags)


def export_paragraphs(source: Path, output: Path, *, expected_sha256=None) -> int:
    """Write a new paragraphs.jsonl atomically. Return zero for a missing body."""
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise ValueError("段落输出不能覆盖来源 XML")
    raw = source.read_bytes()
    if expected_sha256 is not None and sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("正文与表格的来源 XML 指纹不一致")
    count = 0
    with open_new(output) as stream:
        for record in iter_paragraphs(raw, source.name):
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            count += 1
    return count
