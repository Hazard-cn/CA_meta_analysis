"""Extract one original academic XML file to UTF-8 JSONL, one record per source table."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from lxml import etree

from .xml_native import parse_xml_tables


def article_doi(raw):
    """Read only identifiers at document metadata paths, excluding cited/sub-articles."""
    root = etree.fromstring(raw, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    tag = etree.QName(root).localname
    docs, articles, identifiers = [], [], []
    if tag in ("article", "converted-article"):
        articles.append(root)
    elif tag == "doc":
        docs.append(root)
    elif tag == "full-text-retrieval-response":
        for element in root.findall("./{*}coredata/{*}doi"):
            if re.fullmatch(r"https?://prismstandard\.org/namespaces/basic/[\d.]+/?",
                            etree.QName(element).namespace or ""):
                identifiers.append(element)
        docs = root.findall("./{*}originalText/{*}doc")
    for doc in docs:
        identifiers.extend(doc.findall("./{*}meta/{http://www.elsevier.com/xml/xocs/dtd}doi"))
        for name in ("article", "converted-article"):
            articles.extend(doc.findall(f"./{{*}}serial-item/{{*}}{name}"))
    for article in articles:
        identifiers.extend(article.findall("./{*}item-info/{*}doi"))
        for article_id in article.findall("./{*}front/{*}article-meta/{*}article-id"):
            if article_id.get("pub-id-type", "").casefold() == "doi":
                identifiers.append(article_id)
    values = {}
    for element in identifiers:
        value = (element.text or "").strip()
        if not value and len(element) == 0:
            continue
        value = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", value, flags=re.I)
        if len(element) or not re.fullmatch(r"10\.\d{4,9}/\S+", value):
            return "", "invalid"
        values.setdefault(value.casefold(), value)
    if not values:
        return "", "missing"
    if len(values) > 1:
        return "", "conflict"
    return next(iter(values.values())), "explicit"


def extract_file(source: Path, output: Path):
    """Return source hash and table counts; publish only complete, new files."""
    if output.resolve() == source.resolve():
        raise ValueError("输出路径与输入 XML 相同")
    if os.path.lexists(output):
        raise FileExistsError(f"输出路径已存在，请另选新文件：{output}")
    raw = source.read_bytes()
    fingerprint = sha256(raw).hexdigest()
    tables = parse_xml_tables(raw)
    doi, doi_status = article_doi(raw)
    counts = Counter(t["status"] for t in tables)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf8", newline="\n", suffix=".tmp",
            dir=output.parent, delete=False
        ) as f:
            temporary = Path(f.name)
            for t in tables:
                # No archive/PDF binding was performed in single-file mode.
                record = dict(
                    paper="", doi=doi, doi_status=doi_status, xml=source.name, sha256=fingerprint,
                    ordinal=t["ordinal"], table_id=t["table_id"], label=t["label"],
                    status=t["status"], classification="", page="", region="",
                    identification="", correspondence_state="single_xml",
                    indexed_pdf_label="", component_regions="", table=t,
                )
                json.dump(record, f, ensure_ascii=False, separators=(",", ":"))
                f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        # Both branches fail if another process created output after the precheck.
        if os.name == "nt":
            os.rename(temporary, output)
        else:
            os.link(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return fingerprint, counts


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("xml", type=Path, help="单个 CALS 或 JATS 学术 XML 文件")
    cli.add_argument("--out", "-o", required=True, type=Path, help="新建的 UTF-8 JSONL 文件")
    args = cli.parse_args(argv)
    try:
        fingerprint, counts = extract_file(args.xml, args.out)
    except (OSError, ValueError, etree.XMLSyntaxError) as exc:
        print(f"提取失败：{exc}", file=sys.stderr)
        return 1
    summary = dict(xml=args.xml.name, sha256=fingerprint, output=str(args.out),
                   tables=sum(counts.values()), status_counts=dict(counts))
    if not counts:
        summary["message"] = "原文件没有解析器支持的表容器；已写出零条记录。"
    elif not counts["structured"]:
        summary["message"] = "已保存原表状态，未发现可用的原生文字网格。"
    print(json.dumps(summary, ensure_ascii=False), file=sys.stderr)
    return 0 if counts["structured"] else 3


if __name__ == "__main__":
    sys.exit(main())

