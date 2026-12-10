"""Screened-only handoff to the unchanged v3.1 extraction preparation entry."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from decisions import route
from screening_v2 import PACKAGE, read, write_new, csv_new, verify_run, latest, output_guard, completed_through_stage
from sources import sha256


def verify_release(release):
    release = Path(release).resolve()
    baseline = read(PACKAGE / "legacy_manifest.json")
    for rel, expected in baseline["files"].items():
        if sha256(release / rel) != expected:
            raise ValueError("原提取发行包发生变化，须明确新版本后重新冻结：" + rel)
    return release


def accepted_rows(folder, manifest):
    accepted, survey = [], []
    if completed_through_stage(folder, manifest) != 'full_text':
        return accepted, survey
    for row in manifest["papers"]:
        if row["duplicate_of"]:
            continue
        ta, ft = latest(folder, row["paper_id"], "title_abstract"), latest(folder, row["paper_id"], "full_text")
        if not ta or not ft or ta["status"] != "complete" or ft["status"] != "complete":
            continue
        state = route(ta["decision"], ft["decision"])
        if state == "retained_survey":
            survey.append(row)
        elif state.startswith("retained") and not row.get("metadata_error"):
            accepted.append(row)
    return accepted, survey


def prepare_extraction(run_dir, output_dir, summary_dir=None, release_override=None, runner=subprocess.run):
    folder = Path(run_dir).resolve()
    manifest = verify_run(folder)
    if completed_through_stage(folder, manifest) != 'full_text':
        raise ValueError('当前仅完成第一轮初筛，尚不能衔接数据提取')
    release = verify_release(release_override or manifest["config"]["extraction_release"])
    accepted, survey = accepted_rows(folder, manifest)
    output = output_guard(output_dir, [folder, manifest["source_root"], PACKAGE, release])
    if len(accepted) > 9999:
        raise ValueError("旧提取器每批仅支持A####编号，请拆成少于10000篇的独立批次")
    output.mkdir(parents=True, exist_ok=False)
    staging = output / "screened_pdf_copies"
    staging.mkdir()
    mapping = []
    for index, row in enumerate(accepted, 1):
        aid = f"A{index:04d}"
        dest = staging / (aid + ".pdf")
        shutil.copyfile(row["pdf_path"], dest)
        if sha256(dest) != row["pdf_sha256"]:
            raise ValueError("暂存副本指纹不一致")
        mapping.append({"extraction_paper_id": aid, "screening_paper_id": row["paper_id"],
                        "source_pdf_path": row["pdf_path"], "source_pdf_sha256": row["pdf_sha256"]})
    csv_new(output / "paper_id_mapping.csv", mapping, ["extraction_paper_id", "screening_paper_id", "source_pdf_path", "source_pdf_sha256"])
    write_new(output / "survey_retained.json", {"records": survey, "note": "本轮保留；不交给旧版干预试验专用提取器自动排除"})
    command = [sys.executable, "-B", str(release / "scripts/v3_pipeline.py"), "--pdf-dir", str(staging),
               "--output-dir", str(output / "extraction_prepared")]
    result = {"accepted_for_preparation": len(mapping), "survey_retained": len(survey),
              "extraction_model_executed": False, "source_accuracy_verified": False, "analysis_ready": False,
              "command": command if accepted else []}
    if accepted:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        env.pop("DEEPSEEK_API_KEY", None)
        executed = runner(command, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        with (output / "extraction_preparation.log").open("x", encoding="utf-8") as f:
            f.write(executed.stdout + "\n" + executed.stderr)
        result["returncode"] = executed.returncode
        write_new(output / "handoff.json", result)
        if executed.returncode:
            raise RuntimeError("原提取器准备失败；详情已保留，未调用提取模型")
    else:
        write_new(output / "handoff.json", result)
    verify_release(release)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    print(prepare_extraction(args.run_dir, args.output_dir))
