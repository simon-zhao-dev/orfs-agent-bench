"""Turn metrics into one score. Lower is always better. Every method is scored by this code."""

from __future__ import annotations

from dataclasses import dataclass

from .metrics import Metrics


@dataclass
class Evaluation:
    score: float | None  # None = no usable result (failed or infeasible)
    feasible: bool
    note: str


def evaluate(m: Metrics | None, kind: str, stop_stage: str, clock_used: float | None) -> Evaluation:
    if m is None:
        return Evaluation(None, False, "no metrics")
    drc = 0.0 if stop_stage != "finish" else m.drc_errors
    clk = m.clk_period if m.clk_period is not None else clock_used

    if kind == "autotuner":
        # ORFS AutoTuner's default score (calculate_score, step=1):
        #   effective_clk_period = clk_period - worst_slack
        #   score = effective_clk_period * 100 + (effective_clk_period / 10) * drc_errors
        if clk is None or m.worst_slack is None or drc is None:
            return Evaluation(None, False, "missing clock period, worst slack or DRC count")
        eff = clk - m.worst_slack
        score = eff * 100 + (eff / 10) * drc
        feasible = drc == 0
        return Evaluation(round(score, 6), feasible,
                          f"effective clock period {eff:.4g} (period {clk:g}, worst slack {m.worst_slack:.4g}), "
                          f"DRC errors {drc:g}")

    if kind == "area_at_timing":
        if m.worst_slack is None or m.instance_area is None or drc is None:
            return Evaluation(None, False, "missing worst slack, instance area or DRC count")
        if m.worst_slack < 0 or drc > 0:
            return Evaluation(None, False,
                              f"infeasible: worst slack {m.worst_slack:.4g}, DRC errors {drc:g}")
        return Evaluation(round(m.instance_area, 6), True,
                          f"instance area {m.instance_area:.6g} with timing met")

    raise ValueError(f"unknown objective {kind!r}")


def describe_objective(kind: str) -> str:
    if kind == "autotuner":
        return ("score = effective_clock_period * 100 + (effective_clock_period / 10) * drc_errors, "
                "where effective_clock_period = clock_period - worst_setup_slack. Lower is better: "
                "it rewards a design that runs at a shorter effective clock period with no DRC errors. "
                "This is the default score of ORFS's own AutoTuner.")
    return ("score = instance area, counted only when worst setup slack >= 0 and there are no DRC "
            "errors; otherwise the run has no score. Lower is better.")
