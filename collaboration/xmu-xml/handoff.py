"""Run XMU handoffs offline. Only reviewed, redistributable inputs go in an attempt."""
import argparse
import csv
import hashlib
import json
import re
import shutil
import sys
import tempfile
import zipfile
from collections import Counter
from datetime import date
from pathlib import Path

import receipt as xml
from receipt import read_rows, require

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PRIVATE = REPO.parent / "xmu-private"
sys.path.insert(0, str(REPO))
PILOT = "S66bb539d4a0e193c"
PILOT_DOI = "10.1016/j.fcr.2017.11.011"
PILOT_HASH = "591680823bc0f8157898a76557165b09305ab6ddaa89f6eb4f89bb55b8801147"
SI = "paper_id doi catalog_http object_http route object_ref status filename bytes sha256".split()
KINDS = ["structured", "image_only", "grid_conflict", "no_grid"]
COUNTS = ["tables", *KINDS, "raw_cells", "values", "paragraphs", "review_entries", "pdf_located"]
FIELDS = ["paper_id", "doi", "source_sha256", "version", "status", *COUNTS, "pdf_status", "manifest_sha256"]
OUTPUTS = {"paragraphs.jsonl", "review.html", "review_queue.csv", "tables.jsonl", "values.csv", "values.jsonl"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def attempt(name):
    m = re.fullmatch(r"(B[0-9]{3}|SI[0-9]{3}|SI-PILOT)-([0-9]{4}-[0-9]{2}-[0-9]{2})-([0-9]{2})", name)
    require(m and m[3] != "00", "Use B001-YYYY-MM-DD-01, SI001-YYYY-MM-DD-01 or SI-PILOT-YYYY-MM-DD-01")
    date.fromisoformat(m[2])
    return m[1]


def queue(batch):
    if batch == "SI-PILOT":
        return {PILOT: {"paper_id": PILOT, "doi": PILOT_DOI, "si_batch": batch}}
    root, key = (HERE / "si", "si_batch") if batch.startswith("SI") else (HERE, "batch")
    with (root / "tasks.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = {r["paper_id"]: r for r in csv.DictReader(f) if r[key] == batch}
    require(rows, "Unknown batch")
    return rows


def paths(name):
    folder = HERE / "si" if attempt(name).startswith("SI") else HERE
    return folder / "results" / (name + ".csv"), HERE / "tables/results" / (name + ".csv")


def todo(batch, limit):
    tasks = queue(batch)
    require(limit > 0, "Use a positive limit")
    folder = (HERE / "si" if batch.startswith("SI") else HERE) / "results"
    seen, open_review = set(), {}
    for path in sorted(folder.glob(batch + "-*.csv")):
        require(attempt(path.stem) == batch, "Invalid receipt name")
        rows = read_rows(path, SI if batch.startswith("SI") else xml.FIELDS)
        if batch.startswith("SI"):
            si_files(rows, batch)
        else:
            xml.validate(rows, tasks)
            _, second = paths(path.stem)
            if second.exists():
                tables = read_rows(second, FIELDS)
                validate_tables(tables, rows)
                failed = [r["paper_id"] for r in tables if r["status"] == "failed"]
                if failed:
                    print("转换失败，查原记录后决定是否重试", path.stem, *failed)
            elif any(r["status"] in xml.SUCCESS for r in rows):
                print("待转换正文回执", path.stem)
        pids = {r["paper_id"] for r in rows}
        for pid in pids:
            review = {r["status"] for r in rows if r["paper_id"] == pid} & {"retry", "needs_review"}
            if review:
                open_review[pid] = (path.stem, sorted(review))
            else:
                open_review.pop(pid, None)
        seen.update(pids)
    for pid, (source, flags) in sorted(open_review.items()):
        print("需查前次回执", source, pid, *flags)
    pending = [t for pid, t in tasks.items() if pid not in seen]
    print(f"{batch} | {len(tasks)} 篇，已有回执 {len(seen)} 篇，未尝试 {len(pending)} 篇。另查 Issues、PR 和待重试项。")
    for row in pending[:limit]:
        print(json.dumps(row, ensure_ascii=False))


def write_csv(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def status(counts):
    if counts["structured"]:
        return "structured" if counts["structured"] == counts["tables"] else "mixed"
    return "unstructured" if counts["tables"] else "no_tables"


def summary(row, raw, pdf_error=False):
    m = json.loads(raw)
    pid = row["paper_id"]
    require(m["bundle_version"] == 2 and m["source_sha256"] == row["sha256"]
            and m["source_name"] == pid + ".xml", f"{pid}: mismatched v2 source")
    pdf = m["pdf"]
    counts = {k: m["table_status"].get(k, 0) for k in KINDS}
    require(sum(counts.values()) == m["table_count"], f"{pid}: unknown table status")
    counts.update(tables=m["table_count"], raw_cells=m["raw_cells"], values=m["value_export"]["values"],
                  paragraphs=m["paragraph_count"], review_entries=m["review_entries"],
                  pdf_located=pdf["table_status"].get("located", 0) if pdf else 0)
    return dict(paper_id=pid, doi=row["doi"], source_sha256=row["sha256"], version="2",
                status=status(counts), **{k: str(v) for k, v in counts.items()},
                pdf_status=pdf["identity"]["status"] if pdf else ("error" if pdf_error else "absent"),
                manifest_sha256=digest(raw))


def ready():
    return all((REPO / p).is_file() for p in ("field_extract/xml_bundle.py",
               "field_extract/xml_pdf_locator.py", "field_extract/xml_file.py",
               "table_evidence/values.py", "table_evidence/text.py"))


def table_rows(rows, private):
    from field_extract.xml_bundle import build_bundle
    from field_extract.xml_file import article_doi

    output = private / "tables"
    require(not output.exists(), "Private tables directory exists, use a fresh copy of this attempt")
    for row in rows:
        pid = row["paper_id"]
        source = inside(private, pid + ".xml")
        doi, state = article_doi(source.read_bytes())
        if state in {"invalid", "conflict"} or (doi and xml.doi_value(doi) != row["returned_doi"]):
            raise ValueError(f"{pid}: conflicting XML article identifiers, quarantine and review")
    output.mkdir()
    results, errors = [], {}
    for row in rows:
        pid = row["paper_id"]
        source, pdf, dest = private / (pid + ".xml"), private / "pdf" / (pid + ".pdf"), output / pid
        try:
            if pdf.is_file():
                try:
                    build_bundle(source, dest, pdf=pdf)
                except Exception as exc:
                    errors[pid] = "PDF: " + repr(exc)
                    build_bundle(source, dest)
            else:
                build_bundle(source, dest)
        except Exception as exc:
            errors[pid] = "XML: " + repr(exc)
            results.append(dict.fromkeys(FIELDS, "") | dict(paper_id=pid, doi=row["doi"],
                           source_sha256=row["sha256"], version="2", status="failed"))
            continue
        results.append(summary(row, (dest / "manifest.json").read_bytes(), pid in errors))
    if errors:
        (output / "errors.json").write_text(json.dumps(errors, indent=2, ensure_ascii=False), encoding="utf8")
        print("检查私有目录 tables/errors.json，PDF 失败时已单独尝试 XML。")
    return results


def validate_tables(tables, original):
    valid = {r["paper_id"]: r for r in original if r["status"] in xml.SUCCESS}
    require(len(tables) == len(valid) and {r["paper_id"] for r in tables} == set(valid),
            "Expected one conversion row per delivered XML")
    for t in tables:
        pid = t["paper_id"]
        r = valid[pid]
        require(t["doi"] == r["doi"] and t["source_sha256"] == r["sha256"] and t["version"] == "2",
                f"{pid}: table receipt source mismatch")
        if t["status"] == "failed":
            require(not any(t[k] for k in COUNTS + ["pdf_status", "manifest_sha256"]), "Unexpected error details")
            continue
        require(all(re.fullmatch("0|[1-9][0-9]*", t[k]) for k in COUNTS)
                and re.fullmatch("[a-f0-9]{64}", t["manifest_sha256"]), f"{pid}: counts or SHA-256 invalid")
        c = {k: int(t[k]) for k in COUNTS}
        require(sum(c[k] for k in KINDS) == c["tables"] and status(c) == t["status"]
                and c["values"] <= c["raw_cells"] and (c["structured"] or not c["values"])
                and t["pdf_status"] in {"verified", "unverified", "absent", "error"}
                and c["pdf_located"] <= c["structured"] and (not c["pdf_located"] or t["pdf_status"] == "verified"),
                f"{pid}: inconsistent table totals or PDF status")


def safe_name(value):
    return (value and value not in {".", ".."} and value == value.strip()
            and value[0] not in "=+@-" and not re.search(r'[\\/:*?"<>|\x00-\x1f]', value))


def si_files(rows, batch, private=None):
    """Map archive paths to receipt rows. With inputs, fill/verify only successful digests."""
    tasks, files, seen = queue(batch), {}, set()
    require(rows, "Empty SI receipt")
    for r in rows:
        pid, ref, state = r["paper_id"], r["object_ref"], r["status"]
        require(pid in tasks and tasks[pid]["doi"] == r["doi"], "Wrong SI batch or DOI")
        require(r["route"] in {"elsevier_api", "publisher_public"} and
                all(not r[k] or re.fullmatch("[1-5][0-9]{2}", r[k]) for k in ("catalog_http", "object_http"))
                and (not ref or (safe_name(ref) and re.fullmatch(r"[\w.-]+", ref))), f"{pid}: route, HTTP or object ID")
        require(state in {"downloaded", "pilot_match", "no_research_si", "no_access", "retry", "needs_review", "local_only"},
                "Unknown SI status")
        key = (pid, ref, r["route"], r["filename"], state)
        require(key not in seen, f"{pid}: duplicate SI row")
        seen.add(key)
        if state not in {"downloaded", "pilot_match"}:
            require(not any(r[k] for k in SI[-3:]), f"{pid}: unexpected file details")
            if state == "no_research_si":
                require(r["catalog_http"].startswith("2") and batch != "SI-PILOT", f"{pid}: catalog not verified")
            continue
        filename = r["filename"]
        require((state == "pilot_match") == (batch == "SI-PILOT") and safe_name(filename)
                and r["object_http"].startswith("2"), f"{pid}: wrong success status, filename or object HTTP")
        if state == "pilot_match":
            require(filename in {"mmc1.xlsx", "1-s2.0-S0378429017312601-mmc1.xlsx"}, "Unexpected pilot name")
        duplicate = sum(x["paper_id"] == pid and x["filename"] == filename for x in rows) > 1
        require(not duplicate or ref, f"{pid}: supply distinct object IDs for identical filenames")
        name = f"{pid}/{ref}/{filename}" if duplicate else f"{pid}/{filename}"
        require(name not in files, f"{pid}: duplicate SI path")
        if private is not None:
            path = inside(private, name)
            data = path.read_bytes()
            require(data and not re.match(rb"(?i)\s*<(?:!doctype html|html|head|body)\b", data[:500]),
                    f"{pid}: HTML or empty file")
            for k, actual in (("bytes", str(len(data))), ("sha256", digest(data))):
                require(not r[k] or r[k] == actual, f"{pid}: wrong {k}")
                r[k] = actual
        require(re.fullmatch("[1-9][0-9]*", r["bytes"]) and re.fullmatch("[a-f0-9]{64}", r["sha256"]),
                f"{pid}: invalid SI file details")
        if state == "pilot_match":
            require((r["bytes"], r["sha256"]) == ("165872", PILOT_HASH), "Pilot mismatch, use needs_review")
        else:
            files[name] = r
    return files


def inside(directory, name):
    path = (directory / name).resolve()
    require(path.is_relative_to(directory.resolve()) and path.is_file(), f"Missing or external file: {name}")
    return path


def make(name, private):
    batch = attempt(name)
    receipt, second = paths(name)
    require(private.is_dir() and not receipt.exists(), "Missing input directory or existing receipt")
    if batch.startswith("SI"):
        rows = read_rows(private / "receipt.csv", SI)
        si_files(rows, batch, private)
        write_csv(receipt, SI, rows)
    else:
        require(not second.exists(), "Existing conversion receipt")
        for p in private.iterdir():
            if p.suffix.lower() == ".xml":
                inside(private, p.name)
        rows = xml.collect(private, queue(batch))
        originals = [r for r in rows if r["status"] in xml.SUCCESS]
        if originals and ready():
            tables = table_rows(originals, private)
            validate_tables(tables, rows)
            require(xml.collect(private, queue(batch)) == rows, "Source changed while converting")
            write_csv(second, FIELDS, tables)
        write_csv(receipt, xml.FIELDS, rows)


def convert(name, private):
    require(name.startswith("B") and ready(), "Requires B batch and XML v2 source files")
    receipt, second = paths(name)
    require(not second.exists(), "Conversion receipt already exists")
    rows = read_rows(receipt, xml.FIELDS)
    tasks = queue(attempt(name))
    xml.validate(rows, tasks)
    sources = {r["paper_id"]: r for r in rows if r["status"] in xml.SUCCESS}
    require(sources and xml.read_files(private, tasks) == sources, "Originals do not match the XML receipt")
    tables = table_rows(list(sources.values()), private)
    validate_tables(tables, rows)
    require(xml.read_files(private, tasks) == sources, "Originals changed while converting")
    write_csv(second, FIELDS, tables)


def check(name):
    batch = attempt(name)
    receipt, second = paths(name)
    tables, csvs = [], {receipt.name: receipt}
    if batch.startswith("SI"):
        rows = read_rows(receipt, SI)
        files = si_files(rows, batch)
    else:
        rows = read_rows(receipt, xml.FIELDS)
        xml.validate(rows, queue(batch))
        files = {r["paper_id"] + ".xml": r for r in rows if r["status"] in xml.SUCCESS}
        if second.exists():
            require(files, "Unexpected table receipt")
            tables = read_rows(second, FIELDS)
            csvs["tables/" + second.name] = second
            validate_tables(tables, rows)
        elif files:
            print("PENDING: 只有正文回执，尚未登记 v2 转换。请保留原件，补跑 convert。")
    print(name, len({r["paper_id"] for r in rows}), "篇，回执行数", dict(Counter(r["status"] for r in rows)))
    if tables:
        print("转换", dict(Counter(t["status"] for t in tables)), "结构化表",
              sum(int(t["structured"] or 0) for t in tables), "待核记录", sum(int(t["review_entries"] or 0) for t in tables))
    for path in csvs.values():
        print("CSV", path.relative_to(HERE).as_posix())
    return files, tables, csvs


def inventory(files, tables, csvs, include, tables_only=False):
    expected = set(csvs) if tables_only else set(files) | set(csvs)
    if include:
        for t in tables:
            if t["status"] != "failed":
                folder = "tables/" + t["paper_id"] + "/"
                expected.update(folder + item for item in OUTPUTS | {"manifest.json"})
                if t["pdf_status"] in {"verified", "unverified"}:
                    expected.add(folder + "pdf_locations.json")
    return expected


def verify(path, name, checked, include, tables_only=False):
    include = include or tables_only
    files, tables, csvs = checked
    require(files and (not include or tables), "No deliverables or invalid --include-tables")
    tasks = queue(attempt(name))
    with zipfile.ZipFile(path) as z:
        expected = inventory(files, tables, csvs, include, tables_only)
        # The original-only archive may predate a later, separate tables receipt.
        if not include and tables and "tables/" + name + ".csv" not in z.namelist():
            csvs = {name + ".csv": csvs[name + ".csv"]}
            expected = set(files) | set(csvs)
            print("旧正文包不含转换回执。转换补包需另验。")
        require(set(z.namelist()) == expected and len(z.namelist()) == len(expected), "ZIP file set mismatch")
        for arc, source in csvs.items():
            require(z.read(arc) == source.read_bytes(), f"Receipt differs: {arc}")
        for arc, row in files.items():
            if tables_only:
                continue
            data = z.read(arc)
            require(str(len(data)) == row["bytes"] and digest(data) == row["sha256"], f"Original changed: {arc}")
            if name.startswith("B"):
                require(xml.xml_bytes(data, tasks[row["paper_id"]]) == row, f"Wrong XML: {arc}")
        for t in (tables if include else []):
            if t["status"] == "failed":
                continue
            pid = t["paper_id"]
            folder = f"tables/{pid}/"
            raw = z.read(folder + "manifest.json")
            require(summary(files[pid + ".xml"], raw, t["pdf_status"] == "error") == t, f"{pid}: manifest mismatch")
            hashes = json.loads(raw)["output_sha256"]
            require({folder + k for k in hashes} == {k for k in expected if k.startswith(folder)} - {folder + "manifest.json"},
                    f"{pid}: wrong file list")
            for k, sha in hashes.items():
                require(digest(z.read(folder + k)) == sha, f"{pid}: changed {k}")
    detail = "转换补包，未复核原件" if tables_only else ("含转换目录" if include else "仅原件和回执")
    print("ZIP OK", path.name, path.stat().st_size, "bytes", detail)


def pack(name, private, checked, include, tables_only=False):
    include = include or tables_only
    files, tables, csvs = checked
    if not files:
        print("仅交回执，无需 ZIP。")
        return
    require(not include or tables, "--include-tables only applies to XML")
    dest = private / (name + ("-tables.zip" if tables_only else ".zip"))
    require(not dest.exists(), "ZIP already exists")
    with tempfile.TemporaryDirectory(dir=private) as temp:
        candidate = Path(temp) / dest.name
        with zipfile.ZipFile(candidate, "x", compression=zipfile.ZIP_DEFLATED) as z:
            for arc in sorted(inventory(files, tables, csvs, include, tables_only)):
                z.write(csvs[arc] if arc in csvs else inside(private, arc), arc)
        verify(candidate, name, checked, include, tables_only)
        # Publish without overwriting a concurrent delivery.
        with dest.open("xb") as out, candidate.open("rb") as stream:
            shutil.copyfileobj(stream, out)
    print(dest)


def run():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    todo_cli = sub.add_parser("todo", help="show IDs without local receipts, then check Issues and PRs")
    todo_cli.add_argument("batch")
    todo_cli.add_argument("--limit", type=int, default=50)
    sub.add_parser("doctor", help="check local XML v2 readiness")
    for cmd in ("make", "convert", "check", "pack"):
        p = sub.add_parser(cmd)
        p.add_argument("name", help="batch-date-attempt without extension")
        if cmd in {"check", "pack"}:
            mode = p.add_mutually_exclusive_group()
            mode.add_argument("--include-tables", action="store_true", help="originals with v2 files")
            mode.add_argument("--tables-only", action="store_true", help="supplemental v2 ZIP, no originals")
        if cmd == "check":
            p.add_argument("--zip", type=Path, help="check the exact ZIP without unpacking")
    a = cli.parse_args()
    if a.action == "doctor":
        if ready():
            from field_extract.xml_bundle import build_bundle
            print("XML v2 READY", build_bundle.__module__)
        else:
            print("XML v2 PENDING: 本副本缺少转换源码。可先试取和登记 XML、SI，保留原件。")
        return
    if a.action == "todo":
        return todo(a.batch, a.limit)
    attempt(a.name)
    private = (PRIVATE / a.name).resolve()
    require(not private.is_relative_to(REPO) and private.parent == PRIVATE.resolve(), "Keep inputs outside Git")
    if a.action == "make":
        make(a.name, private)
    if a.action == "convert":
        convert(a.name, private)
    checked = check(a.name)
    if a.action == "pack":
        pack(a.name, private, checked, a.include_tables, a.tables_only)
    elif a.action == "check":
        if a.zip:
            verify(a.zip, a.name, checked, a.include_tables, a.tables_only)
        else:
            require(not (a.include_tables or a.tables_only), "Specify --zip to check private files")
            print("仅完成公开 CSV 检查，尚未核验原件。")


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, ImportError, KeyError, csv.Error, xml.ET.ParseError, zipfile.BadZipFile) as e:
        sys.exit(str(e))
