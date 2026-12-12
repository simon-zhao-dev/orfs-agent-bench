"""Command line: python -m orfs_bench <command> --config bench.toml"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
from pathlib import Path

from .bench import BenchSession, load_space, make_runner, safe_name
from .config import ConfigError, load_config


def _err(*a: object) -> None:
    print(*a, file=sys.stderr)


def cmd_init_demo(args: argparse.Namespace) -> None:
    from .fake import create_demo_flow
    cfg = load_config(args.config)
    if not cfg.flow.fake:
        sys.exit("init-demo only works with a config that has fake = true under [flow].")
    create_demo_flow(cfg.flow.flow_dir_host, cfg.flow.platform, cfg.flow.design)
    print(f"Fake flow folder ready at {cfg.flow.flow_dir_host}")


def cmd_check(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    f = cfg.flow
    print(f"Config:      {cfg.path}")
    print(f"Flow folder: {f.flow_dir_host}  (as the flow sees it: {f.flow_dir_exec})")
    for label, rel in (("Design config", f.design_config), ("Base SDC", f.base_sdc)):
        p = f.flow_dir_host / rel
        print(f"{label + ':':13}{p}  {'OK' if p.exists() else 'NOT FOUND'}")
    try:
        space = load_space(cfg)
    except (OSError, ValueError) as e:
        sys.exit(f"\nCannot build the search space: {e}\n"
                 "Check flow_dir_host and base_sdc in the config (the base SDC must exist on this machine).")
    print(f"Default clock period read from the SDC: {space.default_clock}")
    print("Search space:")
    for d in space.describe():
        print("  ", json.dumps(d))
    runner = make_runner(cfg, space)
    print("\nOne run would execute:")
    print("  ", " ".join(runner.executor.full_command(runner.make_command("check-r01", {}, None)))
          if hasattr(runner.executor, "full_command") else runner.make_command("check-r01", {}, None))
    print("then:\n  ", runner.metrics_command("check-r01"))
    if args.dry_run:
        return
    print(f"\nRunning the design once with its own settings (up to {f.run_timeout_s} s)...")
    s = BenchSession(cfg, "check", 0, runner=runner, budget=1)
    res = s.submit({})
    out = s.wait([res["run_id"]])["runs"][0]
    s.close()
    print(json.dumps(out, indent=2))
    if out["status"] != "ok":
        print(f"\nThe run did not finish cleanly. Look at {cfg.out_dir / 'runs' / out['run_id'] / 'make.log'}")
        logs = runner.stage_logs(out["run_id"])
        print("Stage logs found:", [p.name for p in logs] or "none (check design_dir_name and paths)")


def cmd_serve(args: argparse.Namespace) -> None:
    from .mcp_server import serve
    cfg = load_config(args.config)
    serve(BenchSession(cfg, args.method, args.trial, session=args.session))


def _trials(cfg, args) -> range:  # type: ignore[no-untyped-def]
    n = args.trials or cfg.trials
    return range(args.first_trial, args.first_trial + n)


def cmd_random(args: argparse.Namespace) -> None:
    from .baselines import run_random
    cfg = load_config(args.config)
    for t in _trials(cfg, args):
        print(f"Random search, trial {t} ({cfg.runs_per_trial} runs)")
        s = run_random(cfg, t)
        best = s.best()
        print(f"  best: {best.summary() if best else 'no successful run'}")


def cmd_agent(args: argparse.Namespace) -> None:
    from .agent import run_agent
    cfg = load_config(args.config)
    method = safe_name(args.label or "agent-" + args.model.split("/")[-1])
    for t in _trials(cfg, args):
        session = secrets.token_hex(2)
        print(f"Agent {method} ({args.model}), trial {t}")
        usage = asyncio.run(run_agent(cfg, args.model, method, t, session))
        print(f"  done: {usage['turns']} turns, {usage['prompt_tokens']} + {usage['completion_tokens']} tokens, "
              f"{usage['invalid_tool_calls']} invalid tool calls")


def cmd_autotuner_config(args: argparse.Namespace) -> None:
    from .autotuner_bridge import autotuner_space
    cfg = load_config(args.config)
    data = autotuner_space(cfg, load_space(cfg))
    text = json.dumps(data, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n")
        print(f"Wrote {args.output}")
    else:
        print(text)


def cmd_import_autotuner(args: argparse.Namespace) -> None:
    from .autotuner_bridge import import_autotuner
    cfg = load_config(args.config)
    rows = import_autotuner(cfg, load_space(cfg), Path(args.dir), args.trial,
                            limit=args.limit or cfg.runs_per_trial)
    scored = [r["score"] for r in rows if r["score"] is not None]
    print(f"Imported {len(rows)} AutoTuner runs as trial {args.trial}; best score {min(scored) if scored else None}")


def cmd_report(args: argparse.Namespace) -> None:
    from .report import build_report, write_report
    cfg = load_config(args.config)
    rep = build_report(cfg)
    for p in write_report(cfg, rep):
        print(f"Wrote {p}")
    print((cfg.out_dir / "report.md").read_text())


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="orfs_bench", description="LLM agent vs. AutoTuner vs. random search on ORFS")
    p.add_argument("--config", default="bench.toml")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-demo", help="create the fake flow folder for a demo config")
    c = sub.add_parser("check", help="check paths and run the design once with its own settings")
    c.add_argument("--dry-run", action="store_true", help="only print what would run")

    s = sub.add_parser("serve", help="run the MCP server over stdio for one trial")
    s.add_argument("--method", default="mcp-client")
    s.add_argument("--trial", type=int, default=1)
    s.add_argument("--session", default=None)

    for name, helptext in (("random", "random-search baseline"), ("agent", "LLM agent")):
        a = sub.add_parser(name, help=helptext)
        a.add_argument("--trials", type=int, default=None, help="default: [budget] trials in the config")
        a.add_argument("--first-trial", type=int, default=1)
        if name == "agent":
            a.add_argument("--model", required=True, help="model id, e.g. as listed on OpenRouter")
            a.add_argument("--label", default=None, help="method name in the results (default: agent-<model>)")

    at = sub.add_parser("autotuner-config", help="write AutoTuner's search-space JSON from this config")
    at.add_argument("-o", "--output", default=None)
    im = sub.add_parser("import-autotuner", help="score AutoTuner's runs and add them to the results")
    im.add_argument("--dir", required=True, help="folder holding the AutoTuner trials' metrics.json files")
    im.add_argument("--trial", type=int, required=True)
    im.add_argument("--limit", type=int, default=None, help="default: the run budget")
    sub.add_parser("report", help="write report.md, best_so_far.csv and best_so_far.png")

    args = p.parse_args(argv)
    handlers = {
        "init-demo": cmd_init_demo, "check": cmd_check, "serve": cmd_serve, "random": cmd_random,
        "agent": cmd_agent, "autotuner-config": cmd_autotuner_config,
        "import-autotuner": cmd_import_autotuner, "report": cmd_report,
    }
    try:
        handlers[args.cmd](args)
    except ConfigError as e:
        sys.exit(f"Config problem: {e}")
