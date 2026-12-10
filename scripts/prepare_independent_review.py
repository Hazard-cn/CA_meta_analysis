"""Prepare a blind source-reading task and recompute two documented readings.

This workflow records provenance supplied by the actual readers. It verifies
identities, file hashes and numerical reproduction, never psychological
independence or source accuracy. Different labels from one execution fail.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import shutil
import tempfile

from digitize_xy_points import create_bundle, read_points, POINT_FIELDS, validate_bundle
from figure_delivery import atomic_json_new, safe_path
from path_safety import new_directory, check_output_location
from prepare_pdf import sha256

RECORD_FORMAT = "ca_independent_review_1"
PROVENANCE_FORMAT = "reader_provenance_v1"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _provenance(record_path, calibration_path, points_path, allowed_modes):
    obj = read_json(record_path)
    if obj.get("format") != PROVENANCE_FORMAT or obj.get("actor_type") not in {"human", "agent"}:
        raise ValueError("Actual reader provenance and actor type are required")
    for name in ("reader_id", "actor_id", "execution_id"):
        if not isinstance(obj.get(name), str) or not obj[name].strip():
            raise ValueError(f"Actual reader {name} is required")
    if obj.get("independence_mode") not in allowed_modes:
        raise ValueError("Independent blind reading or documented source rereview is required")
    if obj.get("source_rereview_complete") is not True:
        raise ValueError("Source image review has not been completed")
    if allowed_modes == {"independent_blind_read", "reused_verified_source_digitization"}:
        if obj.get("semantic_review_status") != "confirmed_against_source":
            raise ValueError("needs_semantic_adjudication: second reader must independently confirm source identity/legend/unit; discrepancies remain pending and must not be forced to match the template")
    cal = read_json(calibration_path)
    if (obj.get("source_pdf_sha256") != cal.get("source_pdf_sha256")
            or obj.get("calibration_sha256") != sha256(calibration_path)
            or obj.get("points_sha256") != sha256(points_path)):
        raise ValueError("Reader provenance does not match its PDF/calibration/points")
    if {r["reader_id"] for r in read_points(points_path).values()} != {obj["reader_id"]}:
        raise ValueError("Point reader labels differ from the actual reader record")
    evidence = obj.get("source_rereview_evidence")
    if not isinstance(evidence, dict):
        raise ValueError("Source review evidence file and hash required")
    path = safe_path(Path(record_path).parent, evidence.get("path"))
    if not path.is_file() or sha256(path) != evidence.get("sha256"):
        raise ValueError("Source review evidence missing or changed")
    if obj["independence_mode"] == "reused_verified_source_digitization":
        if not obj.get("source_generation_id") or len(obj.get("source_bundle_manifest_sha256", "")) != 64:
            raise ValueError("Reused readings require original generation and bundle hash")
    return obj, path


def _distinct(first, second):
    for key in ("reader_id", "actor_id", "execution_id"):
        if first[key].strip().casefold() == second[key].strip().casefold():
            raise ValueError(f"Independent review requires distinct actual {key}; renaming a repeated read is not permitted")


def prepare_review(first_bundle, source_pdf, first_reader_record, output_dir):
    first_bundle, source_pdf = Path(first_bundle), Path(source_pdf)
    issues = validate_bundle(first_bundle)
    if issues:
        raise ValueError("; ".join(issues))
    manifest = read_json(first_bundle / "bundle_manifest.json")
    if sha256(source_pdf) != manifest["source_pdf_sha256"]:
        raise ValueError("Source PDF differs from first reading")
    _provenance(first_reader_record, first_bundle / "calibration.json", first_bundle / "raw_points_first.csv",
                {"initial_source_read", "reused_verified_source_digitization"})
    out = new_directory(output_dir, inputs=[first_bundle, source_pdf.parent, Path(first_reader_record).parent])
    task = out / "reviewer_task"
    task.mkdir()
    shutil.copyfile(source_pdf, task / "source.pdf")
    cal = read_json(first_bundle / "calibration.json")
    # First-reader identity hypotheses are shared for matching, not endorsed.
    # Anchors and coordinates are omitted. A semantic disagreement must stop
    # pairing and be retained for adjudication, never coerced into agreement.
    for panel in cal["panels"]:
        panel["anchors"] = []
        panel.pop("reading_note", None)
        image = safe_path(first_bundle, panel["image"])
        target = safe_path(task, panel["image"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(image, target)
    atomic_json_new(task / "calibration_template.json", cal)
    atomic_json_new(task / "semantic_review_template.json", {
        "status": "pending", "note": "Template identities are first-reader hypotheses, not verified facts. Report any source disagreement; do not preserve a wrong legend or identity solely to satisfy equality checks.",
        "panels": [{"panel_id": panel["panel_id"], "legend_status": "pending", "context_identity_status": "pending",
                    "outcome_unit_status": "pending", "disagreements": []} for panel in cal["panels"]]})
    with (task / "points_template.csv").open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=POINT_FIELDS)
        writer.writeheader()
        for row in read_points(first_bundle / "raw_points_first.csv").values():
            writer.writerow({name: row[name] for name in ("point_id", "panel_id", "series_id", "context_id", "position_id")})
    task_prompt = """独立图形复读任务

本目录提供原PDF、原图、一读者提出的点位身份假设及空读点模板，不提供一读坐标。
身份、图例和单位模板都未经本次二读确认。必须独立核对；有分歧时保存真实纠正
及semantic_review_status=disagreement，停止自动合并，不得为了匹配而迁就一读。
由实际不同的读者/执行上下文独立查看源图，重新选择轴锚点和各点坐标，
逐面板核对图例、单位和误差定义。不可读取本目录外的一读结果，不可改名冒充第二读者。
保留真实未读、不可辨及单位未决状态，不补值。输出calibration.json、points.csv、
源图复核说明和reader_provenance.json；记录真实actor_id、execution_id及证据文件SHA256。
只有确认语义与原图一致时记录semantic_review_status=confirmed_against_source。
已核对源图的既有独立读点可复用，但须声明reused_verified_source_digitization、
原generation/清单SHA及本次源图再复核。软件复算通过仍不等于原文正确或可进入分析。
"""
    (task / "TASK.md").write_text(task_prompt, encoding="utf-8")
    obj = {"format": "ca_independent_review_task_1", "paper_id": manifest["paper_id"],
           "source_pdf_sha256": manifest["source_pdf_sha256"], "first_bundle": str(first_bundle.resolve()),
           "first_bundle_manifest_sha256": sha256(first_bundle / "bundle_manifest.json"),
           "first_reader_record": str(Path(first_reader_record).resolve()),
           "first_reader_record_sha256": sha256(first_reader_record),
           "status": "needs_independent_review", "identity_template_status": "first_reader_hypotheses_requiring_independent_check",
           "source_accuracy_verified": False, "analysis_ready": False,
           "task_files": [{"path": p.relative_to(out).as_posix(), "sha256": sha256(p)} for p in sorted(task.rglob("*")) if p.is_file()]}
    atomic_json_new(out / "review_task_manifest.json", obj)
    return obj


def accept_review(task_dir, second_calibration, second_points, second_reader_record, output_dir):
    task_dir = Path(task_dir)
    task = read_json(task_dir / "review_task_manifest.json")
    if task.get("format") != "ca_independent_review_task_1":
        raise ValueError("Invalid independent review task")
    # The blind input boundary is reviewer_task/, not the whole workflow
    # directory. A sibling second_read/ is permitted, but adding first-read
    # answers to the blind inputs invalidates the complete frozen inventory.
    blind_root = safe_path(task_dir, "reviewer_task")
    entries = task.get("task_files")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Blind source task inventory is missing")
    expected = {}
    for entry in entries:
        name = entry.get("path") if isinstance(entry, dict) else None
        path = safe_path(task_dir, name)
        if not path.resolve().is_relative_to(blind_root.resolve()):
            raise ValueError("Blind source inventory must contain only reviewer_task/ inputs")
        key = name.casefold()
        if key in expected:
            raise ValueError("Duplicate blind source task inventory member")
        expected[key] = entry
    required = {"reviewer_task/source.pdf", "reviewer_task/calibration_template.json",
                "reviewer_task/points_template.csv", "reviewer_task/semantic_review_template.json", "reviewer_task/task.md"}
    if not required <= set(expected):
        raise ValueError("Blind source task inventory lacks mandatory templates/source")
    actual = {}
    for path in sorted(blind_root.rglob("*")):
        name = path.relative_to(task_dir).as_posix()
        safe_path(task_dir, name)  # includes directories, symlinks and junctions
        if path.is_file():
            actual[name.casefold()] = path
    if set(actual) != set(expected):
        raise ValueError("Blind source task was modified: added or missing frozen input")
    for name, path in actual.items():
        if sha256(path) != expected[name].get("sha256"):
            raise ValueError("Blind source task was modified")
    for path in map(Path, (second_calibration, second_points, second_reader_record)):
        if path.resolve().is_relative_to(blind_root.resolve()):
            raise ValueError("Second-reader outputs must be outside frozen reviewer_task/ inputs")
    first_bundle = Path(task["first_bundle"])
    first_record = Path(task["first_reader_record"])
    if (sha256(first_bundle / "bundle_manifest.json") != task["first_bundle_manifest_sha256"]
            or sha256(first_record) != task["first_reader_record_sha256"] or validate_bundle(first_bundle)):
        raise ValueError("Frozen first reading or reader record changed")
    first, first_evidence = _provenance(first_record, first_bundle / "calibration.json", first_bundle / "raw_points_first.csv",
                                        {"initial_source_read", "reused_verified_source_digitization"})
    second, second_evidence = _provenance(second_reader_record, second_calibration, second_points,
                                         {"independent_blind_read", "reused_verified_source_digitization"})
    _distinct(first, second)
    if first["source_pdf_sha256"] != task["source_pdf_sha256"] or second["source_pdf_sha256"] != task["source_pdf_sha256"]:
        raise ValueError("Independent readings refer to different PDFs")
    protected = [task_dir, first_bundle, first_record.parent, first_evidence.parent,
                 Path(second_calibration).parent, Path(second_points).parent,
                 Path(second_reader_record).parent, second_evidence.parent]
    # Protect the image directories even when computational inputs and source
    # images are stored separately. check_output_location rejects overlap in
    # both directions, before any temporary staging directory is created.
    for calibration_path in (first_bundle / "calibration.json", Path(second_calibration)):
        for panel in read_json(calibration_path)["panels"]:
            protected.append(safe_path(calibration_path.parent, panel["image"]).parent)
    target = check_output_location(output_dir, inputs=protected)
    if target.exists():
        raise FileExistsError("Independent reviewed bundle must be a new directory")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".independent-review-", dir=target.parent) as temporary:
        staged = Path(temporary) / "bundle"
        create_bundle(first_bundle / "calibration.json", first_bundle / "raw_points_first.csv", staged,
                      second_points, second_calibration)
        provenance_dir = staged / "reader_provenance"
        provenance_dir.mkdir()
        for label, record, evidence in [("first", first, first_evidence), ("second", second, second_evidence)]:
            evidence_target = provenance_dir / (label + "_source_review" + evidence.suffix)
            shutil.copyfile(evidence, evidence_target)
            # Keep original calibration hash in the evidence record. Copied
            # inputs are byte-identical, including independent calibration.
            record = dict(record, source_rereview_evidence={"path": evidence_target.name, "sha256": sha256(evidence_target)})
            atomic_json_new(provenance_dir / (label + ".json"), record)
        manifest = read_json(staged / "bundle_manifest.json")
        obj = {"format": RECORD_FORMAT, "paper_id": task["paper_id"], "source_pdf_sha256": task["source_pdf_sha256"],
               "first_bundle_manifest_sha256": task["first_bundle_manifest_sha256"],
               "review_task_manifest_sha256": sha256(task_dir / "review_task_manifest.json"),
               "first_reader_record": "reader_provenance/first.json", "second_reader_record": "reader_provenance/second.json",
               "status": "independent_reading_recorded_source_review_required",
               "source_accuracy_verified": False, "analysis_ready": False,
               "note": "Actual reader provenance is recorded, not independently authenticated by software. Numerical reproduction does not establish source accuracy."}
        atomic_json_new(staged / "independent_review_record.json", obj)
        manifest["files"] = [{"path": p.relative_to(staged).as_posix(), "sha256": sha256(p)} for p in sorted(staged.rglob("*")) if p.is_file() and p.name != "bundle_manifest.json"]
        # This manifest is still private staging, not an existing frozen input.
        (staged / "bundle_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        issues = validate_bundle(staged)
        if issues:
            raise ValueError("; ".join(issues))
        validate_review_record(staged)
        staged.rename(target)
    return read_json(target / "digitization_summary.json")


def validate_review_record(bundle):
    bundle = Path(bundle)
    obj = read_json(bundle / "independent_review_record.json")
    manifest = read_json(bundle / "bundle_manifest.json")
    listed = {entry["path"]: entry["sha256"] for entry in manifest["files"]}
    for name in ("independent_review_record.json", obj.get("first_reader_record"), obj.get("second_reader_record")):
        path = safe_path(bundle, name)
        if not path.is_file() or listed.get(name) != sha256(path):
            raise ValueError("Independent reader records must be frozen in the bundle")
    if (obj.get("format") != RECORD_FORMAT or obj.get("paper_id") != manifest["paper_id"]
            or obj.get("source_pdf_sha256") != manifest["source_pdf_sha256"]
            or obj.get("source_accuracy_verified") is not False or obj.get("analysis_ready") is not False
            or obj.get("status") != "independent_reading_recorded_source_review_required"):
        raise ValueError("Invalid independent review record")
    first, _ = _provenance(safe_path(bundle, obj["first_reader_record"]), bundle / "calibration.json", bundle / "raw_points_first.csv",
                            {"initial_source_read", "reused_verified_source_digitization"})
    second, _ = _provenance(safe_path(bundle, obj["second_reader_record"]), bundle / "independent_calibration.json", bundle / "raw_points_independent.csv",
                             {"independent_blind_read", "reused_verified_source_digitization"})
    _distinct(first, second)
    return {"path": "independent_review_record.json", "sha256": sha256(bundle / "independent_review_record.json"),
            "first_actor_id": first["actor_id"], "second_actor_id": second["actor_id"], "status": obj["status"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--first-bundle", required=True)
    prepare.add_argument("--source-pdf", required=True)
    prepare.add_argument("--first-reader-record", required=True)
    prepare.add_argument("--output-dir", required=True)
    accept = commands.add_parser("accept")
    accept.add_argument("--task-dir", required=True)
    accept.add_argument("--second-calibration", required=True)
    accept.add_argument("--second-points", required=True)
    accept.add_argument("--second-reader-record", required=True)
    accept.add_argument("--output-dir", required=True)
    args = vars(parser.parse_args(argv))
    command = args.pop("command")
    result = prepare_review(**args) if command == "prepare" else accept_review(**args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
