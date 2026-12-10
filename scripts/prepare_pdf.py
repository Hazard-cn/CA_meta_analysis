"""Render every PDF page and retain a traceable text layer; this is not visual review."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from path_safety import new_directory


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare_pdf(pdf, output_dir, dpi=180):
    pdf = Path(pdf).expanduser().resolve(strict=True)
    if pdf.suffix.lower() != ".pdf" or not pdf.is_file():
        raise ValueError(f"不是PDF文件：{pdf}")
    if not 72 <= dpi <= 600:
        raise ValueError("dpi须在72至600之间")
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError("PDF准备需要PyMuPDF；请安装包内requirements.txt所列依赖后重试。") from exc
    source_hash = sha256(pdf)
    with fitz.open(pdf) as doc:
        if doc.needs_pass or not len(doc):
            raise ValueError("PDF加密或无可用页面")
        output_dir = new_directory(output_dir, inputs=[pdf])
        (output_dir / "pages").mkdir()
        (output_dir / "text").mkdir()
        pages = []
        for number, page in enumerate(doc, 1):
            image = f"pages/page_{number:04d}.png"
            text = f"text/page_{number:04d}.txt"
            pixmap = page.get_pixmap(dpi=dpi, alpha=False)
            pixmap.save(output_dir / image)
            extracted = page.get_text("text", sort=True)
            (output_dir / text).write_text(extracted, encoding="utf-8")
            pages.append({"page": number, "image": image, "text": text,
                          "image_sha256": sha256(output_dir / image),
                          "text_sha256": sha256(output_dir / text),
                          "text_characters": len(extracted),
                          "visual_review_status": "pending"})
    if sha256(pdf) != source_hash:
        raise RuntimeError("PDF准备期间来源文件发生变化，停止交付")
    manifest = {"schema_version": "2.2", "pdf": str(pdf), "pdf_sha256": source_hash,
                "page_count": len(pages), "dpi": dpi, "pages": pages,
                "rendering_complete": True, "visual_review_complete": False,
                "source_accuracy_verified": False, "analysis_ready": False}
    (output_dir / "render_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dpi", type=int, default=180)
    args = parser.parse_args(argv)
    try:
        manifest = prepare_pdf(args.pdf, args.output_dir, args.dpi)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"已渲染{manifest['page_count']}页；尚未进行视觉复核。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
