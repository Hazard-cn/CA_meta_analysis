"""v3 direct-API extraction: one model call + local compile + small repair turns.

Replaces the agentic Codex CLI loop (which re-sent ~100-200k tokens of context
on every tool turn) with a single structured request:

    system  = compact v3 prompt + analysis scope + plan-format protocol
    user    = source packet text (+ selected page images)
    answer  = {"extraction_plan": {...}, "outcome_registry": [...]}

The local compiler (shared_materialize.py, unchanged) builds the five tables.
If compilation fails, the exact compiler error is returned to the model, which
answers with small JSON patches instead of rewriting the whole plan.

Every call is metered (normalised usage, latency, USD cost when prices are
configured) so vendors can be compared on identical inputs.

Examples
  # prepare from PDFs and run
  python api_extract.py --pdf-dir D:/pdfs --paper-ids A0339 --output-dir D:/runs/r1 --provider openai
  # reuse an already prepared paper folder (identical inputs across vendors)
  python api_extract.py --from-prepared D:/old/trial/A0339 --output-dir D:/runs/r2 --provider anthropic
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parent
sys.path.insert(0, str(HERE))

from llm_providers import Part, Turn, Usage, make_provider, cost_usd, ProviderError  # noqa: E402

DEFAULT_CONFIG = PACKAGE / "config" / "providers.yaml"
DEFAULT_SCOPE = PACKAGE / "config" / "analysis_scope.yaml"
EXCLUDE_DIRS = re.compile(r"^(build_.*|telemetry.*|review_input|api_run.*)$")
EXCLUDE_FILES = re.compile(r"^(extraction_plan.*\.json|semantic_review.*\.json|targeted_followup.*|.*prompt.*\.md|"
                           r"continuation.*\.md|build_.*_plan\.json|api_.*)$")
CAPTION = re.compile(r"^\s*(Table|TABLE|Tab\.|Fig\.?|Figure|FIGURE)\s*[0-9IVX]+", re.M)


def utc():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------
# preparation
# --------------------------------------------------------------------------
def prepare_from_pdfs(pdf_dir, output_dir, paper_ids):
    from run_shared_extraction import prepare
    batch = prepare(Path(pdf_dir), Path(output_dir), list(paper_ids))
    record = json.loads((batch / "batch_preparation.json").read_text(encoding="utf-8-sig"))
    return [batch / e["folder"] for e in record["papers"]]


def copy_prepared(src, dst):
    """Copy only frozen inputs/templates of a prepared paper folder."""
    src, dst = Path(src), Path(dst)
    if dst.exists():
        raise FileExistsError(dst)
    dst.mkdir(parents=True)
    for item in src.iterdir():
        if item.is_dir():
            if not EXCLUDE_DIRS.match(item.name):
                shutil.copytree(item, dst / item.name)
        elif not EXCLUDE_FILES.match(item.name):
            shutil.copy2(item, dst / item.name)
    for need in ("source", "semantic_input"):
        if not (dst / need).is_dir():
            raise ValueError(f"{src} is not a prepared paper folder (missing {need}/)")
    return dst


# --------------------------------------------------------------------------
# prompt assembly
# --------------------------------------------------------------------------
def render_scope(scope_path, scope):
    import yaml
    cfg = yaml.safe_load(Path(scope_path).read_text(encoding="utf-8"))
    if scope == "full":
        return ("## 本轮分析范围：full\n\n提取本研究全部结局（与 v2.8.x 可比）。outcome_registry 只登记无法提取数值的结局。\n"
                + "\n## 变量规则\n" + "".join(f"- {v}\n" for v in cfg["mapping_rules"].values()))
    lines = [f"## 本轮分析范围：draft（{cfg['version']}）", "", "只提取以下目标结局的数值；主次结局准确性要求相同。", ""]
    for tier, title in (("main", "主结局"), ("secondary", "次要结局")):
        lines.append(f"### {title}")
        for o in cfg["target_outcomes"][tier]:
            lines.append(f"- {o['family']}（{', '.join(o['ids'])}）：{o['note']}")
        lines.append("")
    lines.append("### 分析必需的辅助字段（与目标结局相关时提取）")
    lines += [f"- {x}" for x in cfg["auxiliary_fields"]] + ["", "### 只登记、不提数值（写入 outcome_registry）"]
    lines += [f"- {x}" for x in cfg["registry_only"]] + ["", "### 变量规则"]
    lines += [f"- {v}" for v in cfg["mapping_rules"].values()]
    lines += ["", "table_expected_counts 只统计目标结局的结果单元格；范围外的表不建 table_groups。",
              "narrative_inventory 仍需每页一项，但范围外内容只写一句 scope/disposition。",
              "text_results 只登记目标结局的定量表述。metadata_facts 只登记与目标结局和辅助字段相关的事实。"]
    return "\n".join(lines) + "\n"


def strip_sections(text, drop_headings):
    out, skip = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            skip = any(h in line for h in drop_headings)
        if not skip:
            out.append(line)
    return "\n".join(out)


def build_system(folder, scope, scope_path):
    proto = (folder / "semantic_input/protocol.md").read_text(encoding="utf-8")
    # Tool-oriented sentences of the CLI protocol do not apply in API mode.
    proto = proto.replace("完成计划后运行给定编译命令。", "本地程序会编译计划。")
    shared = (folder / "semantic_input/shared_protocol.md").read_text(encoding="utf-8")
    shared = strip_sections(shared, ("一次模型原文语义复核",))
    head = (PACKAGE / "prompts/api_extraction_zh.md").read_text(encoding="utf-8")
    return "\n\n".join([head, render_scope(scope_path, scope), "# 来源语义计划格式（完整定义）", proto, shared])


def select_pages(folder, mode):
    manifest = json.loads((folder / "source/render_manifest.json").read_text(encoding="utf-8"))
    pages = manifest["pages"]
    if mode == "none":
        return []
    if mode == "all":
        return [p["page"] for p in pages]
    chosen = []
    for p in pages:
        text = (folder / "source" / p["text"]).read_text(encoding="utf-8")
        if CAPTION.search(text) or p.get("text_characters", len(text)) < 300:
            chosen.append(p["page"])
    return chosen


def build_user(folder, pages, paper_id):
    packet = (folder / "semantic_input/source_packet.txt").read_text(encoding="utf-8")
    from prepare_pdf import sha256
    parts = [Part.t(packet)]
    for n in pages:
        parts.append(Part.t(f"=== PDF PAGE {n} IMAGE ==="))
        parts.append(Part.img(folder / f"source/pages/page_{n:04d}.png"))
    parts.append(Part.t(
        f"paper_id={paper_id}\npacket_sha256={sha256(folder / 'semantic_input/source_lines.json')}\n"
        f"已附页面图像：{pages or '无'}。viewed_pages 只填写你实际查看过图像的页码。\n"
        "现在输出 JSON 对象 {\"extraction_plan\": {...}, \"outcome_registry\": [...]}。", cache=True))
    return Turn("user", parts)


# --------------------------------------------------------------------------
# response handling
# --------------------------------------------------------------------------
def parse_json(text):
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    if not s.startswith("{"):
        i, j = s.find("{"), s.rfind("}")
        if i < 0 or j <= i:
            raise ValueError("model response contains no JSON object")
        s = s[i:j + 1]
    return json.loads(s)


def split_answer(obj):
    if "extraction_plan" in obj:
        return obj["extraction_plan"], obj.get("outcome_registry", [])
    return obj, []


def _pointer(path):
    if path == "":
        return []
    if not path.startswith("/"):
        raise ValueError(f"bad JSON pointer {path!r}")
    return [p.replace("~1", "/").replace("~0", "~") for p in path[1:].split("/")]


def apply_patches(doc, patches):
    """RFC 6902 subset: add / replace / remove."""
    doc = copy.deepcopy(doc)
    for patch in patches:
        op, keys = patch["op"], _pointer(patch["path"])
        if not keys:
            raise ValueError("patch may not replace the whole plan; return extraction_plan instead")
        parent = doc
        for k in keys[:-1]:
            parent = parent[int(k)] if isinstance(parent, list) else parent[k]
        last = keys[-1]
        if isinstance(parent, list):
            if op == "add":
                parent.append(patch["value"]) if last == "-" else parent.insert(int(last), patch["value"])
            elif op == "replace":
                parent[int(last)] = patch["value"]
            elif op == "remove":
                del parent[int(last)]
            else:
                raise ValueError(f"unsupported op {op}")
        else:
            if op in ("add", "replace"):
                if op == "replace" and last not in parent:
                    raise ValueError(f"replace target missing: {patch['path']}")
                parent[last] = patch["value"]
            elif op == "remove":
                del parent[last]
            else:
                raise ValueError(f"unsupported op {op}")
    return doc


def compile_plan(folder, plan_path, build_dir):
    cmd = [sys.executable, str(HERE / "shared_materialize.py"), "--paper", str(folder),
           "--plan", str(plan_path), "--output", str(build_dir)]
    start = time.monotonic()
    proc = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, encoding="utf-8")
    elapsed = time.monotonic() - start
    last = (proc.stdout.strip().splitlines() or [""])[-1]
    try:
        info = json.loads(last)
    except json.JSONDecodeError:
        info = {"build_failed": True, "actionable_plan_error": (proc.stderr or proc.stdout)[-3000:]}
    info["returncode"], info["seconds"] = proc.returncode, round(elapsed, 2)
    if proc.returncode != 0:
        info.setdefault("build_failed", True)
        info.setdefault("actionable_plan_error", (proc.stderr or proc.stdout)[-3000:])
    return info


REPAIR = ("本地编译失败，错误如下：\n{error}\n\n请只返回 JSON："
          "{{\"patches\": [{{\"op\": \"replace|add|remove\", \"path\": \"/extraction_plan中的JSON指针(不含extraction_plan前缀)\", "
          "\"value\": ...}}]}}。只修改与错误相关的部分；若必须大范围重写，可改为返回 {{\"extraction_plan\": {{...}}}}。")


# --------------------------------------------------------------------------
# main per-paper run
# --------------------------------------------------------------------------
def run_paper(folder, provider, *, scope="draft", scope_path=DEFAULT_SCOPE, images="auto",
              max_repairs=2, budget_tokens=3_000_000, prices=None):
    folder = Path(folder)
    paper_id = folder.name
    tele = folder / "api_run"
    tele.mkdir()
    system = build_system(folder, scope, scope_path)
    pages = select_pages(folder, images)
    turns = [build_user(folder, pages, paper_id)]
    (tele / "system_prompt.md").write_text(system, encoding="utf-8")
    summary = {"paper_id": paper_id, "provider": provider.name, "model": provider.model, "scope": scope,
               "images": images, "image_pages": pages, "system_chars": len(system), "started_at_utc": utc(),
               "calls": [], "status": "running"}
    total = Usage()
    plan = registry = None
    wall = time.monotonic()
    for attempt in range(max_repairs + 1):
        if total.throughput > budget_tokens:
            summary["status"] = "budget_exceeded"
            break
        try:
            res = provider.generate(system, turns)
        except ProviderError as exc:
            summary.update(status="provider_error", error=str(exc))
            break
        total.add(res.usage)
        n = len(summary["calls"]) + 1
        (tele / f"call_{n:02d}_response.txt").write_text(res.text, encoding="utf-8")
        call = {"call": n, "kind": "extract" if n == 1 else "repair", "latency_s": round(res.latency_s, 2),
                "usage": res.usage.__dict__, "throughput": res.usage.throughput, "stop_reason": res.stop_reason,
                "model_reported": res.model, "cost_usd": cost_usd(res.usage, prices), "raw": res.raw}
        summary["calls"].append(call)
        turns.append(Turn("assistant", [Part.t(res.text)]))
        try:
            answer = parse_json(res.text)
            if n == 1 or "extraction_plan" in answer:
                plan, reg = split_answer(answer)
                registry = reg if reg or registry is None else registry
            else:
                plan = apply_patches(plan, answer.get("patches", []))
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            call["parse_error"] = str(exc)
            turns.append(Turn("user", [Part.t(REPAIR.format(error=f"响应不是可用的JSON或补丁无法应用：{exc}"))]))
            continue
        plan_path = tele / f"plan_{n:02d}.json"
        write_json(plan_path, plan)
        build_dir = folder / f"build_api_{n:02d}"
        info = compile_plan(folder, plan_path, build_dir)
        call["compile"] = {k: info.get(k) for k in ("build_failed", "actionable_plan_error", "row_counts", "seconds")}
        if not info.get("build_failed"):
            shutil.copy2(plan_path, folder / "extraction_plan.json")
            summary.update(status="compiled", build_dir=str(build_dir))
            break
        turns.append(Turn("user", [Part.t(REPAIR.format(error=info.get("actionable_plan_error", "")[:4000]))]))
    else:
        summary["status"] = "compile_failed_after_repairs"
    if summary["status"] == "running":
        summary["status"] = "compile_failed_after_repairs"
    write_json(folder / "outcome_registry.json", registry or [])
    summary.update(finished_at_utc=utc(), wall_seconds=round(time.monotonic() - wall, 2),
                   usage_total=total.__dict__, throughput_total=total.throughput,
                   cost_usd_total=cost_usd(total, prices), registry_entries=len(registry or []))
    write_json(tele / "run_summary.json", summary)
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--pdf-dir", type=Path)
    src.add_argument("--from-prepared", type=Path, nargs="+", help="prepared paper folder(s) to copy")
    ap.add_argument("--paper-ids", nargs="+", default=[])
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--model", help="override model id from config")
    ap.add_argument("--scope", choices=("draft", "full"), default="draft")
    ap.add_argument("--images", choices=("auto", "all", "none"), default="auto")
    ap.add_argument("--max-repairs", type=int, default=2)
    ap.add_argument("--budget-tokens", type=int, default=3_000_000)
    a = ap.parse_args()
    overrides = {"model": a.model} if a.model else None
    provider = make_provider(a.provider, a.config, overrides)
    if a.pdf_dir:
        folders = prepare_from_pdfs(a.pdf_dir, a.output_dir, a.paper_ids)
    else:
        a.output_dir.mkdir(parents=True, exist_ok=True)
        folders = [copy_prepared(p, a.output_dir / Path(p).name) for p in a.from_prepared]
    results = []
    for folder in folders:
        s = run_paper(folder, provider, scope=a.scope, images=a.images, max_repairs=a.max_repairs,
                      budget_tokens=a.budget_tokens, prices=provider.cfg.get("prices"))
        results.append({k: s[k] for k in ("paper_id", "status", "throughput_total", "cost_usd_total", "wall_seconds")})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    write_json(a.output_dir / "api_batch_summary.json", results)
    return 0 if all(r["status"] == "compiled" for r in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
