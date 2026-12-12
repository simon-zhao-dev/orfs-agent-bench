"""Summarize the ledger: best-so-far curves per method, a summary table and a chart."""

from __future__ import annotations

import csv
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from .config import BenchConfig
from .ledger import Ledger

# categorical order (fixed, never cycled); random stays neutral gray as the floor
_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2"]
_RANDOM = "#8c8c8c"


def _latest_sessions(events: list[dict[str, Any]]) -> dict[tuple[str, int], str]:
    latest: dict[tuple[str, int], tuple[str, str]] = {}
    for e in events:
        if e.get("type") != "run":
            continue
        key = (e["method"], int(e["trial"]))
        if key not in latest or e["time"] >= latest[key][0]:
            latest[key] = (e["time"], e["session"])
    return {k: v[1] for k, v in latest.items()}


def _baseline(events: list[dict[str, Any]]) -> float | None:
    """Score of the design's own settings: the latest successful `check` run."""
    checks = [e for e in events if e.get("type") == "run" and e.get("method") == "check"
              and e.get("score") is not None]
    return checks[-1]["score"] if checks else None


def best_so_far(runs: list[dict[str, Any]], budget: int) -> list[float | None]:
    by_index = {int(r["run_index"]): r for r in runs}
    out: list[float | None] = []
    best: float | None = None
    for i in range(1, budget + 1):
        r = by_index.get(i)
        if r and r.get("score") is not None and (best is None or r["score"] < best):
            best = r["score"]
        out.append(best)
    return out


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def build_report(cfg: BenchConfig, ledger: Ledger | None = None) -> dict[str, Any]:
    ledger = ledger or Ledger(cfg.out_dir / "ledger.jsonl")
    events = ledger.read()
    sessions = _latest_sessions(events)
    budget = cfg.runs_per_trial

    runs: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    invalid: dict[tuple[str, int], int] = defaultdict(int)
    usage: dict[tuple[str, int], dict[str, Any]] = {}
    for e in events:
        key = (e.get("method"), int(e.get("trial", 0)))
        if key[0] == "check" or key not in sessions or e.get("session") != sessions[key]:
            continue
        if e["type"] == "run":
            runs[key].append(e)
        elif e["type"] == "invalid_call":
            invalid[key] += 1
        elif e["type"] == "agent_usage":
            usage[key] = e
            invalid[key] += int(e.get("invalid_tool_calls", 0))

    methods = sorted({m for m, _ in runs}, key=lambda m: (m != "random", m != "autotuner", m))
    curves: dict[str, dict[int, list[float | None]]] = defaultdict(dict)
    summary = []
    for m in methods:
        trials = sorted(t for mm, t in runs if mm == m)
        finals, fails, total, cost, toks, inv, wall = [], 0, 0, [], [], [], 0.0
        for t in trials:
            rs = runs[(m, t)]
            curve = best_so_far(rs, budget)
            curves[m][t] = curve
            if curve and curve[-1] is not None:
                finals.append(curve[-1])
            total += len(rs)
            fails += sum(1 for r in rs if r.get("status") != "ok")
            wall += sum(float(r.get("wall_s") or 0) for r in rs)
            inv.append(invalid[(m, t)])
            u = usage.get((m, t))
            if u:
                toks.append(u["prompt_tokens"] + u["completion_tokens"])
                price = cfg.prices.get(u.get("model", ""))
                if price:
                    cost.append(u["prompt_tokens"] / 1e6 * price[0] + u["completion_tokens"] / 1e6 * price[1])
        summary.append({
            "method": m,
            "trials": len(trials),
            "median_best_score": _median(finals),
            "best_score": min(finals) if finals else None,
            "worst_trial_best": max(finals) if finals else None,
            "failed_runs_pct": round(100 * fails / total, 1) if total else None,
            "invalid_calls_per_trial": round(sum(inv) / len(inv), 1) if inv else 0,
            "tokens_per_trial": round(sum(toks) / len(toks)) if toks else None,
            "cost_per_trial_usd": round(sum(cost) / len(cost), 4) if cost else None,
            "flow_hours_total": round(wall / 3600, 2),
        })

    baseline = _baseline(events)
    for s in summary:
        med = s["median_best_score"]
        s["vs_default_pct"] = (round((baseline - med) / baseline * 100, 2)
                               if baseline and med is not None else None)

    # runs needed to match random search's median final result
    rnd = next((s for s in summary if s["method"] == "random"), None)
    if rnd and rnd["median_best_score"] is not None:
        target = rnd["median_best_score"]
        for s in summary:
            hits = []
            for curve in curves[s["method"]].values():
                hit = next((i + 1 for i, v in enumerate(curve) if v is not None and v <= target), None)
                if hit:
                    hits.append(hit)
            s["runs_to_match_random"] = _median([float(h) for h in hits])
            s["trials_matching_random"] = f"{len(hits)}/{s['trials']}"
    return {"summary": summary, "curves": curves, "budget": budget, "objective": cfg.objective,
            "baseline": baseline}


def write_report(cfg: BenchConfig, report: dict[str, Any]) -> list[Path]:
    out = cfg.out_dir
    out.mkdir(parents=True, exist_ok=True)
    written = []

    csv_path = out / "best_so_far.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["method", "trial", "run_index", "best_so_far"])
        for m, trials in report["curves"].items():
            for t, curve in sorted(trials.items()):
                for i, v in enumerate(curve, start=1):
                    w.writerow([m, t, i, "" if v is None else v])
    written.append(csv_path)

    cols = ["method", "trials", "median_best_score", "vs_default_pct", "best_score", "worst_trial_best",
            "runs_to_match_random",
            "trials_matching_random", "failed_runs_pct", "invalid_calls_per_trial", "tokens_per_trial",
            "cost_per_trial_usd", "flow_hours_total"]
    lines = [f"# Results ({report['objective']} score, lower is better, budget {report['budget']} runs)", "",
             (f"Design's own settings score {_fmt(report['baseline'])} (the latest `check` run)."
              if report.get("baseline") is not None else
              "No baseline: run `python -m orfs_bench check` to score the design's own settings."), "",
             "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for s in report["summary"]:
        lines.append("| " + " | ".join(_fmt(s.get(c)) for c in cols) + " |")
    lines += ["", "- median_best_score: the median, across trials, of each trial's best score.",
              "- vs_default_pct: how much better median_best_score is than the design's own settings "
              "(positive = better).",
              "- runs_to_match_random: median number of runs a method needed to reach random search's "
              "median final score (trials that never reached it are left out; see trials_matching_random).",
              "- invalid_calls_per_trial: tool calls rejected for bad arguments, unknown tools or unknown run ids.",
              "- Best-so-far values per run are in best_so_far.csv; the chart is best_so_far.png."]
    md = out / "report.md"
    md.write_text("\n".join(lines) + "\n")
    written.append(md)

    png = _chart(report, out / "best_so_far.png")
    if png:
        written.append(png)
    return written


def _chart(report: dict[str, Any], path: Path) -> Path | None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    curves = report["curves"]
    if not curves:
        return None
    budget = report["budget"]
    xs = list(range(1, budget + 1))
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
    color_i = 0
    ends = []
    for m in curves:
        if m == "random":
            color = _RANDOM
        else:
            color = _COLORS[color_i % len(_COLORS)]
            color_i += 1
        trials = list(curves[m].values())
        med, lo, hi = [], [], []
        for i in range(budget):
            vals = [c[i] for c in trials if i < len(c) and c[i] is not None]
            med.append(statistics.median(vals) if vals else float("nan"))
            lo.append(min(vals) if vals else float("nan"))
            hi.append(max(vals) if vals else float("nan"))
        ax.step(xs, med, where="post", color=color, linewidth=2, label=f"{m} (median of {len(trials)})")
        if len(trials) > 1:
            ax.fill_between(xs, lo, hi, step="post", color=color, alpha=0.12, linewidth=0)
        if med and med[-1] == med[-1]:
            ends.append((med[-1], m))
    baseline = report.get("baseline")
    if baseline is not None:
        ax.axhline(baseline, color="#666666", linewidth=1, linestyle=(0, (4, 3)), zorder=1)
        ax.annotate("design's own settings", xy=(1, baseline), xytext=(4, 4), textcoords="offset points",
                    fontsize=8, color="#666666")
    for y, name in ends:
        ax.annotate(name, xy=(budget, y), xytext=(6, 0), textcoords="offset points", va="center",
                    fontsize=8, color="#191919")
    ax.set_xlabel("Flow runs used")
    ax.set_ylabel(f"Best score so far ({report['objective']}, lower is better)")
    ax.set_xlim(1, budget)
    ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True))
    ax.grid(True, color="#e6e6e6", linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#b3b3b3")
    ax.tick_params(colors="#666666", labelsize=8)
    if len(curves) > 1:
        ax.legend(frameon=False, fontsize=8, loc="upper right")
    ax.set_title("Best score found vs. runs used (band = best and worst trial)", fontsize=10, loc="left",
                 color="#191919")
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return path
