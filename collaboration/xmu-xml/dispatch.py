"""Read the XMU work queue. No token, private files, remote code or writes."""
import argparse
import base64
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from functools import lru_cache
from collections import Counter
from urllib.request import Request, urlopen

import handoff as h
import entitlement
from receipt import require

REPO = "Hazard-cn/CA_meta_analysis"
OWNER = "Hazard-cn"
CLAIM_POLL_SECONDS = 180
ROOT = "collaboration/xmu-xml/"
HEADER = "order issue worker batch first last action after".split()
SI_PROOF = "XMU AUTH-01 SI_OK 200 200 15443 4429838c71659e1e290872940d8122b3aa154625653cda89a19ac6b64a0bbfd9"


def series_gate(batch):
    if batch == "SI001":
        return "catalog:AUTH-01"
    prefix = "SI" if batch.startswith("SI") else "XML"
    return f"covered:{prefix}-{int(batch[-3:]):02}"


def orders():
    jobs, reserved = {}, set()
    for job in h.read_rows(h.HERE / "dispatch.csv", HEADER):
        key, batch, dep = job["order"], job["batch"], job["after"]
        require(re.fullmatch(r"(?:XML|SI)-[0-9]+|AUTH-01", key) and key not in jobs, "Invalid order")
        require(re.fullmatch("[1-9][0-9]*", job["issue"]) and re.fullmatch("[a-zA-Z0-9-]+", job["worker"]),
                f"{key}: invalid worker or issue")
        if key == "AUTH-01":
            require(batch == "AUTH" and not dep and job["action"] in {"entitlement", "hold"}
                    and job["first"] == "1" and int(job["last"]) == len(entitlement.DOIS), "Wrong AUTH scope")
            job["ids"] = list(entitlement.DOIS)
            jobs[key] = job
            continue
        require(re.fullmatch(r"B[0-9]{3}|SI[0-9]{3}|SI-PILOT", batch)
                and key.startswith("SI-") == batch.startswith("SI"), f"{key}: wrong batch")
        require(job["action"] in ({"probe", "hold"} if batch == "SI-PILOT" else {"resume", "collect", "series", "hold"}),
                f"{key}: invalid action")
        if dep.startswith(("covered:", "catalog:")) or job["action"] == "series":
            prev = dep.partition(":")[2]
            require(batch not in {"B001", "SI-PILOT"} and dep == series_gate(batch)
                    and job["action"] in {"series", "hold"} and prev in jobs
                    and jobs[prev]["worker"] == job["worker"], f"{key}: invalid series predecessor")
            seq = int(batch[-3:])
            prefix = "SI" if batch.startswith("SI") else "XML"
            expected_prev = ("AUTH" if batch == "SI001" else f"{batch[:-3]}{seq-1:03}")
            require(key == f"{prefix}-{seq+1:02}" and jobs[prev]["batch"] == expected_prev,
                    f"{key}: wrong series order")
        elif dep:
            require(dep in jobs and jobs[dep]["worker"] == job["worker"]
                    and jobs[dep]["batch"].startswith("B") and batch.startswith("B"), f"{key}: invalid dependency")
        queue = list(h.queue(batch))
        first, last = int(job["first"]), int(job["last"])
        require(1 <= first <= last <= len(queue), f"{key}: outside queue")
        if dep.startswith(("covered:", "catalog:")):
            require(first == 1 and last == len(queue), f"{key}: partial series order")
        job["ids"] = queue[first-1:last]
        scope = {(batch, pid) for pid in job["ids"]}
        require(not reserved.intersection(scope), f"{key}: overlapping orders")
        reserved.update(scope)
        jobs[key] = job
    return jobs


def verify(job, name):
    require(job["batch"] != "AUTH", "AUTH uses the redacted Issue report only")
    require(h.attempt(name) == job["batch"], "Wrong batch")
    _, _, csvs = h.check(name)
    path = csvs[name + ".csv"]
    rows = h.read_rows(path, h.SI if name.startswith("SI") else h.xml.FIELDS)
    ids = {row["paper_id"] for row in rows}
    require(ids <= set(job["ids"]), "Receipt outside order")
    print(job["order"], f"本次覆盖 {len(ids)}/{len(job['ids'])}，未覆盖的编号不得报为已完成。")
    if ids != set(job["ids"]):
        print("本次未覆盖", *sorted(set(job["ids"]) - ids))
    print("git add --", *(p.relative_to(h.HERE).as_posix() for p in csvs.values()))


def github(path):
    request = Request(f"https://api.github.com/repos/{REPO}/{path}",
                      headers={"Accept": "application/vnd.github+json", "User-Agent": "xmu-read-only"})
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def gh_cli(path):
    """Optional authenticated read for long queues. No secrets on the command line."""
    data = subprocess.check_output(["gh", "api", "--hostname", "github.com", "--method", "GET",
                                    f"repos/{REPO}/{path}"], timeout=40)
    return json.loads(data)


def pages(path):
    for n in range(1, 31):
        page = github(f"{path}{'&' if '?' in path else '?'}per_page=100&page={n}")
        require(isinstance(page, list), "Unexpected GitHub response")
        yield from page
        if len(page) < 100:
            return
    raise ValueError("Too many pages to make an automatic decision")


@lru_cache(maxsize=256)
def receipt_blob(sha):
    """Only immutable receipt blobs can be reused across checks."""
    return github("git/blobs/" + sha)


def pr_rows(file, header):
    sha = file["sha"]
    require(re.fullmatch("[a-f0-9]{40}", sha), "Invalid blob id")
    obj = receipt_blob(sha)
    require(obj["encoding"] == "base64" and obj["size"] <= 2_000_000, "Unexpected receipt size or encoding")
    text = base64.b64decode(obj["content"]).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    require(reader.fieldnames == header, "Wrong PR receipt header")
    rows = list(reader)
    require(all(None not in r and None not in r.values() for r in rows), "Malformed PR receipt")
    return rows


def receipts(batch, pulls, merged):
    """Validate public data only. Never check out a PR or import its code."""
    si = batch.startswith("SI")
    prefix = ROOT + ("si/" if si else "") + "results/"
    records = {}
    folder = h.HERE / ("si/results" if si else "results")
    fields = h.SI if si else h.xml.FIELDS
    for path in folder.glob(batch + "-*.csv"):
        second = h.paths(path.stem)[1]
        raw = path.read_bytes()
        sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
        number = merged.get((prefix + path.name, sha), 0)
        records[path.name] = (number, h.read_rows(path, fields),
                              h.read_rows(second, h.FIELDS) if second.exists() and not si else [])
    for number, files in pulls.items():
        for filename, file in files.items():
            if not filename.startswith(prefix + batch + "-") or not filename.endswith(".csv"):
                continue
            name = filename[len(prefix):]
            require(file["status"] == "added" and name not in records, "Conflicting public receipts")
            second = files.get(ROOT + "tables/results/" + name)
            records[name] = (number, pr_rows(file, fields), pr_rows(second, h.FIELDS) if second and not si else [])
    for name, (number, rows, tables) in records.items():
        require(h.attempt(name[:-4]) == batch, "Invalid receipt batch")
        if si:
            h.si_files(rows, batch)
        else:
            h.xml.validate(rows, h.queue(batch))
            if tables:
                h.validate_tables(tables, rows)
    return records


def markers(job, comments):
    """Ignore all free text. A worker reports state, only the owner can acknowledge delivery."""
    status, pr, accepted, claim = "", None, False, None
    for comment in comments:
        first = (comment.get("body") or "").partition("\n")[0].strip()
        if job["batch"] == "AUTH":
            if comment["user"]["login"] == job["worker"] and entitlement.valid_report(comment.get("body") or ""):
                return "REPORTED", None, False, claim
            if first not in {"XMU AUTH-01 START", "XMU AUTH-01 BLOCKED"}:
                continue
        match = re.fullmatch(r"XMU " + re.escape(job["order"]) +
                             r" (?:(START|BLOCKED)|(SENT|CHECKED|ACCEPTED) #([1-9][0-9]*))", first)
        if not match:
            continue
        user = comment["user"]["login"]
        action, number = match[1] or match[2], int(match[3]) if match[3] else None
        if action == "ACCEPTED":
            if user == OWNER and number == pr:
                accepted = True
        elif user == job["worker"] and not accepted:
            if action == "START":
                if status:
                    continue
                claim = comment["id"]
            status, pr = action, number
    return status, pr, accepted, claim


def decide(job, progress, records, passed, is_open, authors):
    status, pr, accepted, _ = progress
    scope = set(job["ids"])
    seen, submitted, reviewed, counts, prs = set(), set(), set(), Counter(), set()
    worker_covered = set()
    for number, rows, tables in records.values():
        selected = [r for r in rows if r["paper_id"] in scope]
        if not selected:
            continue
        counts.update(r["status"] for r in selected)
        ids = {r["paper_id"] for r in selected}
        seen.update(ids)
        if number:
            prs.add(number)
        # Prior partial receipts in main are authoritative for skipping completed IDs.
        if number == 0 or authors.get(number) == job["worker"]:
            worker_covered.update(ids)
        if number == pr:
            submitted.update(ids)
            reviewed.update(r["paper_id"] for r in tables if r["paper_id"] in ids
                            and int(r["structured"] or 0) and int(r["values"] or 0))
    worker_pr = pr in prs and authors.get(pr) == job["worker"]
    waiting = job["after"] and job["after"] not in passed
    if status == "CHECKED" and worker_pr and reviewed and submitted == scope and not waiting and job["action"] != "hold":
        passed.add(job["order"])
    if (status == "SENT" or job["order"] in passed) and worker_pr and worker_covered == scope and not waiting and job["action"] != "hold":
        passed.add("covered:" + job["order"])
    if status in {"CHECKED", "SENT"}:
        if not worker_pr or not seen or (status == "CHECKED" and job["order"] not in passed):
            state = "REVIEW"
        else:
            state = "ACCEPTED" if accepted else status
    elif not is_open or job["action"] == "hold":
        state = "HOLD"
    elif waiting:
        state = "WAIT"
    elif status:
        state = status
    elif seen:
        state = "REVIEW"
    else:
        state = "READY"
    return state, len(seen), dict(counts), sorted(prs | ({pr} if pr else set()))


def execution_options(job, state):
    """Expose targets to the local runner without changing claim or receipt state."""
    if job["action"] != "series" or state not in {"READY", "START", "SENT", "CHECKED", "ACCEPTED"}:
        return {}
    polling = {"claim_poll_seconds": CLAIM_POLL_SECONDS, "check_after_receipt": True} if state in {"READY", "START"} else {}
    if job["issue"] == "6" and job["batch"].startswith("B") and polling:
        return {**polling, "target_download_workers": 8, "shared_min_interval_seconds": 0.505}
    if job["issue"] == "7" and job["batch"].startswith("SI"):
        return {**polling, "public_si_search": ["article_page", "author_page", "external_database"]}
    return {}


def board(jobs):
    opened = {i["number"]: i for i in pages("issues?state=open")}
    pulls = {n: {f["filename"]: f for f in pages(f"pulls/{n}/files")}
             for n, item in opened.items() if "pull_request" in item}
    authors = {}
    for n in pulls:
        pull = github(f"pulls/{n}")
        if pull["base"]["ref"] == "main" and not pull["draft"]:
            authors[n] = pull["user"]["login"]
    threads, data, passed, merged = {}, {}, set(), {}
    progress_by_key = {}
    for key, job in jobs.items():
        n, batch = int(job["issue"]), job["batch"]
        expected = ("[XMU SI] " if batch.startswith("SI") else "[XMU XML] ") + batch
        if job["after"].startswith(("covered:", "catalog:")):
            expected = "[XMU SI] SI001-SI034" if batch.startswith("SI") else "[XMU XML] B002-B038"
        if batch == "AUTH":
            expected = "[XMU AUTH] AUTH-01"
        if n not in threads:
            issue = opened.get(n) or github(f"issues/{n}")
            require("pull_request" not in issue and issue["title"] == expected, f"Check issue #{n}")
            threads[n] = (expected, list(pages(f"issues/{n}/comments")) if issue["comments"] else [])
        require(threads[n][0] == expected, f"Wrong batch for #{n}")
        if batch == "AUTH" and job["action"] != "hold" and any(
                c["user"]["login"] == job["worker"] and (c.get("body") or "").strip() == SI_PROOF
                for c in threads[n][1]):
            passed.add("catalog:" + key)
        progress = progress_by_key[key] = markers(job, threads[n][1])
        pr = progress[1]
        if pr and pr not in pulls and pr not in authors:
            pull = github(f"pulls/{pr}")
            if pull["merged_at"] and pull["base"]["ref"] == "main" and pull["user"]["login"] == job["worker"]:
                authors[pr] = job["worker"]
                for f in pages(f"pulls/{pr}/files"):
                    if f["status"] == "added":
                        merged[f["filename"], f["sha"]] = pr
    for key, job in jobs.items():
        n, batch = int(job["issue"]), job["batch"]
        progress = progress_by_key[key]
        if batch not in data:
            data[batch] = {} if batch == "AUTH" else receipts(batch, pulls, merged)
        single = ("[XMU SI] " if batch.startswith("SI") else "[XMU XML] ") + batch
        unique = not any(i != n and i not in pulls and obj["title"] in {threads[n][0], single}
                         for i, obj in opened.items())
        state, seen, counts, numbers = decide(job, progress, data[batch], passed, n in opened and unique, authors)
        if batch == "AUTH" and progress[0] == "REPORTED":
            state, seen = "REPORTED", len(job["ids"])
        yield {"order": key, "worker": job["worker"], "issue": n, "batch": batch,
               "range": f"{job['first']}-{job['last']}", "action": job["action"], "after": job["after"],
               "state": state, "claim": progress[3], "covered": seen, "total": len(job["ids"]),
               "receipts": counts, "pr": numbers, **execution_options(job, state)}


def current():
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=h.REPO, text=True).strip()
    require(not git("status", "--porcelain", "--", ROOT), "请保留本地工作，改用干净副本查看。")
    require(git("rev-parse", "HEAD") == github("git/ref/heads/main")["object"]["sha"],
            "请先同步官方仓库 main，不能用旧版本分配任务。")


def watch(jobs):
    """Emit complete snapshots for the local runner. Never claim or start a job."""
    while True:
        started = time.monotonic()
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        current()
        rows = [r for r in board(jobs) if r["issue"] in (6, 7) and r["action"] == "series"]
        ready = [r for r in rows if r["state"] == "READY"]
        active = [r for r in rows if r["state"] == "START"]
        partial = [r for r in rows if r["state"] == "SENT" and r["covered"] < r["total"]]
        stopped = [r for r in rows if r["state"] in {"HOLD", "BLOCKED", "REVIEW"}]
        print(json.dumps({"checked_at_utc": checked_at, "claim_poll_seconds": CLAIM_POLL_SECONDS,
                          "ready": ready, "active": active, "partial": partial, "stopped": stopped},
                         ensure_ascii=False), flush=True)
        if not (ready or active or partial):
            return
        # Count the check itself in the interval. Never overlap or queue missed ticks.
        time.sleep(max(0, CLAIM_POLL_SECONDS - (time.monotonic() - started)))


def run():
    global github
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gh", action="store_true", help="Read the public repo via the signed-in GitHub CLI")
    parser.add_argument("--all", action="store_true", help="Include all waiting batches")
    parser.add_argument("--watch", action="store_true", help="Print a read-only XML/SI snapshot every 180 seconds")
    sub = parser.add_subparsers(dest="command")
    check = sub.add_parser("check", help="Check a local attempt against its assigned range offline")
    check.add_argument("order")
    check.add_argument("attempt")
    args = parser.parse_args()
    if args.watch and (args.command or args.all):
        parser.error("--watch cannot be combined with check or --all")
    jobs = orders()
    if args.command == "check":
        verify(jobs[args.order], args.attempt)
        return
    if args.gh:
        github = gh_cli
    if args.watch:
        watch(jobs)
        return
    current()
    rows = list(board(jobs))
    for row in rows:
        if row["state"] == "WAIT" and not args.all and row["batch"] not in {"B001", "B002", "SI001"}:
            continue
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    try:
        run()
    except (KeyError, TypeError, ValueError, OSError, csv.Error, subprocess.SubprocessError) as exc:
        sys.exit(f"STOP 请核对 main、Issue 和 PR，勿重复接单。{exc}")
