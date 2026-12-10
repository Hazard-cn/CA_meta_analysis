"""Page and attachment evidence for production. No validation data is read."""
import base64
import io
import json
import textwrap
from pathlib import Path
from zipfile import ZipFile
import fitz
from PIL import Image,ImageDraw,ImageFont
from docx import Document
from docx.oxml.ns import qn
from field_extract.library import ROOT,atomic,digest
from field_extract.supplements import source_units

OUTPUT=ROOT/"reports/field_visual_v2"
def text_item(value):return dict(type="input_text",text=value)
def image_item(path):
    return dict(type="input_image",detail="high",image_url="data:image/jpeg;base64,"+base64.b64encode(Path(path).read_bytes()).decode())

def collect(p):
    directory=OUTPUT/"papers"/p["id"]/"original_images"
    evidence={};issues=[]
    def image_file(raw):
        f=directory/(digest(raw)+".jpg")
        if not f.exists():atomic(f,raw)
        return str(f)
    def add(key,doc,sha,path,locator,page,text,images):
        evidence[key]=dict(key=key,doc=doc,sha=sha,path=str(path),locator=locator,page=page,text=text,images=images)
    def jpeg(raw):
        im=Image.open(io.BytesIO(raw)).convert("RGB");im.thumbnail((2600,2600))
        buf=io.BytesIO();im.save(buf,"JPEG",quality=92);return image_file(buf.getvalue())
    for path,sha,doc in [(Path(p["pdf"]),p["sha"],"main")]+[(Path(a["path"]),a["sha"],Path(a["path"]).name) for a in p["si"]]:
        raw=path.read_bytes()
        if digest(raw)!=sha:raise ValueError("Changed original "+doc)
        prefix="main" if doc=="main" else sha[:12]
        if path.suffix.lower()==".pdf":
            with fitz.open(stream=raw,filetype="pdf") as pdf:
                for i,page in enumerate(pdf,1):
                    pix=page.get_pixmap(matrix=fitz.Matrix(2,2),alpha=False,colorspace=fitz.csRGB)
                    add(f"{prefix}:p{i}",doc,sha,path,f"PDF physical page {i}",i,page.get_text(sort=True),
                        [image_file(pix.tobytes("jpeg",jpg_quality=88))])
        elif path.suffix.lower()==".docx":
            word=Document(io.BytesIO(raw))
            def extract_element(element):
                parts=[]
                for node in element.iter():
                    if node.tag in {qn("w:t"),qn("m:t")}:parts.append(node.text or "")
                    if node.tag==qn("a:blip"):
                        rel=node.get(qn("r:embed"))
                        if rel:parts.append(f" [embedded symbol {rel}] ")
                return "".join(parts)
            paragraphs="\n".join(extract_element(x._p) for x in word.paragraphs)
            images=[];symbols=[]
            for relid,rel in word.part.rels.items():
                if rel.is_external or not rel.reltype.endswith("/image"):continue
                try:images.append(jpeg(rel.target_part.blob));symbols.append(relid)
                except (ValueError,OSError):issues.append(doc+" unreadable embedded symbol "+relid)
            listing="\nImages in order: "+", ".join(symbols)
            add(prefix+":text",doc,sha,path,"Word paragraphs and embedded figures",None,paragraphs+listing,images)
            for i,t in enumerate(word.tables,1):
                grid=[[extract_element(c._tc) for c in row.cells] for row in t.rows]
                add(f"{prefix}:t{i}",doc,sha,path,f"Word table {i}",None,json.dumps(grid,ensure_ascii=False)+listing,images)
        else:
            units,notes=source_units(dict(path=str(path),sha=sha));issues.extend(doc+" "+v for v in notes)
            for i,u in enumerate(units.values(),1):
                add(f"{prefix}:u{i}",doc,sha,path,u["locator"],u.get("physical_page"),u["text"]+"\n"+json.dumps(u["grid"],ensure_ascii=False),[])
    return evidence,issues

def source_inputs(evidence,keys):
    items=[]
    for key in dict.fromkeys(keys):
        if key not in evidence:continue
        e=evidence[key]
        items.append(text_item(f"Source {key}; {e['doc']}; {e['locator']}\n"+e["text"]))
        items.extend(image_item(path) for path in e["images"])
    if not any(x["type"]=="input_image" for x in items):
        cover=next(iter(evidence.values()))
        items.extend([text_item("Parent article identity page; read only the specifically requested supplement above."),image_item(cover["images"][0])])
    return items
