"""Index caption candidates from PDF text before any extraction work is queued."""
import argparse
import re
import unicodedata
from pathlib import Path

import fitz

from item_gate import save


LABEL = re.compile(r"^(fig(?:ure)?|tab(?:le)?)\.?\s+(S?\d+[a-z]?|[IVXLCDM]+)(?!\w)", re.I)
PROSE = re.compile(r"^(?:\s*(?:[,;)]|and\b|shows?\b|presents?\b|summari[sz]es?\b|lists?\b|illustrates?\b|compares?\b|for descriptions\b))", re.I)


def source_registry(pdf):
    entries = {}
    with fitz.open(str(pdf)) as doc:
        for page_no, page in enumerate(doc, 1):
            for block in page.get_text("dict", flags=fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES)["blocks"]:
                for line in block.get("lines", []):
                    label = "".join(span["text"] for span in line["spans"])
                    label = " ".join(unicodedata.normalize("NFKC", label).split())
                    match = LABEL.match(label)
                    if not match:
                        continue
                    tail = label[match.end():]
                    if PROSE.match(tail):
                        continue
                    kind = "Figure" if match[1].lower().startswith("fig") else "Table"
                    number = match[2]
                    key = f"p{page_no:03d}_{kind.lower()}{number.lower()}"
                    row = {"id": key, "page": page_no, "locator": f"{kind} {number}",
                           "caption_hint": label[:240], "bbox_pdf_points": [round(v, 1) for v in line["bbox"]]}
                    if key not in entries or len(label) > len(entries[key]["caption_hint"]):
                        entries[key] = row
    return sorted(entries.values(), key=lambda x: (x["page"], x["id"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    save(args.out, source_registry(args.pdf))
