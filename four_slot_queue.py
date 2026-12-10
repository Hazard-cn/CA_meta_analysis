"""Run fresh project bundles on four independent Mac paper slots; retain existing work."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from item_gate import load, save


RELEASE = Path(__file__).resolve().parent
LIMIT = 4


@contextmanager
def exclusive(path):
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def slot_lease(store):
    import fcntl
    while True:
        for idx in range(LIMIT):
            handle = (store / f"slot_{idx}.lock").open("a")
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                continue
            try:
                yield handle
            finally:
                handle.close()
            return
        time.sleep(0.2)


def plan(bundles, reviewed):
    work = {}
    skipped = []
    aliases = {}
    for bundle in bundles:
        protocol = load(bundle / "protocol.json")
        attempts = set()
        for filename in ("lane_progress.json", "item_progress.json"):
            progress = bundle / "state" / filename
            if progress.exists():
                for attempt in load(progress).get("attempts", []):
                    attempts.update(attempt.get("papers", []))
        for paper in protocol["papers"]:
            key = paper["pdf_sha256"]
            label = paper["paper_id"]
            if not re.fullmatch(r"A[0-9]{4}", label) or not re.fullmatch(r"[a-f0-9]{64}", key):
                raise ValueError("Invalid paper identifier or PDF digest")
            if aliases.setdefault(label, key) != key:
                raise ValueError(f"Conflicting PDFs registered under {label}")
            if label in attempts or (bundle / "state" / f"{label}_result.json").exists():
                skipped.append({"paper_id": label, "pdf_sha256": key, "state": "retain_existing_session", "bundle": str(bundle)})
                continue
            if key in reviewed or key in work:
                skipped.append({"paper_id": label, "pdf_sha256": key, "state": "already_recorded"})
                continue
            pdf = bundle / "inputs/pdfs" / (label + ".pdf")
            tables = bundle / "inputs/external_packages" / label
            if not (tables / "external_tables.json").is_file():
                raise ValueError(f"Missing upstream table package for {label}")
            if hashlib.sha256(pdf.read_bytes()).hexdigest() != key:
                raise ValueError(f"PDF identity mismatch for {label}")
            work[key] = (paper, dict(protocol, papers=[paper]), pdf, tables)
    return list(work.values()), skipped


def prepare(entry, template, store):
    paper, protocol, pdf, tables = entry
    key, label = paper["pdf_sha256"], paper["paper_id"]
    jobs = store / "papers"
    jobs.mkdir(parents=True, exist_ok=True)
    dest = jobs / key
    if dest.exists():
        prior, = load(dest / "protocol.json")["papers"]
        if prior["pdf_sha256"] != key:
            raise ValueError(f"Conflicting archived lane for {label}")
        return dest
    with tempfile.TemporaryDirectory(dir=jobs) as tmp:
        lane = Path(tmp) / "job"
        shutil.copytree(template, lane, ignore=shutil.ignore_patterns("__pycache__", ".git", "state", "telemetry", "runs", "inputs"))
        if not (lane / "item_worker.py").is_file():
            raise ValueError("Template lacks the calibrated single-paper worker")
        save(lane / "protocol.json", protocol)
        sources = lane / "inputs/pdfs"
        sources.mkdir(parents=True)
        shutil.copyfile(pdf, sources / pdf.name)
        shutil.copytree(tables, lane / "inputs/external_packages" / label)
        from caption_registry import source_registry
        save(lane / "state/items" / label / "caption_registry.json", source_registry(pdf))
        save(lane / "state/candidate_ready.json", {"source_archive": str(pdf), "paper_id": label})
        import sys
        sys.path.insert(0,str(template/"adapter"))
        from first_read import hints
        save(lane/"state/items"/label/"geometry_hints.json",hints(pdf))
        lane.rename(dest)
    return dest


def run_job(entry, template, store, python):
    lane = prepare(entry, template, store)
    with exclusive(lane / "queue.lock"):
        receipt = lane / "queue_result.json"
        if receipt.exists():
            return load(receipt)
        paper, = load(lane / "protocol.json")["papers"]
        first = lane / "queue_start.json"
        if not first.exists():
            save(first, {"epoch": time.time()})
        with slot_lease(store) as token, (lane / "queue.log").open("ab") as log:
            code = subprocess.run([python, str(lane / "item_worker.py")], cwd=lane, stdout=log, stderr=log,
                                  pass_fds=(token.fileno(),)).returncode
        state = lane / "state/item_progress.json"
        progress = load(state) if state.exists() else {}
        result = {"paper_id": paper["paper_id"], "pdf_sha256": paper["pdf_sha256"], "lane": str(lane),
                  "start": load(first)["epoch"], "end": time.time(), "returncode": code,
                  "state": progress.get("state", "worker_interrupted"), "progress": str(state)}
        final = lane/"state/items"/paper["paper_id"]/"source_stage"
        reference = final/"native_stage_reference.json"
        if reference.is_file():
            result.update(native_core_stage=load(reference).get("native_final_stage"),
                          source_inventory=str(final/"inventory.json"), effective_fields=str(final/"item_observations.csv"),
                          source_scope_status=progress.get("scope_status"))
        if code == 0 and progress.get("state") in ("complete", "complete_with_pending", "complete_with_source_limits", "closed_with_source_limits", "held"):
            save(receipt, result)
        return result


def run(config, bundles):
    store = Path(config["store"])
    with exclusive(Path(config["dispatch_lock"])):
        reviewed = {}
        for registry in config["prior_registries"]:
            path = Path(registry)
            if path.is_file():
                reviewed.update(load(path))
        for receipt in (store / "papers").glob("*/queue_result.json"):
            row = load(receipt)
            reviewed[row["pdf_sha256"]] = row
        work, skipped = plan(bundles, reviewed)
        def task(entry):
            return run_job(entry, Path(config["template"]), store, config["python"])
        with ThreadPoolExecutor(max_workers=LIMIT) as slots:
            results = list(slots.map(task, work))
        return {"capacity": LIMIT, "papers": results, "skipped": skipped}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundles", nargs="*", type=Path)
    parser.add_argument("--config", type=Path, default=RELEASE / "queue_config.json")
    args = parser.parse_args()
    if not args.bundles:
        print(json.dumps({"capacity": LIMIT, "work_unit": "one paper", "retry": "queued fields only"}))
    else:
        result = run(load(args.config), args.bundles)
        print(json.dumps(result, ensure_ascii=False))
        if any(p["returncode"] for p in result["papers"]):
            sys.exit(1)
