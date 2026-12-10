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


def text_quality(text):
    compact = ''.join(text.split())
    total = len(compact)
    letters = sum(c.isalpha() for c in compact)
    cjk = sum('\u3400' <= c <= '\u9fff' for c in compact)
    latin = re.findall(r'[A-Za-z]+', text)
    latin_letters = sum(map(len, latin))
    singleton_ratio = sum(len(w) == 1 for w in latin) / max(1, latin_letters)
    replacement_ratio = text.count('\ufffd') / max(1, total)
    reasons = []
    if total >= 80 and letters / total < .35:
        reasons.append('low_letter_ratio')
    if latin_letters >= 30 and cjk < 20 and singleton_ratio > .65:
        reasons.append('fragmented_latin_characters')
    if replacement_ratio > .01:
        reasons.append('replacement_characters')
    return {'suspect': bool(reasons), 'reasons': reasons, 'nonspace_chars': total,
            'letter_ratio': round(letters / max(1, total), 4),
            'singleton_latin_ratio': round(singleton_ratio, 4),
            'replacement_ratio': round(replacement_ratio, 4)}


def check_metadata_quality(packet):
    for source in packet['sources']:
        source['text_quality'] = text_quality(source['text'])
        source['text_usable'] = not source['text_quality']['suspect']
    scientific = [x for x in packet['sources'] if x['source_id'] != 'publication_metadata']
    packet['text_quality'] = text_quality('\n'.join(x['text'] for x in scientific))
    if packet['text_quality']['suspect'] or any(not x['text_usable'] for x in scientific):
        packet['complete'] = False
        packet['limitations'] = sorted(set(packet['limitations'] + ['unreadable_metadata_provisionally_retain']))
    return packet


ABSTRACT_START = re.compile(r'(?im)^\s*(?:a\s*b\s*s\s*t\s*r\s*a\s*c\s*t|summary|摘要)\s*[:：]?\s*')
ABSTRACT_END = re.compile(r'(?im)^\s*(?:(?:\d+[.\s]+)?(?:introduction|background)\b|key\s*words?\b|关键词|引言|©|copyright\b)')


def bounded_abstract(text):
    """Do not silently use body text when the abstract end cannot be located."""
    start = ABSTRACT_START.search(text)
    if not start:
        return '', 'abstract_heading_not_found'
    tail = text[start.end():]
    stop = ABSTRACT_END.search(tail)
    if not stop or stop.start() > 12000:
        return '', 'abstract_end_not_confirmed'
    abstract = normal(tail[:stop.start()])
    return (abstract, '') if abstract else ('', 'abstract_empty')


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
    publication = ''
    with fitz.open(p) as doc:
        if doc.needs_pass:
            raise ValueError("encrypted_pdf")
        for i in range(min(2, len(doc))):
            page = doc[i]
            # Native PDF block order avoids vertical interleaving of two columns.
            text = page.get_text(sort=False)
            full.append(text)
            if i == 0:
                lines = [line for block in page.get_text('dict')['blocks'] for line in block.get('lines', [])]
                abstract_y = next((line['bbox'][1] for line in lines
                    if ABSTRACT_START.match(' '.join(s['text'] for s in line['spans']).strip())), page.rect.height * .55)
                publication = normal(page.get_text(clip=fitz.Rect(0, 0, page.rect.width,
                    min(abstract_y, page.rect.height * .3)), sort=False))
                for block in page.get_text("dict")["blocks"]:
                    for line in block.get("lines", []):
                        raw = " ".join(s["text"] for s in line["spans"]).strip()
                        if len(raw) > 5 and line["bbox"][1] < abstract_y:
                            size = max(s["size"] for s in line["spans"])
                            if not re.search(r"journal|www\.|https?://|contents|elsevier|springer|wiley", raw, re.I):
                                title_parts.append((size, line["bbox"][1], raw))
        page_count = len(doc)
    text = "\n".join(full)
    abstract, boundary_problem = bounded_abstract(text)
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
    if publication:
        units.append({'source_id': 'publication_metadata', 'text': publication, 'physical_pages': [1],
                      'allowed_use': 'publication_type_only'})
    return check_metadata_quality({"paper_id": row["paper_id"], "stage": "title_abstract", "sources": units,
            "complete": bool(title and abstract), "metadata_method": "bounded_abstract_native_block_order_unreviewed",
            "abstract_boundary_confirmed": bool(abstract),
            "filename_hint": re.sub(r"^\d{4}\s+", "", p.stem), "pdf_page_count": page_count,
            "limitations": ([boundary_problem] if boundary_problem else []) + ([] if title else ['title_not_located']), "images": []})


def fulltext(row, config):
    limits = config["input_limits"]
    sources, images, coverage, limitations = [], [], [], []
    total = 0
    with fitz.open(row["pdf_path"]) as doc:
        if doc.needs_pass:
            raise ValueError("encrypted_pdf")
        page_texts = [page.get_text(sort=False) for page in doc]
        document_suspect = sum(text_quality(t)['suspect'] for t in page_texts) >= max(2, len(doc) / 2)
        for i, page in enumerate(doc, 1):
            raw = page_texts[i - 1]
            quality = text_quality(raw)
            quality['document_suspect'] = document_suspect
            suspect = quality['suspect'] or document_suspect
            used = raw[:max(0, limits["max_text_chars"] - total)]
            if len(used) != len(raw):
                limitations.append(f"text_limit_page_{i}")
            total += len(used)
            if used.strip():
                sources.append({"source_id": f"p{i:04d}", "text": used, "physical_page": i,
                                "text_quality": quality, "text_usable": not suspect})
            image = None
            needs_image = len(normal(raw)) < limits["sparse_page_chars"] or suspect
            if needs_image:
                if len(images) < limits["max_sparse_page_images"]:
                    pix = page.get_pixmap(dpi=limits["image_dpi"], alpha=False)
                    data = pix.tobytes("jpeg")
                    image = {"source_id": f"image_p{i:04d}", "physical_page": i,
                             "sha256": hashlib.sha256(data).hexdigest(),
                             "data_url": "data:image/jpeg;base64," + base64.b64encode(data).decode(),
                             "relative_path": f"page_images/{i:04d}.jpg",
                             "fallback_reason": 'unreadable_text' if suspect else 'sparse_text'}
                    images.append(image)
                else:
                    limitations.append(f"image_limit_page_{i}")
            coverage.append({"physical_page": i, "text_chars": len(raw), "sent_text_chars": len(used),
                              "image_supplied": image is not None, 'text_quality': quality,
                              'readable_source_supplied': bool(image) or (bool(used.strip()) and not suspect)})
    return {"paper_id": row["paper_id"], "stage": "full_text", "complete": not limitations,
            "sources": sources, "images": images, "page_coverage": coverage,
            "limitations": limitations, "pdf_page_count": len(coverage), 'document_text_quality_suspect': document_suspect}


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
