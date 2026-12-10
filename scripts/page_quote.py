"""Second exact-quote reading order for two-column PDFs."""
import hashlib
from functools import lru_cache
from pathlib import Path
import re

def normalized(s):
    s=s.translate(str.maketrans({"ﬁ":"fi","ﬂ":"fl","ﬀ":"ff","ﬃ":"ffi","ﬄ":"ffl"}))
    s=re.sub(r"(?<=[a-zA-Z])-\s*\n\s*(?=[a-z])","",s)
    return " ".join(s.split())

@lru_cache(maxsize=128)
def column_text(filename,digest,size,mtime,page):
    import fitz
    path=Path(filename)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
        raise ValueError("PDF fingerprint changed during quote verification")
    try:
        pdf = fitz.open(path)
    except (fitz.FileDataError, OSError):
        return ()
    with pdf:
        if not 1 <= page <= len(pdf):
            return ()
        p=pdf[page-1]
        box=p.rect
        middle=(box.x0+box.x1)/2
        return tuple(normalized(p.get_text(clip=clip)) for clip in
                     (fitz.Rect(box.x0,box.y0,middle,box.y1),fitz.Rect(middle,box.y0,box.x1,box.y1)))

def matches(filename,digest,page,quote):
    path=Path(filename)
    if not path.is_file():return False
    stat=path.stat()
    needle=normalized(quote)
    return bool(needle) and any(needle in col for col in column_text(str(path),digest,stat.st_size,stat.st_mtime_ns,page))
