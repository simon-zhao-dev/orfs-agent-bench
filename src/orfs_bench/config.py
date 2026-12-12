"""Load bench.toml into plain dataclasses."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# stop_stage -> (make target, stage name inside metrics.json)
STOP_STAGES: dict[str, tuple[str | None, str]] = {
    "finish": (None, "finish"),
    "route": ("route", "detailedroute"),
    "cts": ("cts", "cts"),
}

OBJECTIVES = ("autotuner", "area_at_timing")


@dataclass
class FlowConfig:
    flow_dir_host: Path
    flow_dir_exec: str
    exec_prefix: list[str]
    setup: str
    platform: str
    design: str
    design_dir_name: str
    design_config: str
    base_sdc: str
    threads_per_run: int
    max_parallel: int
    run_timeout_s: int
    stop_stage: str
    fake: bool = False


@dataclass
class ParamConfig:
    name: str
    type: str  # int | float | clock
    min: float | None = None
    max: float | None = None
    step: float | None = None
    scale: tuple[float, float] | None = None


@dataclass
class AgentConfig:
    base_url: str = "https://openrouter.ai/api/v1"
    api_key_env: str = "OPENROUTER_API_KEY"
    max_turns: int = 80
    temperature: float | None = None
    max_tool_result_chars: int = 6000


@dataclass
class BenchConfig:
    path: Path
    flow: FlowConfig
    space: list[ParamConfig]
    objective: str
    runs_per_trial: int
    trials: int
    agent: AgentConfig
    prices: dict[str, tuple[float, float]] = field(default_factory=dict)
    out_dir: Path = Path("bench_out")


class ConfigError(ValueError):
    pass


def _resolve(base: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def load_config(path: str | Path) -> BenchConfig:
    path = Path(path).resolve()
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    base = path.parent

    fl = raw.get("flow", {})
    try:
        host = _resolve(base, fl["flow_dir_host"])
        flow = FlowConfig(
            flow_dir_host=host,
            flow_dir_exec=fl.get("flow_dir_exec") or str(host),
            exec_prefix=list(fl.get("exec_prefix", [])),
            setup=fl.get("setup", ""),
            platform=fl["platform"],
            design=fl["design"],
            design_dir_name=fl.get("design_dir_name", fl["design"]),
            design_config=fl["design_config"],
            base_sdc=fl["base_sdc"],
            threads_per_run=int(fl.get("threads_per_run", 4)),
            max_parallel=int(fl.get("max_parallel", 2)),
            run_timeout_s=int(fl.get("run_timeout_s", 1800)),
            stop_stage=fl.get("stop_stage", "finish"),
            fake=bool(fl.get("fake", False)),
        )
    except KeyError as e:
        raise ConfigError(f"[flow] is missing {e.args[0]!r}") from None
    if flow.stop_stage not in STOP_STAGES:
        raise ConfigError(f"stop_stage must be one of {sorted(STOP_STAGES)}")
    if flow.max_parallel < 1:
        raise ConfigError("max_parallel must be at least 1")

    space: list[ParamConfig] = []
    for name, p in raw.get("space", {}).items():
        kind = p.get("type")
        if kind not in ("int", "float", "clock"):
            raise ConfigError(f"space.{name}: type must be int, float or clock")
        scale = tuple(p["scale"]) if "scale" in p else None
        if kind == "clock" and scale is None and ("min" not in p or "max" not in p):
            raise ConfigError(f"space.{name}: a clock needs scale = [lo, hi] or min and max")
        if kind != "clock" and ("min" not in p or "max" not in p):
            raise ConfigError(f"space.{name}: needs min and max")
        space.append(ParamConfig(name, kind, p.get("min"), p.get("max"), p.get("step"), scale))
    if not space:
        raise ConfigError("[space] is empty")
    if sum(1 for p in space if p.type == "clock") > 1:
        raise ConfigError("only one clock parameter is supported")

    obj = raw.get("objective", {}).get("kind", "autotuner")
    if obj not in OBJECTIVES:
        raise ConfigError(f"objective.kind must be one of {OBJECTIVES}")

    bud = raw.get("budget", {})
    ag = raw.get("agent", {})
    agent = AgentConfig(
        base_url=ag.get("base_url", AgentConfig.base_url),
        api_key_env=ag.get("api_key_env", AgentConfig.api_key_env),
        max_turns=int(ag.get("max_turns", AgentConfig.max_turns)),
        temperature=ag.get("temperature"),
        max_tool_result_chars=int(ag.get("max_tool_result_chars", AgentConfig.max_tool_result_chars)),
    )
    prices = {
        model: (float(v["input_per_m"]), float(v["output_per_m"]))
        for model, v in raw.get("prices", {}).items()
    }
    out_dir = _resolve(base, raw.get("output", {}).get("dir", "bench_out"))

    return BenchConfig(
        path=path,
        flow=flow,
        space=space,
        objective=obj,
        runs_per_trial=int(bud.get("runs_per_trial", 20)),
        trials=int(bud.get("trials", 3)),
        agent=agent,
        prices=prices,
        out_dir=out_dir,
    )
