"""Read-only PDF inventory, reproducible proportional sampling and source packets."""
from __future__ import annotations

import base64
from collections import defaultdict, Counter
import hashlib
import json
import math
from pathlib import Path
import random
import re
import unicodedata

import fitz


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def normal(text):
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    return re.sub(r"\s+", " ", text).strip()


def inventory(root):
    root = Path(root).resolve(strict=True)
    rows = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() != ".pdf":
            continue
        rel = p.relative_to(root).as_posix()
        rows.append({"paper_id": "S" + hashlib.sha256(rel.encode()).hexdigest()[:16],
                     "pdf_path": str(p.resolve()), "relative_path": rel,
                     "stratum": rel.split("/")[0] if "/" in rel else "root",
                     "bytes": p.stat().st_size})
    return rows


def sample_rows(rows, size, seed):
    if size <= 0 or size > len(rows):
        raise ValueError("抽样数量必须介于 1 与 PDF 总数之间")
    groups = defaultdict(list)
    for row in rows:
        groups[row["stratum"]].append(row)
    quotas = {k: math.floor(len(v) * size / len(rows)) for k, v in groups.items()}
    order = sorted(groups, key=lambda k: (-(len(groups[k]) * size / len(rows) - quotas[k]), k))
    for k in order[:size - sum(quotas.values())]:
        quotas[k] += 1
    rng = random.Random(seed)
    chosen = []
    for k in sorted(groups):
        chosen += rng.sample(sorted(groups[k], key=lambda r: r["relative_path"]), quotas[k])
    return sorted(chosen, key=lambda r: r["relative_path"]), quotas


def metadata(row):
    """Only first two pages; an uncertain boundary never becomes absence evidence."""
    p = Path(row["pdf_path"])
    units, full, title_parts = [], [], []
    with fitz.open(p) as doc:
        if doc.needs_pass:
            raise ValueError("encrypted_pdf")
        for i in range(min(2, len(doc))):
            page = doc[i]
            text = page.get_text(sort=True)
            full.append(text)
            if i == 0:
                for block in page.get_text("dict")["blocks"]:
                    for line in block.get("lines", []):
                        raw = " ".join(s["text"] for s in line["spans"]).strip()
                        if len(raw) > 5 and line["bbox"][1] < page.rect.height * .55:
                            size = max(s["size"] for s in line["spans"])
                            if not re.search(r"journal|www\.|https?://|contents|elsevier|springer|wiley", raw, re.I):
                                title_parts.append((size, line["bbox"][1], raw))
        page_count = len(doc)
    text = "\n".join(full)
    # Explicit abstract heading, including letter-spaced PDF headings.
    start = re.search(r"(?im)^\s*(?:a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|summary|摘要)\s*[:：]?\s*", text)
    abstract = ""
    if start:
        tail = text[start.end():]
        stop = re.search(r"(?im)^\s*(?:(?:\d+[.\s]+)?(?:introduction|background)|key\s*words?\s*[:：]|关键词|引言)\b", tail)
        abstract = normal(tail[:stop.start()] if stop else tail[:6000])
    if title_parts:
        largest = max(x[0] for x in title_parts)
        title = normal(" ".join(x[2] for x in sorted(title_parts, key=lambda x: x[1]) if x[0] >= largest * .93))
    else:
        title = ""
    keyword = re.search(r"(?im)^\s*(?:key\s*words?|关键词)\s*[:：]\s*(.+)$", text)
    values = {"title": title, "abstract": abstract, "keywords": normal(keyword[1]) if keyword else ""}
    for name, value in values.items():
        if value:
            units.append({"source_id": name, "text": value, "physical_pages": list(range(1, min(2, page_count) + 1))})
    return {"paper_id": row["paper_id"], "stage": "title_abstract", "sources": units,
            "complete": bool(title and abstract), "metadata_method": "explicit_heading_and_font_heuristic_unreviewed",
            "filename_hint": re.sub(r"^\d{4}\s+", "", p.stem), "pdf_page_count": page_count,
            "limitations": [] if title and abstract else ["title_or_abstract_not_located"], "images": []}


def fulltext(row, config):
    limits = config["input_limits"]
    sources, images, coverage, limitations = [], [], [], []
    total = 0
    with fitz.open(row["pdf_path"]) as doc:
        if doc.needs_pass:
            raise ValueError("encrypted_pdf")
        for i, page in enumerate(doc, 1):
            raw = page.get_text(sort=True)
            used = raw[:max(0, limits["max_text_chars"] - total)]
            if len(used) != len(raw):
                limitations.append(f"text_limit_page_{i}")
            total += len(used)
            if used.strip():
                sources.append({"source_id": f"p{i:04d}", "text": used, "physical_page": i})
            image = None
            if len(normal(raw)) < limits["sparse_page_chars"]:
                if len(images) < limits["max_sparse_page_images"]:
                    pix = page.get_pixmap(dpi=limits["image_dpi"], alpha=False)
                    data = pix.tobytes("jpeg")
                    image = {"source_id": f"image_p{i:04d}", "physical_page": i,
                             "sha256": hashlib.sha256(data).hexdigest(),
                             "data_url": "data:image/jpeg;base64," + base64.b64encode(data).decode()}
                    images.append(image)
                else:
                    limitations.append(f"image_limit_page_{i}")
            coverage.append({"physical_page": i, "text_chars": len(raw), "sent_text_chars": len(used),
                             "image_supplied": image is not None})
    return {"paper_id": row["paper_id"], "stage": "full_text", "complete": not limitations,
            "sources": sources, "images": images, "page_coverage": coverage,
            "limitations": limitations, "pdf_page_count": len(coverage)}


def audit_packet(packet):
    result = dict(packet)
    result["images"] = [{k: v for k, v in im.items() if k != "data_url"} for im in packet["images"]]
    return result


def request_content(packet):
    content = [{"type": "text", "text": json.dumps(audit_packet(packet), ensure_ascii=False)}]
    for im in packet["images"]:
        content.append({"type": "text", "text": f"来源 {im['source_id']}，物理页 {im['physical_page']}"})
        content.append({"type": "image_url", "image_url": {"url": im["data_url"], "detail": "high"}})
    return content
