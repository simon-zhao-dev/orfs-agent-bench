# orfs-agent-bench

**Does an LLM agent beat AutoTuner?** This repo measures it on OpenROAD-flow-scripts (ORFS):
an LLM agent, ORFS's own AutoTuner and random search each get the same search space, the same
run budget and the same score, and the report shows the best result each one found per run used.

- The agent drives the flow only through an **MCP server** (`run_flow`, `wait_for_runs`,
  `get_metrics`, `read_log`, `list_runs`, `describe_task`), so any MCP client can use it too.
- Every run, every rejected tool call and every agent's token use goes into one ledger
  (`bench_out/ledger.jsonl`). The report is built only from that file.
- Models are called through any OpenAI-compatible API. The default is OpenRouter, for cheap
  open-weight models.

## What is compared

| | Random search | AutoTuner | LLM agent |
|---|---|---|---|
| Search space | `[space]` in bench.toml | the same, exported with `autotuner-config` | the same, read from `describe_task` |
| Budget | `runs_per_trial` | set its sample count to the same number | enforced by the MCP server |
| Score | `objective.py` | `objective.py` (re-scored on import) | `objective.py` |
| Parallel runs | `max_parallel` | set the same limit | `max_parallel` |

The default score is AutoTuner's own (`effective clock period × 100 + DRC penalty`), so AutoTuner
is judged on the target it was built for. `area_at_timing` is the alternative: the smallest area
with timing met.

## 1. Try it without OpenROAD (5 minutes)

A fake flow with invented numbers lets you test the whole pipeline first.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                                   # 10 tests, all on the fake flow

python -m orfs_bench --config bench.demo.toml init-demo
python -m orfs_bench --config bench.demo.toml random --trials 2
export OPENROUTER_API_KEY=...            # https://openrouter.ai/keys
python -m orfs_bench --config bench.demo.toml agent --model <model id> --trials 1
python -m orfs_bench --config bench.demo.toml report     # demo_out/report.md and best_so_far.png
```

Use the exact model id from the model's OpenRouter page. The demo is also the cheapest way
to see whether a model handles the tools well before spending real flow time on it.

## 2. Set up the real flow (Windows: do everything inside WSL2)

1. Install WSL2 (Ubuntu) and Docker Desktop, and turn on Docker's WSL integration.
   Keep all files in the WSL file system (`~/...`), not under `/mnt/c`, or the flow is slow.
2. Clone ORFS. The tools come from the Docker image, so only the `flow` folder is needed:
   ```bash
   cd ~ && git clone --depth 1 https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts
   ```
3. Start a long-running container with the flow folder mounted. Check the current image tag
   in the ORFS docs ("Docker shell") or on Docker Hub (`openroad/orfs`):
   ```bash
   docker pull openroad/orfs:latest
   docker run -d --name orfs -u $(id -u):$(id -g) \
     -v ~/OpenROAD-flow-scripts/flow:/OpenROAD-flow-scripts/flow \
     openroad/orfs:latest sleep infinity
   ```
4. Run the design once by hand and **time it**. This number decides the design, budget and
   stop stage you can afford:
   ```bash
   time docker exec -i orfs bash -lc "source /OpenROAD-flow-scripts/env.sh && \
     cd /OpenROAD-flow-scripts/flow && make DESIGN_CONFIG=designs/sky130hd/gcd/config.mk"
   ```
   If `env.sh` is not there, look with `docker exec orfs ls /OpenROAD-flow-scripts` and fix
   `setup` in bench.toml (or set it to `""` if the tools are already on the PATH).
5. Check the config, then let it run the design once through this code:
   ```bash
   python -m orfs_bench check --dry-run   # paths, search space, the exact commands
   python -m orfs_bench check             # one real run; it must end with status "ok" and a score
   ```
   `check` also confirms three things this code assumes about your ORFS version: the
   `logs/<platform>/<design>/<variant>/` layout, that `util/genMetrics.py` accepts the same
   arguments AutoTuner passes it, and the metric keys in `metrics.py`. If the score is null,
   open the `metrics.json` it names and compare the keys.

With 8 cores and 32 GB, `threads_per_run = 4` and `max_parallel = 2` is a sensible start.

## 3. Run the experiment

Keep bench.toml unchanged for the whole experiment, so every method faces the same task.

```bash
python -m orfs_bench random --trials 3
python -m orfs_bench agent --model <model A id> --trials 3
python -m orfs_bench agent --model <model B id> --trials 3
```

Add each model's price under `[prices."<model id>"]` in bench.toml for the cost column.

**AutoTuner**, on the same space and budget:

```bash
python -m orfs_bench autotuner-config \
  -o ~/OpenROAD-flow-scripts/flow/designs/sky130hd/gcd/bench_autotuner.json
```

Then run AutoTuner inside the container as described in the ORFS docs ("Instructions for
AutoTuner with Ray"): tune mode, that JSON as its config, the same number of samples as
`runs_per_trial`, and at most `max_parallel` jobs at a time. Compare the generated JSON with
the design's own `autotuner.json` in the same folder; if your ORFS version spells a field
differently, follow the design's file. After each AutoTuner trial:

```bash
python -m orfs_bench import-autotuner --dir <the folder holding that trial's runs> --trial 1
```

This finds every `metrics.json` under the folder, keeps the first `runs_per_trial` by time,
scores them with this repo's objective and adds them to the ledger.

**Report:**

```bash
python -m orfs_bench report
```

- `bench_out/report.md`: per method, the median and spread of each trial's best score, runs
  needed to match random search, failed runs, invalid tool calls, tokens and cost.
- `bench_out/best_so_far.png`: best score found vs. runs used (line = median trial, band =
  best and worst trial).
- `bench_out/transcripts/`: what each agent wrote and called, turn by turn. Good material for
  the write-up.

## Fairness notes

- The agent's system prompt (`agent.py`) is the same for every model and contains no answers,
  only how to use the tools. Changing it changes the experiment, so note it in the write-up.
- Each method's budget counts failed runs too. A method that wastes runs on bad settings pays
  for it.
- LLMs vary from run to run, and so does random search. Three trials per method is the
  minimum; report the spread, not just the best trial.
- `stop_stage = "cts"` or `"route"` makes runs faster but scores an unfinished design.
  Whatever you pick, say so in the post.
- `gcd` is a tiny design. A win or a loss on it says little about large designs.

## Related work to cite

- ORFS AutoTuner: <https://openroad-flow-scripts.readthedocs.io/en/latest/user/InstructionsForAutoTuner.html>
- ORFS-agent, an LLM agent tuning ORFS parameters (UC San Diego): <https://arxiv.org/abs/2506.08332>
- MCP4EDA, an MCP server for the open-source RTL-to-GDSII flow: <https://arxiv.org/abs/2507.19570>
- AutoEDA, MCP-based LLM agents for EDA flows: <https://arxiv.org/abs/2508.01012>

## Layout

```
bench.toml            real-flow config (paths assume the setup above)
bench.demo.toml       fake-flow config for trying things out
src/orfs_bench/
  config.py           loads the TOML
  space.py            search space: validation, sampling, SDC clock rewrite
  flow.py             builds and runs the make and genMetrics commands
  metrics.py          reads metrics.json (same keys AutoTuner reads)
  objective.py        the score every method is judged by
  bench.py            one trial: budget, parallel runs, ledger entries
  mcp_server.py       the MCP tools
  agent.py            the LLM loop (OpenAI-compatible API, tools from the MCP server)
  baselines.py        random search
  autotuner_bridge.py AutoTuner search-space export and result import
  report.py           summary table, CSV and chart
  fake.py             the fake flow
tests/test_bench.py   tests on the fake flow, including the MCP server over stdio
```

Runs leave their results under the flow folder (`results/`, `logs/`, `reports/`, `objects/`
per variant). Delete old `FLOW_VARIANT` folders between experiments if disk space runs low.
