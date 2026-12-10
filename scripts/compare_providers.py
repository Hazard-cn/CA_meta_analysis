"""Compare API vendors on identical prepared inputs and score them against gold.

For each provider: copy the prepared paper folder, run api_extract.run_paper,
then (if benchmarks/<paper_id>/evaluate_core.py exists) score the compiled
build against the independent source gold.  Writes a CSV and a Markdown table.

Example
  python compare_providers.py --from-prepared D:/old/trial/A0339 \
      --providers openai anthropic gemini --scope draft --output-dir D:/runs/vendor_cmp
"""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parent
sys.path.insert(0, str(HERE))

from api_extract import copy_prepared, run_paper, DEFAULT_CONFIG  # noqa: E402
from llm_providers import make_provider  # noqa: E402


def load_benchmark(paper_id):
    folder = PACKAGE / "benchmarks" / paper_id
    script = folder / "evaluate_core.py"
    if not script.exists():
        return None, {}
    spec = importlib.util.spec_from_file_location(f"bench_{paper_id}", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    scope_map = json.loads((folder / "scope_map.json").read_text(encoding="utf-8")) if (folder / "scope_map.json").exists() else {}
    return mod, scope_map


def score(paper_id, build_dir, label, scope, out_dir):
    mod, scope_map = load_benchmark(paper_id)
    if mod is None or not build_dir:
        return {}
    result = mod.evaluate(build_dir, label)
    produced = Path(mod.__file__).parent / f"{label}_quality.json"
    if produced.exists():
        shutil.move(produced, Path(out_dir) / produced.name)
    rows = result["rows"]
    if scope == "draft" and scope_map.get("draft_gold_outcomes"):
        wanted = set(scope_map["draft_gold_outcomes"])
        rows = [r for r in rows if r["gold"]["outcome"] in wanted]
    n = len(rows)
    return {"gold_rows_in_scope": n,
            "matched": sum(r["matched"] for r in rows),
            "correct_all_fields": sum(r["correct"] for r in rows),
            "numeric_correct": sum(r["numeric_correct"] for r in rows),
            "accuracy_all_fields": round(sum(r["correct"] for r in rows) / n, 4) if n else None,
            "unexpected_table_rows": len(result.get("unexpected_table_rows", [])),
            "arms_correct": result.get("actual_arm_combinations_correct")}


def one(provider_name, src, out_root, args):
    provider = make_provider(provider_name, args.config)
    dst = copy_prepared(src, out_root / provider_name / Path(src).name)
    s = run_paper(dst, provider, scope=args.scope, images=args.images, max_repairs=args.max_repairs,
                  budget_tokens=args.budget_tokens, prices=provider.cfg.get("prices"))
    metrics = score(s["paper_id"], s.get("build_dir"), f"{provider_name}_{s['paper_id']}", args.scope,
                    dst / "api_run") if s["status"] == "compiled" else {}
    u = s["usage_total"]
    return {"provider": provider_name, "model": provider.model, "paper_id": s["paper_id"], "status": s["status"],
            "calls": len(s["calls"]), "input": u["input_tokens"], "cached_input": u["cached_input_tokens"],
            "output": u["output_tokens"], "reasoning": u["reasoning_tokens"], "throughput": s["throughput_total"],
            "cost_usd": s["cost_usd_total"], "wall_s": s["wall_seconds"], "registry_entries": s["registry_entries"],
            **metrics}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-prepared", type=Path, nargs="+", required=True)
    ap.add_argument("--providers", nargs="+", required=True)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--scope", choices=("draft", "full"), default="draft")
    ap.add_argument("--images", choices=("auto", "all", "none"), default="auto")
    ap.add_argument("--max-repairs", type=int, default=2)
    ap.add_argument("--budget-tokens", type=int, default=3_000_000)
    ap.add_argument("--parallel", type=int, default=1)
    args = ap.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=False)
    jobs = [(p, src) for p in args.providers for src in args.from_prepared]
    with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
        rows = list(pool.map(lambda j: one(j[0], j[1], args.output_dir, args), jobs))
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with (args.output_dir / "vendor_comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    md = ["| " + " | ".join(fields) + " |", "|" + "---|" * len(fields)]
    md += ["| " + " | ".join("" if r.get(k) is None else str(r.get(k)) for k in fields) + " |" for r in rows]
    (args.output_dir / "vendor_comparison.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
