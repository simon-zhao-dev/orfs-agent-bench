"""Use ORFS's own AutoTuner as a baseline on exactly the same search space and score.

1. `autotuner-config` writes an AutoTuner search-space JSON from bench.toml.
2. You run AutoTuner yourself (see README) with the same number of samples as the run budget.
3. `import-autotuner` reads the metrics.json of each AutoTuner trial, scores it with this
   repo's objective and adds it to the ledger as method "autotuner".
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .config import STOP_STAGES, BenchConfig
from .ledger import Ledger
from .metrics import load_metrics
from .objective import evaluate
from .space import Space


def autotuner_space(cfg: BenchConfig, space: Space) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for p in space.params.values():
        # AutoTuner reads step 0 as "continuous" for a float but as "constant" for an int,
        # so a whole-number setting needs step 1 to be searched at all.
        if p.kind == "int":
            entry = {"type": "int", "minmax": [int(p.lo), int(p.hi)], "step": int(p.step or 1)}
        else:
            entry = {"type": "float", "minmax": [p.lo, p.hi], "step": p.step or 0}
        if p.kind == "clock":
            out["_SDC_FILE_PATH"] = Path(cfg.flow.base_sdc).name
            out["_SDC_CLK_PERIOD"] = entry
        else:
            out[p.name] = entry
    return out


def import_autotuner(cfg: BenchConfig, space: Space, results_dir: Path, trial: int,
                     ledger: Ledger | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    ledger = ledger or Ledger(cfg.out_dir / "ledger.jsonl")
    _, final_stage = STOP_STAGES[cfg.flow.stop_stage]
    files = sorted(Path(results_dir).rglob("metrics.json"), key=lambda p: p.stat().st_mtime)
    if limit:
        files = files[:limit]
    session = f"import-{os.getpid() % 10000:04d}"
    rows = []
    for i, f in enumerate(files, start=1):
        m = load_metrics(f, final_stage)
        ev = evaluate(m, cfg.objective, cfg.flow.stop_stage, space.default_clock)
        row = {"type": "run", "method": "autotuner", "trial": trial, "session": session,
               "run_id": f.parent.name, "run_index": i, "settings": {"variant": f.parent.name},
               "status": "ok" if m else "metrics_missing", "score": ev.score, "feasible": ev.feasible,
               "note": ev.note, "metrics": m.to_dict() if m else None}
        ledger.write(row)
        rows.append(row)
    return rows
