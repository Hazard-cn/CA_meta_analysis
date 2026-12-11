"""Build and check a public batch receipt using only local files and Python 3.9+."""

import argparse
import csv
import hashlib
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from xml.etree import ElementTree as ET


HERE = Path(__file__).resolve().parent
FIELDS = ["paper_id", "doi", "status", "returned_doi", "bytes", "sha256"]
SUCCESS = {"structured_xml", "text_xml"}
OTHER = {"no_access", "no_xml", "retry", "needs_review", "local_only"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_rows(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        require(reader.fieldnames == fields, f"{path.name}: incorrect CSV header")
        rows = list(reader)
        require(all(None not in row and None not in row.values() for row in rows),
                f"{path.name}: incorrect column count")
        return rows


def doi_value(text):
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "",
                  (text or "").strip(), flags=re.I).strip().casefold()


def tag(node):
    return node.tag.rsplit("}", 1)[-1]


def is_notice(title):
    return re.match(r"^\s*(?:withdrawn|withdrawal|retracted|retraction|corrigendum|erratum|"
                    r"expression of concern)\b", title, re.I)


def xml_record(path, task):
    return xml_bytes(path.read_bytes(), task)


def xml_bytes(data, task):
    root = ET.fromstring(data)
    if tag(root) == "full-text-retrieval-response":
        core = root.findall("./{*}coredata")
        identifiers = [child.text for node in core for child in node if tag(child) == "doi"
                       or (tag(child) == "identifier" and (child.text or "").lower().startswith("doi:"))]
        titles = root.findall("./{*}coredata/{*}title")
        body = root.findall("./{*}originalText//{*}body")
        raw = root.findall("./{*}originalText//{*}rawtext")
    elif tag(root) == "article":
        require(root.get("article-type", "research-article") not in
                {"retraction", "correction", "expression-of-concern"}, "notice or correction")
        meta = "./{*}front/{*}article-meta/"
        identifiers = [e.text for e in root.findall(meta + "{*}article-id")
                       if e.get("pub-id-type", "").lower() == "doi"]
        titles = root.findall(meta + "{*}title-group/{*}article-title")
        body = root.findall("./{*}body")
        raw = []
    else:
        raise ValueError("unrecognized full-text XML format")
    allowed = {doi_value(task["doi"]), doi_value(task["alternate_doi"])} - {""}
    found = {doi_value(value) for value in identifiers if value and value.strip()}
    require(len(found) == 1 and found <= allowed, "article metadata DOI absent or mismatched")
    title = " ".join("".join(t.itertext()).strip() for t in titles).strip()
    require(title and not is_notice(title), "missing article title or publisher notice")
    paragraphs = (n for b in body for n in b.iter() if tag(n) in {"para", "p", "simple-para"})
    if any("".join(n.itertext()).strip() for n in paragraphs):
        status = "structured_xml"
    elif any("".join(n.itertext()).strip() for n in raw):
        status = "text_xml"
    else:
        raise ValueError("no recognized article body")
    return dict(zip(FIELDS, (task["paper_id"], task["doi"], status, found.pop(),
                             str(len(data)), hashlib.sha256(data).hexdigest())))


def tasks_for(receipt):
    match = re.fullmatch(r"(B\d{3})-(\d{4}-\d{2}-\d{2})-([0-9]{2})\.csv", receipt.name)
    require(match and match[3] != "00", "expected Bxxx-YYYY-MM-DD-01.csv")
    date.fromisoformat(match[2])
    with (HERE / "tasks.csv").open(encoding="utf-8-sig", newline="") as source:
        tasks = {r["paper_id"]: r for r in csv.DictReader(source) if r["batch"] == match[1]}
    require(tasks, "batch absent from tasks.csv")
    return tasks


def validate(rows, tasks):
    require(rows, "empty receipt")
    seen = set()
    for row in rows:
        pid, status = row["paper_id"], row["status"]
        require(pid in tasks and pid not in seen, f"{pid}: unknown, duplicate or outside batch")
        seen.add(pid)
        task = tasks[pid]
        require(row["doi"] == task["doi"], f"{pid}: queue DOI mismatch")
        if status in SUCCESS:
            allowed = {doi_value(task["doi"]), doi_value(task["alternate_doi"])} - {""}
            require(row["returned_doi"] in allowed and re.fullmatch("[1-9][0-9]*", row["bytes"])
                    and re.fullmatch("[0-9a-f]{64}", row["sha256"]), f"{pid}: invalid XML receipt")
        else:
            require(status in OTHER and not any(row[k] for k in FIELDS[3:]), f"{pid}: invalid outcome")


def read_files(directory, tasks):
    require(directory.is_dir(), "missing private XML directory")
    records = {}
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() != ".xml":
            continue
        pid = path.stem
        require(pid in tasks and path.name == pid + ".xml", f"{path.name}: unexpected XML filename")
        try:
            records[pid] = xml_record(path, tasks[pid])
        except (ValueError, ET.ParseError) as exc:
            raise ValueError(f"{pid}: {exc}") from exc
    return records


def collect(directory, tasks):
    records = read_files(directory, tasks)
    rows = list(records.values())
    outcomes = directory / "outcomes.csv"
    if outcomes.exists():
        for row in read_rows(outcomes, ["paper_id", "status"]):
            pid = row["paper_id"]
            require(pid in tasks and row["status"] in OTHER, f"{pid}: invalid outcome")
            rows.append(dict(zip(FIELDS, (pid, tasks[pid]["doi"], row["status"], "", "", ""))))
    validate(rows, tasks)
    return sorted(rows, key=lambda r: r["paper_id"])


def run():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="action", required=True)
    make = commands.add_parser("make", help="create a new receipt from a private batch directory")
    make.add_argument("directory", type=Path)
    make.add_argument("receipt", type=Path)
    check = commands.add_parser("check", help="check public rows, optionally against received XML")
    check.add_argument("receipt", type=Path)
    check.add_argument("--xml-dir", dest="directory", type=Path)
    args = cli.parse_args()
    tasks = tasks_for(args.receipt)
    if args.action == "make":
        rows = collect(args.directory, tasks)
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        with args.receipt.open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    else:
        rows = read_rows(args.receipt, FIELDS)
        validate(rows, tasks)
        if args.directory is not None:
            expected = {r["paper_id"]: r for r in rows if r["status"] in SUCCESS}
            actual = read_files(args.directory, tasks)
            require(actual == expected, "received XML set or content differs from receipt")
    print(f"OK {len(rows)}/{len(tasks)}", dict(sorted(Counter(r["status"] for r in rows).items())))


if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, csv.Error, ET.ParseError) as error:
        sys.exit(str(error))
