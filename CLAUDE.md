# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A benchmark asking "does an LLM agent beat AutoTuner?" on OpenROAD-flow-scripts (ORFS). Three methods (random search, ORFS AutoTuner, an LLM agent) get the same search space, run budget and score; the report compares best score found vs. runs used. README.md has the full user-facing setup (WSL2 + Docker `orfs` container for the real flow).

## Commands

```bash
pip install -e ".[dev]"                     # Python >= 3.11 (uses tomllib)
pytest                                      # all tests run on the fake flow: no OpenROAD, no API key
pytest tests/test_bench.py::test_mcp_over_stdio   # single test

# Whole pipeline on the fake flow (bench.demo.toml -> demo_flow/, demo_out/)
python -m orfs_bench --config bench.demo.toml init-demo
python -m orfs_bench --config bench.demo.toml random --trials 2
python -m orfs_bench --config bench.demo.toml agent --model <openrouter model id> --trials 1   # needs OPENROUTER_API_KEY
python -m orfs_bench --config bench.demo.toml report

# Real flow (default --config bench.toml)
python -m orfs_bench check --dry-run        # print paths, space and exact make/genMetrics commands
python -m orfs_bench check                  # one real run with the design's own settings
python -m orfs_bench serve --method X --trial N   # MCP server over stdio, for any MCP client
python -m orfs_bench autotuner-config -o <path>.json
python -m orfs_bench import-autotuner --dir <dir> --trial N
```

No linter or formatter is configured.

## Architecture

**Everything funnels through `BenchSession` (`bench.py`).** One session = one trial of one method. It owns the run budget (failed runs count), validates settings against `Space`, runs flows in a `ThreadPoolExecutor(max_parallel)`, scores via `objective.evaluate`, and writes every run and every rejected call to the ledger. The MCP tools, random search (`baselines.py`) and `check` all use it, so every method is limited and scored by identical code. Keep it that way: don't add a path that runs the flow or scores results outside `BenchSession` (except `autotuner_bridge.import_autotuner`, which re-scores AutoTuner's own `metrics.json` files with the same `evaluate`).

**The agent only sees MCP tools.** `agent.py` launches `python -m orfs_bench serve ...` as a stdio subprocess (`mcp.Client`), converts the server's tool list to OpenAI function-tool format, and loops against any OpenAI-compatible API (default OpenRouter). It tracks `budget_left` by parsing tool results, nudges up to 3 times if the model stops early, counts invalid tool calls, and writes `agent_usage` to the ledger plus a turn-by-turn transcript to `<out>/transcripts/`. Tests inject `server=build_server(session)` and a scripted `llm` instead.

**MCP server (`mcp_server.py`)** uses `mcp.server.mcpserver.MCPServer` (mcp SDK v2, `mcp>=2,<3`; client side is `mcp.Client`). Every tool returns a JSON string; mistakes return `{"ok": false, "error": ...}` rather than raising, and go through `BenchSession.reject` so they're counted in the ledger.

**Ledger is the single source of truth.** `<out_dir>/ledger.jsonl` (append-only, event types `run`, `invalid_call`, `agent_usage`). `report.py` builds everything from it alone; for each `(method, trial)` it keeps only the latest session, so re-running a trial supersedes the earlier one.

**Flow execution (`flow.py`).** `FlowRunner` builds `make DESIGN_CONFIG=... FLOW_VARIANT=<run_id> NUM_CORES=... <PARAM>=<value>...` wrapped in `timeout`, then `util/genMetrics.py` with the same arguments AutoTuner passes. `ShellExecutor` prefixes `exec_prefix` (e.g. `docker exec -i orfs`) and `bash -lc "<setup> && cd <flow_dir_exec> && cmd"`. Two path views exist: `flow_dir_host` (where this code reads logs/metrics and writes SDC copies) and `flow_dir_exec` (the same folder as the container sees it). Outputs land in ORFS's `logs|reports|results/<platform>/<design_dir_name>/<run_id>/`.

**Search space (`space.py`).** Params are `int`, `float` (optional `step` rounding) or a single `clock`. The clock is not a make variable: its range is the base SDC's period × `scale`, and each run gets a rewritten SDC copy under `<flow>/bench_sdc/<run_id>.sdc` passed as `SDC_FILE`. `read_clock_period`/`write_clock_period` handle both `set clk_period X` and `create_clock -period X` styles.

**Fake flow (`fake.py`).** With `fake = true` under `[flow]`, `FakeExecutor` parses the make command, writes stage logs and a synthetic `metrics.json` (deterministic per command via hash jitter), and fails global placement when `PLACE_DENSITY < util/100 + 0.05`, giving tests a realistic failure + `read_log` path.

**Metrics & score.** `metrics.py` reads the same keys AutoTuner reads (keys can differ across ORFS versions; `check` exists to catch that). `objective.py`: `autotuner` = AutoTuner's default score (`eff_clk*100 + eff_clk/10*drc`, `eff_clk = period - worst_slack`); `area_at_timing` = instance area only if slack ≥ 0 and no DRC. Lower is always better; `None` = no usable result. DRC is ignored when `stop_stage != "finish"`.

## Experiment-integrity constraints

- `SYSTEM_PROMPT` in `agent.py` is identical for every model and must contain no tuning hints; changing it changes the experiment.
- Keep `bench.toml` unchanged across all methods within one experiment.
- `autotuner_bridge.autotuner_space` must export exactly the same space as `[space]`.
- `tests/test_mcp_over_stdio` asserts the demo config's own budget (12); the `cfg` fixture copies `bench.demo.toml` into `tmp_path` and overrides `runs_per_trial = 6` in memory.
