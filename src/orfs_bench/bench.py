"""One trial of one method: a fixed run budget, every run recorded the same way.

The MCP tools, the random baseline and the `check` command all go through BenchSession,
so every method is limited, validated and scored by the same code.
"""

from __future__ import annotations

import re
import secrets
import threading
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import BenchConfig
from .flow import FlowRunner
from .ledger import Ledger
from .objective import describe_objective, evaluate
from .space import Space


def make_runner(cfg: BenchConfig, space: Space) -> FlowRunner:
    if cfg.flow.fake:
        from .fake import FakeExecutor
        return FlowRunner(cfg, space, FakeExecutor(cfg.flow.flow_dir_host))
    return FlowRunner(cfg, space)


def load_space(cfg: BenchConfig) -> Space:
    sdc = cfg.flow.flow_dir_host / cfg.flow.base_sdc
    text = sdc.read_text() if sdc.exists() else None
    return Space.from_config(cfg, text)


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", s).strip("_") or "x"


@dataclass
class RunRecord:
    run_id: str
    index: int
    settings: dict[str, float | int]
    status: str = "running"
    score: float | None = None
    feasible: bool = False
    note: str = ""
    metrics: dict[str, float | None] | None = None
    wall_s: float | None = None
    error: str | None = None
    future: Future | None = field(default=None, repr=False)

    def summary(self) -> dict[str, Any]:
        d: dict[str, Any] = {"run_id": self.run_id, "run_index": self.index, "settings": self.settings,
                             "status": self.status}
        if self.status != "running":
            d.update(score=self.score, feasible=self.feasible, note=self.note,
                     wall_s=None if self.wall_s is None else round(self.wall_s, 1))
            if self.metrics:
                d["metrics"] = {k: v for k, v in self.metrics.items() if v is not None}
            if self.error:
                d["error"] = self.error
        return d


class BenchSession:
    def __init__(self, cfg: BenchConfig, method: str, trial: int, session: str | None = None,
                 runner: FlowRunner | None = None, ledger: Ledger | None = None,
                 budget: int | None = None):
        self.cfg = cfg
        self.method = safe_name(method)
        self.trial = trial
        self.session = session or secrets.token_hex(2)
        self.space = runner.space if runner else load_space(cfg)
        self.runner = runner or make_runner(cfg, self.space)
        self.ledger = ledger or Ledger(cfg.out_dir / "ledger.jsonl")
        self.budget = budget if budget is not None else cfg.runs_per_trial
        self.used = 0
        self.runs: dict[str, RunRecord] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=cfg.flow.max_parallel)

    # ---- helpers ------------------------------------------------------------------------
    @property
    def budget_left(self) -> int:
        return self.budget - self.used

    def _base(self) -> dict[str, Any]:
        return {"method": self.method, "trial": self.trial, "session": self.session}

    def reject(self, tool: str, error: str) -> dict[str, Any]:
        self.ledger.write({"type": "invalid_call", **self._base(), "tool": tool, "error": error})
        return {"ok": False, "error": error, "budget_left": self.budget_left}

    def best(self) -> RunRecord | None:
        done = [r for r in self.runs.values() if r.score is not None]
        return min(done, key=lambda r: r.score) if done else None  # type: ignore[arg-type,return-value]

    # ---- the operations the tools expose ------------------------------------------------
    def describe(self) -> dict[str, Any]:
        f = self.cfg.flow
        best = self.best()
        return {
            "design": f.design, "platform": f.platform, "stop_stage": f.stop_stage,
            "settings": self.space.describe(),
            "objective": describe_objective(self.cfg.objective),
            "budget_total": self.budget, "budget_left": self.budget_left,
            "max_parallel_runs": f.max_parallel,
            "best_so_far": best.summary() if best else None,
        }

    def submit(self, settings: Any) -> dict[str, Any]:
        clean, errors = self.space.validate(settings)
        if errors:
            return self.reject("run_flow", "; ".join(errors))
        with self._lock:
            if self.used >= self.budget:
                return {"ok": False, "error": "the run budget is used up", "budget_left": 0}
            self.used += 1
            idx = self.used
            run_id = f"{self.method}-t{self.trial}-{self.session}-r{idx:02d}"
            rec = RunRecord(run_id, idx, clean)
            self.runs[run_id] = rec
        rec.future = self._pool.submit(self._execute, rec)
        return {"ok": True, "run_id": run_id, "settings": clean, "budget_left": self.budget_left}

    def _execute(self, rec: RunRecord) -> None:
        work = self.cfg.out_dir / "runs" / rec.run_id
        clock_name = self.space.clock_param
        clock_used = rec.settings.get(clock_name) if clock_name else None
        try:
            out = self.runner.run(rec.run_id, rec.settings, work)
            ev = evaluate(out.metrics, self.cfg.objective, self.cfg.flow.stop_stage,
                          float(clock_used) if clock_used is not None else self.space.default_clock)
            rec.status, rec.wall_s, rec.error = out.status, out.wall_s, out.error
            rec.metrics = out.metrics.to_dict() if out.metrics else None
            rec.score, rec.feasible, rec.note = ev.score, ev.feasible, ev.note
        except Exception as e:  # a bug or an environment problem; record it rather than hang
            rec.status, rec.error = "error", f"{type(e).__name__}: {e}"
        self.ledger.write({"type": "run", **self._base(), **{k: v for k, v in rec.summary().items()},
                           "metrics": rec.metrics})

    def wait(self, run_ids: list[str] | None = None, timeout_s: float | None = None) -> dict[str, Any]:
        ids = run_ids or [r for r, rec in self.runs.items() if rec.status == "running"]
        unknown = [r for r in ids if r not in self.runs]
        if unknown:
            return self.reject("wait_for_runs", f"unknown run ids: {', '.join(unknown)}")
        futures = [self.runs[r].future for r in ids if self.runs[r].future is not None]
        wait(futures, timeout=timeout_s)  # type: ignore[arg-type]
        return {"ok": True, "runs": [self.runs[r].summary() for r in ids], "budget_left": self.budget_left}

    def get(self, run_id: str) -> dict[str, Any]:
        rec = self.runs.get(run_id)
        if rec is None:
            return self.reject("get_metrics", f"unknown run id {run_id!r}")
        return {"ok": True, **rec.summary(), "budget_left": self.budget_left}

    def read_log(self, run_id: str, stage: str, tail_lines: int = 60) -> dict[str, Any]:
        rec = self.runs.get(run_id)
        if rec is None:
            return self.reject("read_log", f"unknown run id {run_id!r}")
        tail_lines = max(5, min(int(tail_lines), 300))
        logs = self.runner.stage_logs(run_id)
        names = [p.name for p in logs]
        own = self.cfg.out_dir / "runs" / run_id / "make.log"
        if stage in ("make", "") or not logs:
            path = own if own.exists() else None
        else:
            matches = [p for p in logs if stage.lower() in p.name.lower()]
            path = matches[-1] if matches else None
        if path is None:
            return {"ok": False, "error": f"no log matches {stage!r}", "available": names + ["make"],
                    "budget_left": self.budget_left}
        lines = path.read_text(errors="replace").splitlines()
        return {"ok": True, "log": path.name, "lines": len(lines),
                "tail": "\n".join(lines[-tail_lines:]), "available": names + ["make"]}

    def list_runs(self) -> dict[str, Any]:
        best = self.best()
        return {"ok": True, "runs": [r.summary() for r in self.runs.values()],
                "best_run_id": best.run_id if best else None, "budget_left": self.budget_left}

    def close(self) -> None:
        self._pool.shutdown(wait=True)
