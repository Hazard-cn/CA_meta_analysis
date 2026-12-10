"""Read a registered legacy Word attachment through a separate DOCX copy."""
import argparse
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from field_extract.library import ROOT,REPORT,atomic,digest,read_json,save


def convert(source,sha):
    source=Path(source)
    if source.suffix.lower()!=".doc" or digest(source.read_bytes())!=sha:raise ValueError("Invalid registered DOC")
    folder=ROOT/"reports/field_scoped_v4/legacy_word"/sha
    folder.mkdir(parents=True,exist_ok=True)
    out=folder/"converted.docx"
    receipt=folder/"conversion.json"
    if out.is_file() and receipt.is_file() and digest(out.read_bytes())==read_json(receipt)["docx_sha"]:
        return out
    exe=Path(os.environ.get("ProgramFiles","C:/Program Files"))/"Microsoft Office/root/Office16/wordconv.exe"
    if not exe.is_file():raise FileNotFoundError("Office Word converter unavailable")
    with TemporaryDirectory(dir=folder) as tmp:
        generated=Path(tmp)/"converted.docx"
        subprocess.run([str(exe),"-oice","-nme",str(source),str(generated)],check=True,
                       timeout=70,creationflags=subprocess.CREATE_NO_WINDOW,capture_output=True)
        with ZipFile(generated) as archive:
            if "word/document.xml" not in archive.namelist():raise ValueError("Converted file lacks main document")
        raw=generated.read_bytes();atomic(out,raw)
    save(receipt,dict(source=str(source),source_sha=sha,docx_sha=digest(raw),converter=str(exe)))
    return out


def include_legacy(paper,evidence,issues):
    from field_extract_visual.originals import collect
    for item in paper["si"]:
        path=Path(item["path"])
        if path.suffix.lower()!=".doc":continue
        try:
            derived=convert(path,item["sha"]);derived_sha=digest(derived.read_bytes())
            sections,notes=collect(dict(id=paper["id"],pdf=str(derived),sha=derived_sha,si=[]))
        except (OSError,ValueError,subprocess.SubprocessError) as error:
            issues.append(path.name+" DOC conversion incomplete: "+type(error).__name__)
            continue
        if not sections:continue
        for old,section in sections.items():
            key=item["sha"][:12]+":"+old.split(":",1)[1]
            evidence[key]=dict(section,key=key,doc=path.name,sha=item["sha"],path=str(path),
                               converted_sha=derived_sha,locator=path.name+" / "+section["locator"])
        issues[:]=[v for v in issues if v!=path.name+" supplement format pending: .doc"]
        issues.extend(notes)


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--ids",nargs="+",required=True);args=parser.parse_args()
    papers={p["id"]:p for p in read_json(REPORT/"manifest.json")["papers"]}
    for pid in args.ids:
        for a in papers[pid]["si"]:
            if Path(a["path"]).suffix.lower()==".doc":print(pid,convert(a["path"],a["sha"]),flush=True)
