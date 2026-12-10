"""Resolve the field-trial corpus by PDF fingerprint, keeping version redirects."""
import csv
import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SERIES = Path("D:/CA_meta_analysis/materials/BaiduNetdiskDownload/试验系列与SI_20261206")
OCR = Path("D:/CA_meta_analysis/reports/OCR完整结果_2758篇_20261114")
FIG_INDEX = Path("D:/CA_meta_analysis/reports/gpt_remaining_figures_20261201/codex_subscription_20261201/UNIFIED_INDEX.json")
REPORT = ROOT / "reports/extraction_trial_20261209"
BOOK = ROOT / "materials/user_provided/老师的脚本/CA_meta_extraction_handoff_v1.7_2026-10-19/codebook"


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def save(path, value):
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def revise(path, value):
    if path.exists():
        old=path.read_bytes()
        if json.loads(old)==value:
            return
        prior=path.parent/"history"/path.stem/(digest(old)+".json")
        if not prior.exists():atomic(prior,old)
    save(path,value)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def registry():
    papers = {r["文献编号"]: r for r in read_csv(SERIES / "逐篇目录.csv")}
    cohort = read_csv(ROOT / "reports/paired15_struct_20261207/预测产物示例/1743篇共读编排.csv")
    ocr = {r["PDF_SHA256"]: r for r in read_csv(OCR / "完整文献索引.csv")}
    supplements = {}
    for row in read_csv(SERIES / "SI附件清单.csv"):
        if row["类别"] == "补充材料":
            supplements.setdefault(row["文献编号"], []).append({"path": row["文件路径"], "sha": row["SHA256"]})
    result = {}
    for row in cohort:
        pid = row["主文编号"]
        paper = papers[pid]
        sha = paper["原文SHA256"]
        archived = ocr.get(sha, {})
        result[pid] = dict(id=pid, title=row["主文题名"], doi=row["DOI"], sha=sha,
                           pdf=paper["原始文件"], ocr=archived.get("文献编号",""),
                           independent=row["计入独立文献"] == "是", canonical=row["版本指向"],
                           families=row["全部已确认系列"], si=supplements.get(pid, []))
    return result


def freeze():
    docs = registry()
    old = set()
    paths = list((ROOT / "reports/pairing_ocr_20261205/manifests").glob("*.json"))
    for name in ["blind_series20_20261206/文献定位.csv", "paired15_struct_20261207/papers.csv", "ds_ocr20_20261205/manifest.json"]:
        paths.append(ROOT / "reports" / name)
    for path in paths:
        old.update(re.findall(r"[0-9a-f]{64}|CA\d{6}", path.read_text(encoding="utf-8-sig")))
    families = {f for d in docs.values() if d["id"] in old or d["sha"] in old for f in d["families"].split("、") if f}
    eligible = [d for d in docs.values() if d["independent"] and d["id"] not in old and d["sha"] not in old
                and not set(d["families"].split("、")).intersection(families)]
    eligible.sort(key=lambda d: digest(("20261209pilot:" + d["id"]).encode()))
    freeze_doc = dict(seed="20261209pilot:", excluded_manifests=[str(p.relative_to(ROOT)) for p in paths],
                      eligible_count=len(eligible), pilot=[d["id"] for d in eligible[:4]],
                      reserve=[d["id"] for d in eligible[4:8]], papers=list(docs.values()))
    path = REPORT / "manifest.json"
    if path.exists() and read_json(path) != freeze_doc:
        raise ValueError("Cohort changed. Preserve the original manifest and version the new cohort.")
    save(path, freeze_doc)
    return freeze_doc
