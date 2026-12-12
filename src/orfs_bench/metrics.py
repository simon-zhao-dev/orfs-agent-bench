"""Read the METRICS2.1 file that ORFS's util/genMetrics.py writes.

The file maps a stage name ("floorplan", "detailedroute", "finish", ...) to a dict of
metric keys. Keys used here are the ones ORFS's own AutoTuner reads.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None  # "ERR", "N/A", ""
    return None


def _clock_from_details(details: Any) -> float | None:
    # e.g. ["core_clock: 10.0000"] — AutoTuner takes the second whitespace-separated token
    if isinstance(details, list) and details:
        first = str(details[0])
        parts = first.split()
        if len(parts) > 1 and _num(parts[1]) is not None:
            return _num(parts[1])
        m = _NUM.findall(first)
        return float(m[-1]) if m else None
    return None


@dataclass
class Metrics:
    clk_period: float | None = None
    worst_slack: float | None = None
    total_power: float | None = None
    instance_area: float | None = None
    core_area: float | None = None
    die_area: float | None = None
    core_util: float | None = None
    final_util: float | None = None
    drc_errors: float | None = None
    wirelength: float | None = None

    def to_dict(self) -> dict[str, float | None]:
        return asdict(self)


def parse_metrics(data: dict[str, Any], final_stage: str) -> Metrics:
    m = Metrics()
    for stage, values in data.items():
        if not isinstance(values, dict):
            continue
        if stage == "constraints":
            m.clk_period = _clock_from_details(values.get("clocks__details"))
        if stage == "floorplan":
            m.core_util = _num(values.get("design__instance__utilization"))
        if stage == "detailedroute":
            m.drc_errors = _num(values.get("route__drc_errors"))
            m.wirelength = _num(values.get("route__wirelength"))
        if stage == final_stage:
            m.worst_slack = _num(values.get("timing__setup__ws"))
            m.total_power = _num(values.get("power__total"))
            m.final_util = _num(values.get("design__instance__utilization"))
            m.instance_area = _num(values.get("design__instance__area"))
            m.core_area = _num(values.get("design__core__area"))
            m.die_area = _num(values.get("design__die__area"))
    return m


def load_metrics(path: Path, final_stage: str) -> Metrics | None:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return parse_metrics(data, final_stage)
