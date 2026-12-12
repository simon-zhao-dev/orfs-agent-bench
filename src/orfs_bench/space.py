"""The search space: what a method may change, checked the same way for every method."""

from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass
from typing import Any

from .config import BenchConfig

_SET_CLK = re.compile(r"set\s+clk_period\s+([0-9]*\.?[0-9]+)")
_PERIOD = re.compile(r"-period\s+([0-9]*\.?[0-9]+)")


def read_clock_period(sdc_text: str) -> float | None:
    m = _SET_CLK.search(sdc_text) or _PERIOD.search(sdc_text)
    return float(m.group(1)) if m else None


def write_clock_period(sdc_text: str, value: float) -> str:
    """Same approach as AutoTuner: replace `set clk_period X`, else the first `-period X`."""
    v = f"{value:g}"
    if _SET_CLK.search(sdc_text):
        return _SET_CLK.sub(f"set clk_period {v}", sdc_text, count=1)
    if _PERIOD.search(sdc_text):
        return _PERIOD.sub(f"-period {v}", sdc_text, count=1)
    raise ValueError("no clock period found in the SDC (expected `set clk_period` or `-period`)")


@dataclass
class Param:
    name: str
    kind: str  # int | float | clock
    lo: float
    hi: float
    step: float | None = None

    def check(self, value: Any) -> tuple[float | int | None, str | None]:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            return None, f"{self.name}: expected a number, got {type(value).__name__}"
        try:
            v = float(value)
        except ValueError:
            return None, f"{self.name}: expected a number, got {value!r}"
        if not math.isfinite(v):
            return None, f"{self.name}: expected a finite number"
        if self.kind == "int":
            if v != int(v):
                return None, f"{self.name}: expected a whole number, got {value}"
            v = int(v)
        elif self.step:
            v = round(round((v - self.lo) / self.step) * self.step + self.lo, 6)
        else:
            v = round(v, 6)
        if v < self.lo - 1e-9 or v > self.hi + 1e-9:
            return None, f"{self.name}: {value} is outside [{self.lo:g}, {self.hi:g}]"
        return v, None

    def sample(self, rng: random.Random) -> float | int:
        if self.kind == "int":
            return rng.randint(int(self.lo), int(self.hi))
        if self.step:
            n = int(round((self.hi - self.lo) / self.step))
            return round(self.lo + rng.randint(0, n) * self.step, 6)
        return round(rng.uniform(self.lo, self.hi), 4)


class Space:
    def __init__(self, params: list[Param], default_clock: float | None):
        self.params = {p.name: p for p in params}
        self.default_clock = default_clock

    @property
    def clock_param(self) -> str | None:
        return next((p.name for p in self.params.values() if p.kind == "clock"), None)

    @classmethod
    def from_config(cls, cfg: BenchConfig, sdc_text: str | None) -> "Space":
        default_clock = read_clock_period(sdc_text) if sdc_text else None
        params = []
        for pc in cfg.space:
            if pc.type == "clock":
                if pc.min is not None and pc.max is not None:
                    lo, hi = float(pc.min), float(pc.max)
                else:
                    if default_clock is None:
                        raise ValueError(
                            f"{pc.name}: could not read the default clock period from the base SDC, "
                            "so give min and max instead of scale"
                        )
                    lo, hi = (round(default_clock * s, 4) for s in pc.scale)  # type: ignore[union-attr]
                params.append(Param(pc.name, "clock", lo, hi, pc.step))
            else:
                params.append(Param(pc.name, pc.type, float(pc.min), float(pc.max), pc.step))  # type: ignore[arg-type]
        return cls(params, default_clock)

    def validate(self, settings: Any) -> tuple[dict[str, float | int], list[str]]:
        if not isinstance(settings, dict):
            return {}, [f"settings must be an object of name -> number, got {type(settings).__name__}"]
        clean: dict[str, float | int] = {}
        errors: list[str] = []
        for key, value in settings.items():
            p = self.params.get(key)
            if p is None:
                errors.append(f"unknown setting {key!r}; allowed: {', '.join(self.params)}")
                continue
            v, err = p.check(value)
            if err:
                errors.append(err)
            else:
                clean[key] = v  # type: ignore[assignment]
        return clean, errors

    def sample(self, rng: random.Random) -> dict[str, float | int]:
        return {name: p.sample(rng) for name, p in self.params.items()}

    def describe(self) -> list[dict[str, Any]]:
        out = []
        for p in self.params.values():
            d: dict[str, Any] = {"name": p.name, "type": "float" if p.kind == "clock" else p.kind,
                                 "min": p.lo, "max": p.hi}
            if p.step:
                d["step"] = p.step
            if p.kind == "clock":
                d["note"] = "clock period, in the SDC's own time unit"
                d["default"] = self.default_clock
            else:
                d["default"] = "the design's own value when omitted"
            out.append(d)
        return out
