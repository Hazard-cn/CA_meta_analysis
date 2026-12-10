"""Add stand-alone and archived supplemental images to the common source manifest."""
import io
from pathlib import Path
from zipfile import ZipFile

from PIL import Image, ImageOps
from field_extract.library import atomic,digest
from field_extract_visual.originals import collect as collect_common
from .read import OUTPUT

IMAGE_EXTENSIONS={".jpg",".jpeg",".png",".tif",".tiff",".webp",".bmp"}


def collect(paper):
    evidence,issues=collect_common(paper)
    def add(raw,path,sha,label):
        image_sha=digest(raw)
        with Image.open(io.BytesIO(raw)) as src:
            for frame in range(getattr(src,"n_frames",1)):
                src.seek(frame)
                img=ImageOps.exif_transpose(src).convert("RGB")
                stored=OUTPUT/"papers"/paper["id"]/"original_images"/f"{image_sha}_{frame+1}.jpg"
                if not stored.is_file():
                    buf=io.BytesIO();img.save(buf,"JPEG",quality=96);atomic(stored,buf.getvalue())
                key=f"{sha[:12]}:image{image_sha[:14]}_{frame+1}"
                caption=f"{label}, image {frame+1}, original {img.width} × {img.height} pixels"
                evidence[key]=dict(key=key,doc=path.name,sha=sha,path=str(path),locator=caption,
                                   page=None,text=caption,images=[str(stored)],member_sha=image_sha)
    for a in paper["si"]:
        path=Path(a["path"]);ext=path.suffix.lower();sha=a["sha"]
        if ext in IMAGE_EXTENSIONS:
            raw=path.read_bytes()
            if digest(raw)!=sha:raise ValueError("Supplement image identity mismatch")
            add(raw,path,sha,path.name)
            handled=path.name+" supplement format pending: "+ext
            issues=[i for i in issues if i!=handled]
        elif ext==".zip":
            with ZipFile(path) as archive:
                for member in archive.infolist():
                    if member.is_dir() or member.filename.startswith("__MACOSX/"):continue
                    if Path(member.filename).suffix.lower() in IMAGE_EXTENSIONS:
                        add(archive.read(member),path,sha,member.filename)
    return evidence,issues
