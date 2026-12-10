"""CA screening v2.3.2: RR crop scope and abstract outcome deferral."""
from __future__ import annotations

import argparse
import base64
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import csv
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
import shutil

from credentials import redact
from decisions import validate_decision, route
from expansion import expansion_annotation, FIELDS as EXPANSION_FIELDS, RULE_VERSION
from reasons import stage_instruction
from deepseek_client import DeepSeekClient, ProviderError
from sources import (inventory, sample_rows, metadata, fulltext, audit_packet,
                     request_content, sha256, check_metadata_quality)

PACKAGE = Path(__file__).resolve().parent


def utc():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def csv_new(path, rows, fields):
    with Path(path).open("x", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def output_guard(output, inputs):
    output = Path(output).resolve()
    for source in inputs:
        source = Path(source).resolve()
        if output == source or source in output.parents or output in source.parents:
            raise ValueError("输出路径与来源/脚本重叠")
    parts = [x.casefold() for x in output.parts]
    if any((a, b) in {("materials", "user_provided"), ("data", "raw")} for a, b in zip(parts, parts[1:])):
        raise ValueError("禁止向原始来源目录写入")
    return output


def package_hashes():
    paths = [*PACKAGE.glob("*.py"), PACKAGE / "config.json", PACKAGE / "prompts/screening.md",
             PACKAGE / "legacy_manifest.json", PACKAGE / "frozen_analysis_scope.json", PACKAGE / "frozen_crop_scope.json"]
    return {p.relative_to(PACKAGE).as_posix(): sha256(p) for p in paths}


def prepare(pdf_dir, output_dir, sample_size=100, seed=20261109):
    config = read(PACKAGE / "config.json")
    output = output_guard(output_dir, [pdf_dir, PACKAGE, config["extraction_release"]])
    rows = inventory(pdf_dir)
    selected, quotas = sample_rows(rows, sample_size or len(rows), seed)
    output.mkdir(parents=True, exist_ok=False)
    csv_new(output / "inventory.csv", rows, ["paper_id", "relative_path", "stratum", "bytes", "pdf_path"])
    originals = {}
    for index, row in enumerate(selected, 1):
        row["pdf_sha256"] = sha256(row["pdf_path"])
        row["duplicate_of"] = originals.get(row["pdf_sha256"], "")
        originals.setdefault(row["pdf_sha256"], row["paper_id"])
        folder = output / "papers" / row["paper_id"]
        try:
            packet = metadata(row)
            row["metadata_error"] = ""
        except Exception as exc:
            packet = {"paper_id": row["paper_id"], "stage": "title_abstract", "sources": [],
                      "complete": False, "limitations": [type(exc).__name__], "images": []}
            row["metadata_error"] = type(exc).__name__
        row["title"] = next((x["text"] for x in packet["sources"] if x["source_id"] == "title"), "")
        write_new(folder / "metadata.json", packet)
        row["metadata_sha256"] = sha256(folder / "metadata.json")
        if index % 10 == 0:
            print(f"prepared {index}/{len(selected)}", flush=True)
    manifest = {"format": "ca_screening_run_v2", "created_utc": utc(), "config": config,
                "source_root": str(Path(pdf_dir).resolve()), "library_pdf_count": len(rows),
                "sampling": {"method": "proportional_stratified_without_replacement", "seed": seed,
                             "strata_population": dict(Counter(r["stratum"] for r in rows)), "strata_sample": quotas},
                "sample_size": len(selected), "sample_unique_sha256": len(originals), "papers": selected,
                "package_sha256": package_hashes(), "source_accuracy_verified": False, "analysis_ready": False}
    write_new(output / "run_manifest.json", manifest)
    csv_new(output / "sample.csv", selected, ["paper_id", "relative_path", "stratum", "bytes", "pdf_path",
            "pdf_sha256", "duplicate_of", "title", "metadata_error"])
    return output


def verify_run(folder):
    manifest = read(folder / "run_manifest.json")
    if manifest.get("format") != "ca_screening_run_v2":
        raise ValueError("不是 v2 筛选运行目录")
    if package_hashes() != manifest["package_sha256"]:
        raise ValueError("脚本或规则已变化；请新建运行目录，不能混用版本续跑")
    for row in manifest["papers"]:
        if sha256(row["pdf_path"]) != row["pdf_sha256"]:
            raise ValueError("来源 PDF 已变化：" + row["paper_id"])
        if sha256(folder / "papers" / row["paper_id"] / "metadata.json") != row["metadata_sha256"]:
            raise ValueError("冻结的题摘要材料已变化：" + row["paper_id"])
    return manifest


def prepare_same_sample(baseline_dir, output_dir, effort=None, cache_partition=None):
    """Keep PDF identities; rebuild bounded abstracts without reusing old decisions."""
    baseline_dir = Path(baseline_dir).resolve()
    old = read(baseline_dir / 'run_manifest.json')
    config = read(PACKAGE / 'config.json')
    if effort is not None:
        if effort not in {'high', 'max'}:
            raise ValueError('effort must be high or max')
        config['provider']['reasoning_effort'] = effort
        config['provider']['documented_effective_effort'] = effort
    if cache_partition:
        config['provider']['cache_partition'] = cache_partition
    output = output_guard(output_dir, [baseline_dir, old['source_root'], PACKAGE, config['extraction_release']])
    for row in old['papers']:
        if sha256(row['pdf_path']) != row['pdf_sha256']:
            raise ValueError('基线PDF已变化：' + row['paper_id'])
        if sha256(baseline_dir / 'papers' / row['paper_id'] / 'metadata.json') != row['metadata_sha256']:
            raise ValueError('基线题摘要已变化')
    output.mkdir(parents=True, exist_ok=False)
    selected = []
    for original in old['papers']:
        row = dict(original)
        try:
            packet = metadata(row)
            row['metadata_error'] = ''
        except Exception as exc:
            packet = {'paper_id': row['paper_id'], 'stage': 'title_abstract', 'sources': [],
                      'complete': False, 'limitations': [type(exc).__name__], 'images': []}
            row['metadata_error'] = type(exc).__name__
        row['title'] = next((x['text'] for x in packet['sources'] if x['source_id'] == 'title'), '')
        dest = output / 'papers' / row['paper_id'] / 'metadata.json'
        write_new(dest, packet)
        row['metadata_sha256'] = sha256(dest)
        selected.append(row)
    manifest = {**old, 'created_utc': utc(), 'config': config, 'papers': selected,
                'package_sha256': package_hashes(), 'baseline_run': str(baseline_dir),
                'baseline_manifest_sha256': sha256(baseline_dir / 'run_manifest.json'),
                'comparison_design': 'identical_PDFs; v2.3_layout_metadata_rebuilt; no_prior_decisions_reused'}
    write_new(output / 'run_manifest.json', manifest)
    shutil.copyfile(baseline_dir / 'inventory.csv', output / 'inventory.csv')
    csv_new(output / 'sample.csv', selected, ['paper_id', 'relative_path', 'stratum', 'bytes', 'pdf_path',
            'pdf_sha256', 'duplicate_of', 'title', 'metadata_error'])
    return output


def latest(folder, paper_id, stage):
    attempts = sorted((folder / "papers" / paper_id / stage).glob("attempt_*"))
    if not attempts:
        return None
    path = attempts[-1] / "result.json"
    return read(path) if path.is_file() else {"status": "interrupted_unknown_usage", "attempt": str(attempts[-1])}


def one_stage(folder, row, packet, client, system, retry_failed=False):
    stage, pid = packet["stage"], row["paper_id"]
    previous = latest(folder, pid, stage)
    if previous and (previous["status"] == "complete" or not retry_failed):
        return previous
    root = folder / "papers" / pid / stage
    attempt = root / f"attempt_{len(list(root.glob('attempt_*'))) + 1:03d}"
    attempt.mkdir(parents=True, exist_ok=False)
    for im in packet['images']:
        image_path = attempt / im['relative_path']
        image_path.parent.mkdir(parents=True, exist_ok=True)
        with image_path.open('xb') as f:
            f.write(base64.b64decode(im['data_url'].split(',', 1)[1]))
    write_new(attempt / "source_packet.json", audit_packet(packet))
    write_new(attempt / "started.json", {"started_utc": utc(), "paper_id": pid, "stage": stage,
              "pdf_sha256": row["pdf_sha256"], "source_packet_sha256": sha256(attempt / "source_packet.json")})
    audit = {}
    try:
        if not packet["sources"] and not packet["images"]:
            result = {"status": "complete", "decision": {"paper_id": pid, "stage": stage,
                "decision": "uncertain", "primary_reason": "", "study_type": "unclear",
                "rationale": "来源不可读取，保留待处理", "evidence": [], "uncertainties": packet["limitations"],
                "automatic_flags": ["source_unavailable"], "source_accuracy_verified": False, "analysis_ready": False},
                "audit": {"model_calls": 0, "usage_available": True}, "completed_utc": utc()}
        else:
            raw, audit = client.complete(system, request_content(packet))
            write_new(attempt / "model_content.json", {"content": redact(raw)})
            decision = validate_decision(raw, packet)
            result = {"status": "complete", "decision": decision, "audit": audit, "completed_utc": utc()}
        if result['status'] == 'complete':
            initial = latest(folder, pid, 'title_abstract') if stage == 'full_text' else None
            td = initial.get('decision') if initial and initial.get('status') == 'complete' else None
            result['decision'].update(expansion_annotation(result['decision']) if stage == 'title_abstract'
                                      else expansion_annotation(td, result['decision']))
    except Exception as exc:
        result = {"status": "error", "error": redact(str(exc)),
                  "audit": getattr(exc, "audit", audit), "completed_utc": utc()}
    write_new(attempt / "result.json", result)
    return result


def stage_wave(folder, rows_packets, client, system, workers, retry_failed):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(one_stage, folder, row, packet, client, system, retry_failed): row["paper_id"]
                   for row, packet in rows_packets}
        for index, future in enumerate(as_completed(futures), 1):
            value = future.result()
            label = value.get("decision", {}).get("decision", value["status"])
            print(f"{index}/{len(futures)} {futures[future]} {label}", flush=True)


def run(folder, workers=12, retry_failed=False, client=None, through_stage=None):
    folder = Path(folder).resolve()
    manifest = verify_run(folder)
    config = manifest["config"]
    through_stage = through_stage or config.get('default_through_stage', 'full_text')
    if through_stage not in {'title_abstract', 'full_text'}:
        raise ValueError('未知筛选终点')
    client = client or DeepSeekClient(config)
    system = (PACKAGE / "prompts/screening.md").read_text(encoding="utf-8")
    system += "\n冻结的目标范围配置：\n" + (PACKAGE / "frozen_analysis_scope.json").read_text(encoding="utf-8")
    system += "\n冻结的RR作物范围配置：\n" + (PACKAGE / "frozen_crop_scope.json").read_text(encoding="utf-8")
    # Exclusive run lock prevents double billing by simultaneous resume commands.
    lock = folder / "running.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    start = time.monotonic()
    started = utc()
    try:
        unique = [r for r in manifest["papers"] if not r["duplicate_of"]]
        ta_packets = {r['paper_id']: read(folder / 'papers' / r['paper_id'] / 'metadata.json') for r in unique}
        # These are real first-round requests, counted once, never dummy cache calls.
        warmup = [r for r in unique if latest(folder, r['paper_id'], 'title_abstract') is None]
        warmup = warmup[:config.get('scheduler', {}).get('prefix_warmup_real_requests', 2)]
        if warmup:
            print(f"prefix warmup: {len(warmup)} real initial requests", flush=True)
            stage_wave(folder, [(r, ta_packets[r['paper_id']]) for r in warmup], client,
                       system, min(workers, len(warmup)), retry_failed)

        def process_paper(row):
            ta = one_stage(folder, row, ta_packets[row['paper_id']], client, system, retry_failed)
            if ta['status'] != 'complete' or ta['decision']['decision'] == 'exclude' or through_stage == 'title_abstract':
                return ta
            prior = latest(folder, row['paper_id'], 'full_text')
            if prior and (prior['status'] == 'complete' or not retry_failed):
                return prior
            try:
                packet = fulltext(row, config)
            except Exception as exc:
                packet = {'paper_id': row['paper_id'], 'stage': 'full_text', 'complete': False,
                          'sources': [], 'images': [], 'limitations': [type(exc).__name__]}
            return one_stage(folder, row, packet, client, system, retry_failed)

        print(f"pipeline: {len(unique)} papers; workers={workers}", flush=True)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(process_paper, row): row['paper_id'] for row in unique}
            for index, future in enumerate(as_completed(futures), 1):
                value = future.result()
                print(f"{index}/{len(futures)} {futures[future]} "
                      f"{value.get('decision', {}).get('decision', value['status'])}", flush=True)
        verify_run(folder)
        session_dir = folder / "sessions" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        write_new(session_dir / "session.json", {"started_utc": started, "finished_utc": utc(),
                  "wall_seconds": round(time.monotonic() - start, 3), "workers": workers,
                  "through_stage": through_stage, "scheduler": "per_paper_pipeline",
                  "warmup_real_requests": len(warmup)})
        return summarize(folder, through_stage)
    finally:
        lock.unlink(missing_ok=True)


def completed_through_stage(folder, manifest=None):
    manifest = manifest or read(Path(folder) / 'run_manifest.json')
    sessions = sorted((Path(folder) / 'sessions').glob('*/session.json'))
    return (read(sessions[-1]).get('through_stage', 'full_text') if sessions
            else manifest['config'].get('default_through_stage', 'full_text'))


def summarize(folder, through_stage=None):
    folder = Path(folder)
    manifest = read(folder / "run_manifest.json")
    through_stage = through_stage or completed_through_stage(folder, manifest)
    records, usage_records = [], []
    for row in manifest["papers"]:
        ta = latest(folder, row["paper_id"], "title_abstract")
        ft = latest(folder, row["paper_id"], "full_text") if through_stage == 'full_text' else None
        td = ta.get("decision") if ta else None
        fd = ft.get("decision") if ft else None
        state = "duplicate_pdf_in_sample" if row["duplicate_of"] else route(td, fd, through_stage)
        if not row["duplicate_of"] and ((ta and ta["status"] != "complete") or (ft and ft["status"] != "complete")):
            state = "pending_retry"
        decision = fd or td or {}
        initial = ('duplicate' if row['duplicate_of'] else 'pending' if not td or ta['status'] != 'complete'
                   else 'exclude' if td['decision'] == 'exclude' else 'retain')
        initial_label = ('排除' if initial == 'exclude' else '暂时保留' if initial == 'retain' and td['decision'] == 'uncertain'
                         else '候选保留' if initial == 'retain' else '重复PDF' if initial == 'duplicate' else '待运行或重试')
        expansion = (expansion_annotation(td, fd) if state.startswith('excluded_')
                     else expansion_annotation())
        records.append({**row, "title_abstract_decision": td.get("decision", "") if td else "",
            "title_abstract_primary_reason": td.get("primary_reason", "") if td else "",
            "full_text_decision": fd.get("decision", "") if fd else "",
            "full_text_primary_reason": fd.get("primary_reason", "") if fd else "",
            "study_type": decision.get("study_type", "unclear"), "screening_status": state,
            "initial_screening_action": initial, "initial_screening_label": initial_label,
            "title_abstract_model_decision": td.get('model_decision', td.get('decision', '')) if td else '',
            "full_text_model_decision": fd.get('model_decision', fd.get('decision', '')) if fd else '',
            "screening_decision": decision.get('decision', ''),
            "evidence_audit_status": decision.get('evidence_audit_status', ''),
            "model_assessment_accepted": decision.get('model_assessment_accepted', False),
            "blocking_flags": json.dumps(decision.get('blocking_flags', []), ensure_ascii=False),
            "warning_flags": json.dumps(decision.get('warning_flags', []), ensure_ascii=False),
            "crop_status": decision.get("crop_assessment", {}).get("status", ""),
            "crops": json.dumps(decision.get("crop_assessment", {}).get("crops", []), ensure_ascii=False),
            "crop_basis": decision.get("crop_assessment", {}).get("basis", ""),
            "rationale": decision.get("rationale", ""), "uncertainties": json.dumps(decision.get("uncertainties", []), ensure_ascii=False),
            "source_accuracy_verified": False, "analysis_ready": False, **expansion})
    for path in sorted((folder / "papers").glob("*/*/attempt_*/result.json")):
        result = read(path)
        if result.get("audit", {}).get("model_calls") == 0:
            continue
        audit = result.get("audit", {})
        usage_records.append({"paper_id": path.parents[2].name, "stage": path.parents[1].name,
                              "attempt": path.parent.name, "status": result["status"], **audit})
    totals = Counter()
    for item in usage_records:
        u = item.get("usage", {})
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"):
            if isinstance(u.get(key), (int, float)):
                totals[key] += u[key]
        reasoning = u.get("completion_tokens_details", {}).get("reasoning_tokens")
        if isinstance(reasoning, (int, float)):
            totals["reasoning_tokens"] += reasoning
    durations = [x["duration_seconds"] for x in usage_records if "duration_seconds" in x]
    sessions = [read(p) for p in (folder / "sessions").glob("*/session.json")]
    statuses = Counter(r["screening_status"] for r in records)
    retained = [r for r in records if r["screening_status"].startswith("retained")]
    initial_retained = [r for r in records if r['initial_screening_action'] == 'retain']
    expandable = [r for r in records if r['potential_expansion']]
    summary = {"version": manifest["config"]["version"], "generated_utc": utc(),
        "annotation_rule": RULE_VERSION, "potential_expansion_count": len(expandable),
        "potential_expansion_by_stage": dict(Counter(r['potential_expansion_stage'] for r in expandable)),
        "library_pdf_count": manifest["library_pdf_count"], "sample_size": len(records),
        "sample_unique_pdf_count": manifest["sample_unique_sha256"], "sampling": manifest["sampling"],
        "through_stage": through_stage,
        "statuses": dict(statuses), "retained_by_study_type": dict(Counter(r["study_type"] for r in retained)),
        "initial_screening_actions": dict(Counter(r['initial_screening_action'] for r in records)),
        "initial_screening_labels": dict(Counter(r['initial_screening_label'] for r in records)),
        "exclusions_with_unresolved_quote_audit": sum(r['screening_decision'] == 'exclude' and
            'model_exclusion_kept_quote_audit_unresolved' in r['warning_flags'] for r in records),
        "title_abstract_decisions": dict(Counter(r["title_abstract_decision"] or "not_run" for r in records)),
        "full_text_decisions": dict(Counter(r["full_text_decision"] or "not_run" for r in records)),
        "model_requests": len(usage_records), "usage_missing_requests": sum(not r.get("usage_available") for r in usage_records),
        "token_usage": dict(totals), "request_seconds_sum": round(sum(durations), 3),
        "request_seconds_median": round(statistics.median(durations), 3) if durations else None,
        "wall_seconds": round(sum(s["wall_seconds"] for s in sessions), 3),
        "source_accuracy_verified": False, "analysis_ready": False,
        "interpretation": "初筛uncertain暂留；可完成两轮；模型范围判断与引文定位审核分开。保留不是正式Meta纳入，survey单列，未逐篇人工认证。"}
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    target = folder / "summaries" / stamp
    target.mkdir(parents=True, exist_ok=False)
    write_new(target / "summary.json", summary)
    write_new(target / "usage.json", usage_records)
    fields = ["paper_id", "relative_path", "title", "stratum", "pdf_path", "pdf_sha256", "duplicate_of",
              "title_abstract_decision", "title_abstract_primary_reason", "full_text_decision", "full_text_primary_reason",
              "study_type", "screening_status", "rationale", "uncertainties", "source_accuracy_verified", "analysis_ready"]
    fields += ['initial_screening_action', 'initial_screening_label', 'title_abstract_model_decision',
               'full_text_model_decision', 'screening_decision', 'evidence_audit_status',
               'model_assessment_accepted', 'blocking_flags', 'warning_flags']
    fields += ["crop_status", "crops", "crop_basis"]
    fields += EXPANSION_FIELDS
    csv_new(target / "screening.csv", records, fields)
    write_new(target / 'potential_expansion.json', {'rule_version': RULE_VERSION, 'records': expandable,
              'note': '潜在可拓展文章仍为排除；单独保存供未来扩展目标结局时复核，不自动进入保留或提取队列。'})
    write_new(target / 'initial_retained.json', {'records': initial_retained,
              'note': '第一轮include与uncertain均保留；内含后续全文状态，不能将此清单当最终纳入。'})
    extraction_retained = retained if through_stage == 'full_text' else []
    write_new(target / "extraction_queue.json", {"records": [r for r in extraction_retained if r["study_type"] != "survey"],
              "survey_records": [r for r in extraction_retained if r["study_type"] == "survey"],
              "note": "只完成第一轮时提取队列为空；survey不自动交给旧版仅干预试验提取。"})
    with (target / "运行摘要.md").open("x", encoding="utf-8") as f:
        f.write(f"# 筛选 {manifest['config']['version']}\n\n范围：{len(records)} / {manifest['library_pdf_count']} 份 PDF。完成到：{through_stage}。\n\n")
        f.write(f"第一轮：{json.dumps(summary['initial_screening_labels'], ensure_ascii=False)}。\n\n")
        f.write(f"筛选状态：{json.dumps(dict(statuses), ensure_ascii=False)}。\n\n")
        f.write(f"潜在可拓展文章：{len(expandable)} 篇，仍计入排除，单独清单见 potential_expansion.json。\n\n")
        f.write(f"保留类型：{json.dumps(summary['retained_by_study_type'], ensure_ascii=False)}。\n\n")
        f.write(f"模型请求 {len(usage_records)} 次，运行墙钟 {summary['wall_seconds']} 秒。\n\n")
        f.write(f"Token：{json.dumps(dict(totals), ensure_ascii=False)}。\n\n")
        f.write(f"{manifest['config']['provider']['model']}，requested {manifest['config']['provider']['reasoning_effort']}。费用须结合实际计费档位或账户账单，不能将 token 数当成金额。\n\n")
        f.write(summary["interpretation"] + "\n")
    print(json.dumps({"summary": str(target), **summary}, ensure_ascii=False), flush=True)
    return target


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    prep = sub.add_parser("prepare", help="只读清点、分层抽样及题摘要准备，不调用模型")
    prep.add_argument("--pdf-dir", required=True, type=Path)
    prep.add_argument("--output-dir", required=True, type=Path)
    prep.add_argument("--sample-size", type=int, default=100, help="0 表示全库；默认仅100篇")
    prep.add_argument("--seed", type=int, default=20261109)
    same = sub.add_parser('prepare-same-sample', help='从既有试跑冻结同一批PDF与题摘要，模型判断全部重新生成')
    same.add_argument('--baseline-run', required=True, type=Path)
    same.add_argument('--output-dir', required=True, type=Path)
    same.add_argument('--effort', choices=['high', 'max'], default='high')
    same.add_argument('--cache-partition', default=None)
    execute = sub.add_parser("run", help="实际两阶段筛选；未设置费用上限")
    execute.add_argument("--run-dir", required=True, type=Path)
    execute.add_argument("--workers", type=int, default=12)
    execute.add_argument("--retry-failed", action="store_true", help="显式重试失败或中断阶段，可能再次计费")
    execute.add_argument('--through-stage', choices=['title_abstract', 'full_text'],
                         help='默认完成两轮；title_abstract只做第一轮并保留所有待定')
    execute.add_argument("--prepare-extraction", action="store_true", help="筛选后衔接原v3.1提取准备，不执行提取模型")
    execute.add_argument("--extraction-output", type=Path)
    report = sub.add_parser("summary")
    report.add_argument("--run-dir", required=True, type=Path)
    args = p.parse_args()
    if args.command == "prepare":
        print(prepare(args.pdf_dir, args.output_dir, args.sample_size, args.seed))
    elif args.command == 'prepare-same-sample':
        print(prepare_same_sample(args.baseline_run, args.output_dir, args.effort, args.cache_partition))
    elif args.command == "run":
        if not 1 <= args.workers <= 16:
            p.error("workers must be between 1 and 16")
        if args.prepare_extraction and not args.extraction_output:
            p.error("--prepare-extraction requires --extraction-output")
        if args.prepare_extraction and args.through_stage == 'title_abstract':
            p.error('仅第一轮初筛不能直接准备提取；先完成full_text')
        summary = run(args.run_dir, args.workers, args.retry_failed, through_stage=args.through_stage)
        if args.prepare_extraction:
            from extraction_bridge import prepare_extraction
            prepare_extraction(args.run_dir, args.extraction_output, summary)
    else:
        summarize(args.run_dir)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(redact(f"{type(exc).__name__}: {exc}"), file=sys.stderr)
        raise SystemExit(1)
