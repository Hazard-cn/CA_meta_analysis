"""Hash-bound supplementary source locators for office tables, text and PDF pages."""
import csv
import io
import re
from pathlib import Path
from zipfile import ZipFile

import fitz
from docx import Document
from openpyxl import load_workbook
from .library import digest


def source_units(attachment):
    path=Path(attachment["path"])
    sha=attachment["sha"]
    if not path.is_file() or digest(path.read_bytes())!=sha:
        return {},["supplement missing or fingerprint mismatch"]
    units={}
    issues=[]
    def add(label,kind,grid=None,text="",page=None):
        key=f"SI_{sha[:14]}_{len(units)+1}"
        units[key]=dict(document=path.name,document_sha=sha,path=str(path),locator=label,
                        page=page or 1,physical_page=page,kind=kind,grid=grid or [],text=text)
    def table(label,rows):
        # Repeat the header for context in large tables, preserving native row numbers.
        # The grid itself remains a single coordinate system for lookup.
        cells=[["" if c is None else str(c) for c in row] for row in rows]
        if cells:add(label,"table",cells)
    try:
        ext=path.suffix.lower()
        if ext==".pdf":
            with fitz.open(path) as doc:
                for page in doc:add("PDF page "+str(page.number+1),"page",text=page.get_text(sort=True),page=page.number+1)
        elif ext==".docx":
            doc=Document(path)
            for i,t in enumerate(doc.tables,1):
                table("Word table "+str(i),([c.text for c in row.cells] for row in t.rows))
            text="\n".join(p.text for p in doc.paragraphs)
            if text.strip():add("Word paragraphs","text",text=text)
            with ZipFile(path) as z:
                if any(k.startswith("word/media/") for k in z.namelist()):issues.append("Word embedded images pending visual inventory")
        elif ext==".xlsx":
            book=load_workbook(path,read_only=True,data_only=True)
            try:
                for sheet in book:
                    if sheet.max_row and sheet.max_column and sheet.max_row*sheet.max_column>1_000_000:
                        issues.append("large worksheet pending: "+sheet.title);continue
                    table("worksheet "+sheet.title,sheet.values)
            finally:book.close()
            with ZipFile(path) as z:
                if any(k.startswith(("xl/media/","xl/charts/")) for k in z.namelist()):issues.append("workbook graphics pending visual inventory")
        elif ext==".csv":
            raw=path.read_bytes()
            for enc in ("utf-8-sig","gb18030","cp1252"):
                try:
                    text=raw.decode(enc);break
                except UnicodeDecodeError:continue
            else:raise ValueError("unknown CSV encoding")
            table("CSV rows",csv.reader(io.StringIO(text),dialect=csv.Sniffer().sniff(text[:8000],delimiters=",;\t")))
        else:issues.append("supplement format pending: "+ext)
    except (OSError,ValueError,KeyError,csv.Error,IndexError) as exc:
        issues.append("supplement parse failed: "+type(exc).__name__)
    return units,issues
