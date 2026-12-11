"""Maintainer utility for importing ONLY the pinned XML v2 Python files.

Run in an up-to-date clone with Python 3.11+ and the XML dependencies installed.
Input is a private archive located outside this repository. No network or Git writes.
"""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = "e73e79bc733fcb8511aab173cddce70b1185a9c826066f1902d174c82e5ec617"
FILES = (
    ["field_extract/xml_" + name + ".py" for name in (
        "bundle", "caption_context", "file", "inheritance", "method_evidence", "native",
        "native_context", "paragraphs", "pdf_locator", "review", "select", "values")]
    + ["field_extract/test_" + name + ".py" for name in (
        "review_links", "xml_caption_context", "xml_file", "xml_inheritance", "xml_native",
        "xml_paragraphs", "xml_pdf_locator", "xml_review", "xml_select", "xml_values")]
    + ["table_evidence/__init__.py", "table_evidence/text.py", "table_evidence/values.py"]
)


def install(archive, root):
    raw = archive.read_bytes()
    if sha256(raw).hexdigest() != ARCHIVE:
        raise ValueError("Expected the original XML_table_converter_v2.zip from 2026-12-11")
    with ZipFile(BytesIO(raw)) as z:
        sources = {name: z.read(name) for name in FILES}
    new = []
    for name, data in sources.items():
        compile(data, name, "exec")
        path = root / name
        if path.is_symlink() or path.parent.resolve() != path.parent:
            raise ValueError(f"Refusing linked destination {name}")
        if path.exists():
            if path.read_bytes() != data:
                raise FileExistsError(f"Preserve local edits to {name}. Use a clean clone.")
        else:
            new.append(name)
    for name in new:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(sources[name])
    return new


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    if args.archive.resolve().is_relative_to(ROOT):
        parser.error("Keep the archive outside the repository")
    added = install(args.archive, ROOT)
    print(f"Verified {len(FILES)} source files, installed {len(added)}.")
    for name in added:
        print(name)
