"""Run one ORFS flow with given settings and collect its metrics."""

from __future__ import annotations

import shlex
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .config import STOP_STAGES, BenchConfig
from .metrics import Metrics, load_metrics
from .space import Space, write_clock_period

TIMEOUT_RC = 124  # what `timeout` returns when it stops the command


class Executor(Protocol):
    def run(self, cmd: str, log_path: Path, timeout_s: int) -> int | None:
        """Run `cmd` in the flow directory; return its exit code, or None if it had to be killed."""


class ShellExecutor:
    """Runs commands in the flow directory, locally or inside a container (exec_prefix)."""

    def __init__(self, prefix: list[str], flow_dir_exec: str, setup: str):
        self.prefix = prefix
        self.flow_dir_exec = flow_dir_exec
        self.setup = setup

    def full_command(self, cmd: str) -> list[str]:
        parts = []
        if self.setup:
            parts.append(self.setup)
        parts.append(f"cd {shlex.quote(self.flow_dir_exec)}")
        parts.append(cmd)
        return [*self.prefix, "bash", "-lc", " && ".join(parts)]

    def run(self, cmd: str, log_path: Path, timeout_s: int) -> int | None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "w") as log:
            try:
                # The command itself is wrapped in `timeout` (so it stops inside a container too);
                # this outer limit is only a backstop.
                proc = subprocess.run(self.full_command(cmd), stdout=log, stderr=subprocess.STDOUT,
                                      timeout=timeout_s + 180)
            except subprocess.TimeoutExpired:
                return None
        return proc.returncode


@dataclass
class RunOutcome:
    status: str  # ok | flow_failed | timeout | metrics_missing
    metrics: Metrics | None
    wall_s: float
    error: str | None
    returncode: int | None


class FlowRunner:
    def __init__(self, cfg: BenchConfig, space: Space, executor: Executor | None = None):
        self.cfg = cfg
        self.flow = cfg.flow
        self.space = space
        self.executor = executor or ShellExecutor(self.flow.exec_prefix, self.flow.flow_dir_exec, self.flow.setup)
        self.make_target, self.final_stage = STOP_STAGES[self.flow.stop_stage]

    # ---- paths (relative to the flow directory) -------------------------------------------
    def rel(self, kind: str, variant: str) -> str:
        return f"{kind}/{self.flow.platform}/{self.flow.design_dir_name}/{variant}"

    def host_path(self, rel: str) -> Path:
        return self.flow.flow_dir_host / rel

    def exec_path(self, rel: str) -> str:
        return f"{self.flow.flow_dir_exec.rstrip('/')}/{rel}"

    def metrics_rel(self, variant: str) -> str:
        return f"{self.rel('logs', variant)}/metrics.json"

    # ---- commands -------------------------------------------------------------------------
    def write_sdc(self, run_id: str, clock: float) -> str:
        base = self.host_path(self.flow.base_sdc).read_text()
        rel = f"bench_sdc/{run_id}.sdc"
        out = self.host_path(rel)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(write_clock_period(base, clock))
        return self.exec_path(rel)

    def make_command(self, variant: str, settings: dict[str, float | int], sdc_exec: str | None) -> str:
        f = self.flow
        args = [
            "make",
            f"DESIGN_CONFIG={f.design_config}",
            f"FLOW_VARIANT={variant}",
            f"NUM_CORES={f.threads_per_run}",
            "SHELL=bash",
        ]
        clock = self.space.clock_param
        for name, value in settings.items():
            if name != clock:
                args.append(f"{name}={value}")
        if sdc_exec:
            args.append(f"SDC_FILE={sdc_exec}")
        if self.make_target:
            args.append(self.make_target)
        inner = " ".join(shlex.quote(a) for a in args)
        return f"timeout --signal=TERM --kill-after=60 {f.run_timeout_s} {inner}"

    def metrics_command(self, variant: str) -> str:
        f = self.flow
        args = [
            "python3", "util/genMetrics.py", "-x",
            "-v", variant,
            "-d", f.design_dir_name,
            "-p", f.platform,
            "--logs", self.rel("logs", variant),
            "--reports", self.rel("reports", variant),
            "--results", self.rel("results", variant),
            "-o", self.metrics_rel(variant),
        ]
        return " ".join(shlex.quote(a) for a in args)

    # ---- running --------------------------------------------------------------------------
    def run(self, run_id: str, settings: dict[str, float | int], work_dir: Path) -> RunOutcome:
        start = time.monotonic()
        clock = self.space.clock_param
        sdc_exec = self.write_sdc(run_id, float(settings[clock])) if clock and clock in settings else None

        rc = self.executor.run(self.make_command(run_id, settings, sdc_exec), work_dir / "make.log",
                               self.flow.run_timeout_s)
        if rc is None or rc == TIMEOUT_RC:
            return RunOutcome("timeout", None, time.monotonic() - start,
                              f"stopped after {self.flow.run_timeout_s} s", rc)
        if rc != 0:
            return RunOutcome("flow_failed", None, time.monotonic() - start,
                              f"make exited with code {rc}; use read_log to see why", rc)

        mrc = self.executor.run(self.metrics_command(run_id), work_dir / "metrics.log", 600)
        metrics = load_metrics(self.host_path(self.metrics_rel(run_id)), self.final_stage)
        if metrics is None:
            return RunOutcome("metrics_missing", None, time.monotonic() - start,
                              f"genMetrics exited with {mrc} and no metrics.json was found", rc)
        return RunOutcome("ok", metrics, time.monotonic() - start, None, rc)

    def stage_logs(self, variant: str) -> list[Path]:
        d = self.host_path(self.rel("logs", variant))
        return sorted(p for p in d.glob("*.log")) if d.is_dir() else []
