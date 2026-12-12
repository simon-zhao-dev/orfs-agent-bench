"""Random search: the floor every other method has to beat."""

from __future__ import annotations

import random
from typing import Any, Callable

from .bench import BenchSession
from .config import BenchConfig


def run_random(cfg: BenchConfig, trial: int, seed: int | None = None, session: BenchSession | None = None,
               log: Callable[[str], Any] = print) -> BenchSession:
    s = session or BenchSession(cfg, "random", trial)
    rng = random.Random(seed if seed is not None else trial)
    ids = []
    for _ in range(s.budget):
        res = s.submit(s.space.sample(rng))
        ids.append(res["run_id"])
    for run_id in ids:  # the pool runs max_parallel at a time
        rec = s.wait([run_id])["runs"][0]
        log(f"  [random t{trial}] {run_id}: {rec['status']}, score {rec.get('score')}")
    s.close()
    return s
