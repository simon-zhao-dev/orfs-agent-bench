# orfs-agent-bench

**Does an LLM agent beat AutoTuner?** This repo measures it on OpenROAD-flow-scripts (ORFS).
An LLM agent, ORFS's own AutoTuner and random search each get the same search space, the same
run budget and the same score. The report shows the best result each one found after every run.

- The agent drives the flow only through an **MCP server** (`describe_task`, `run_flow`,
  `wait_for_runs`, `get_metrics`, `read_log`, `list_runs`), so any MCP client can use it.
- Every run, every rejected tool call and every agent's token use goes into one ledger
  (`bench_out/ledger.jsonl`). The report is built only from that file.
- Models are called through any OpenAI-compatible API. The default is OpenRouter, for cheap
  open-weight models.

Write-up: [Does an LLM agent beat OpenROAD's AutoTuner? I measured it](REPLACE-WITH-BLOG-POST-LINK)

## Results: Experiment 1 (`gcd`, sky130hd)

20 runs per trial, 3 trials per method, at most 2 runs at a time. Score: AutoTuner's default
(effective clock period × 100 + DRC penalty; lower is better). The design's own settings score 231.17.

| Method | Median best | Better than defaults | Best trial | Worst trial | Model cost per trial |
|---|---|---|---|---|---|
| Qwen3.6 27B agent | 225.51 | 2.45% | 224.54 | 226.22 | about $0.05 |
| gpt-oss-120b agent | 226.31 | 2.10% | 226.25 | 227.67 | under $0.01 |
| AutoTuner | 227.67 | 1.51% | 224.41 | 229.69 | none |
| Random search | 227.92 | 1.41% | 225.05 | 228.43 | none |

![Best score found vs. runs used](results/exp1-gcd/best_so_far.png)

![Each trial's best score after 20 runs](results/exp1-gcd/best_per_trial.png)

What it shows:

- **The agents were more consistent and got there sooner.** All six agent trials ended between
  224.5 and 227.7. After 10 runs, the agents' typical best was 227.7–228.1, against 229.7 for
  AutoTuner and 230.8 for random search.
- **They did not find a better optimum.** AutoTuner's luckiest trial (224.41) was the best result
  overall. With 3 trials per method and overlapping ranges, the end-of-budget difference is
  suggestive, not proven.
- **The design has little room to improve** (about 2%), so a larger design is the next step.

Raw data, transcripts and the AutoTuner search space used are in `results/exp1-gcd/`. A first
version that tuned `PLACE_DENSITY` directly is kept in `results/pilot-gcd-density/` (30% of its
random-search runs failed, and AutoTuner cannot tune that setting).

## What is compared

| | Random search | AutoTuner | LLM agent |
|---|---|---|---|
| Search space | `[space]` in bench.toml | the same, exported with `autotuner-config` | the same, read from `describe_task` |
| Budget | `runs_per_trial` | `--samples` set to the same number | enforced by the MCP server |
| Score | `objective.py` | `objective.py` (re-scored on import) | `objective.py` |
| Parallel runs | `max_parallel` | `--jobs` set to the same number | `max_parallel` |

The search space uses three of the settings, with the same ranges, from ORFS's own AutoTuner
example for `gcd` (`flow/designs/sky130hd/gcd/autotuner.json`):

| Setting | Range |
|---|---|
| `CORE_UTILIZATION` | 20–50 (whole numbers) |
| `PLACE_DENSITY_LB_ADDON` | 0.0–0.2 |
| Clock period (`_SDC_CLK_PERIOD` in AutoTuner) | 0.8–5.0 ns |

Use `PLACE_DENSITY_LB_ADDON`, not `PLACE_DENSITY`: AutoTuner only tunes variables marked
`tunable` in `flow/scripts/variables.yaml`, and `PLACE_DENSITY` is not one of them.

## 1. Try it without OpenROAD (5 minutes)

A fake flow with invented numbers lets you test the whole pipeline first.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                                   # 12 tests, all on the fake flow

python -m orfs_bench --config bench.demo.toml init-demo
python -m orfs_bench --config bench.demo.toml random --trials 2
export OPENROUTER_API_KEY=...            # https://openrouter.ai/keys
python -m orfs_bench --config bench.demo.toml agent --model <model id> --trials 1
python -m orfs_bench --config bench.demo.toml report     # demo_out/report.md and charts
```

Use the exact model id from the model's OpenRouter page. The demo is also the cheapest way to
check that a model handles the tools before spending real flow time on it.

## 2. Set up the real flow (Windows: everything inside WSL2)

1. Install Ubuntu in WSL2 (`wsl --install -d Ubuntu-24.04`) and Docker Desktop. In Docker
   Desktop, turn on WSL integration for that Ubuntu. Keep all files in the WSL file system
   (`~/...`), not under `/mnt/c`, or the flow is slow.
   - If `docker` says `permission denied ... docker.sock`, run
     `sudo usermod -aG docker $USER`, then `wsl --shutdown` in PowerShell, and reopen Ubuntu.
2. Clone ORFS. The tools come from the Docker image, so only its `flow` folder is used:
   ```bash
   cd ~ && git clone --depth 1 https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts
   ```
3. Start a long-running container with the flow folder mounted:
   ```bash
   docker pull openroad/orfs:latest
   docker run -d --name orfs -u $(id -u):$(id -g) \
     -v ~/OpenROAD-flow-scripts/flow:/OpenROAD-flow-scripts/flow \
     openroad/orfs:latest sleep infinity
   ```
   After a restart, bring it back with `docker start orfs`. Never `docker rm` it unless you
   mean to set it up again. Ray (used by AutoTuner) runs faster if you add `--shm-size=4g`
   to the `docker run` command.
4. Run the design once by hand and **time it**. This decides the budget you can afford:
   ```bash
   time docker exec -i orfs bash -lc "source /OpenROAD-flow-scripts/env.sh && \
     cd /OpenROAD-flow-scripts/flow && make DESIGN_CONFIG=designs/sky130hd/gcd/config.mk"
   ```
   `gcd` takes about 50 seconds on an 8-core PC.
5. Check the config, then let it run the design once through this code. This also records the
   baseline score that the report and charts compare against:
   ```bash
   python -m orfs_bench check --dry-run   # paths, search space, the exact commands
   python -m orfs_bench check             # one real run; must end with status "ok" and a score
   ```

**Set the clock range from a real run.** `gcd`'s own target is 1.1 ns, but it actually runs at
about 2.3 ns. A range around the target alone would contain only settings the design can never
meet, so check the effective clock period in `check`'s output before choosing a range.

## 3. Run the experiment

Keep bench.toml unchanged for the whole experiment, so every method faces the same task.
Run one method at a time, so they don't compete for CPU.

```bash
python -m orfs_bench random --trials 3
python -m orfs_bench agent --model qwen/qwen3.6-27b --trials 3
python -m orfs_bench agent --model openai/gpt-oss-120b --trials 3
```

Add each model's price under `[prices."<model id>"]` in bench.toml for the cost column. Check it
against your OpenRouter activity page afterwards: the price depends on which provider served
the call.

### AutoTuner

Export the search space into the design's folder (in WSL):

```bash
python -m orfs_bench autotuner-config \
  -o ~/OpenROAD-flow-scripts/flow/designs/sky130hd/gcd/bench_autotuner.json
```

Install AutoTuner's Python packages once, inside the container. Run `docker exec -it orfs bash`
on its own first; then:

```bash
python3 -m venv ~/autotuner_env
~/autotuner_env/bin/pip install -r /OpenROAD-flow-scripts/tools/AutoTuner/requirements.txt
```

The environment lives in the container's home folder because `tools/AutoTuner` inside the image
may not be writable. It survives `docker stop` and `docker start`, but not `docker rm`.

Run three trials, each with its own seed (inside the container):

```bash
source ~/autotuner_env/bin/activate
mkdir -p ~/.local/shared-data/autotuner
cd /OpenROAD-flow-scripts/tools/AutoTuner
for t in 1 2 3; do
  PYTHONPATH=src python3 -m autotuner.distributed --design gcd --platform sky130hd \
    --config ../../flow/designs/sky130hd/gcd/bench_autotuner.json \
    --experiment bench-t$t --jobs 2 tune --seed $t --samples 20
done
```

Things that went wrong and are worth knowing:

- **Give each trial its own seed** (`--seed` goes after `tune`). Without it, every trial proposes
  the same settings, so three trials are really one.
- **Don't use `--work-dir`.** It moves the flow's output, but AutoTuner's metrics step still reads
  the default folders, so every run scores the placeholder `9e+99`.
- **Whole-number settings need `"step": 1`.** AutoTuner reads step 0 as "constant" for an int
  (and as "continuous" for a float). `autotuner-config` writes this correctly.
- `PYTHONPATH=src` runs AutoTuner from its folder without installing it as a package.

Then import each trial (in WSL). This finds every `metrics.json` under the trial's folder, keeps
the first `runs_per_trial` by time, scores them with this repo's objective and adds them to
the ledger:

```bash
for t in 1 2 3; do
  python -m orfs_bench import-autotuner \
    --dir ~/OpenROAD-flow-scripts/flow/logs/sky130hd/gcd/bench-t$t-tune --trial $t
done
```

### Report

```bash
python -m orfs_bench report
```

- `bench_out/report.md`: per method, the median and spread of each trial's best score, the gain
  over the design's own settings, runs needed to match random search, failed runs, invalid
  tool calls, tokens and cost.
- `bench_out/best_so_far.png`: best score found vs. runs used (line = median trial, band = best
  and worst trial), zoomed in near the design's own settings.
- `bench_out/best_per_trial.png`: each trial's final best, one row per method.
- `bench_out/transcripts/`: what each agent wrote, reasoned and called, turn by turn.

The ledger keeps everything; the report uses only the latest session of each method and trial,
so rerunning a trial replaces it in the report without deleting the old one. Give each design
its own output folder (`[output] dir` in its own config file), because the report tells trials
apart by method and trial number only.

On Windows, open a result from WSL with `explorer.exe "$(wslpath -w bench_out/best_so_far.png)"`.

## Fairness notes

- The agent's system prompt (`agent.py`) is the same for every model and contains no answers,
  only how to use the tools. Changing it changes the experiment.
- The model's reasoning is passed back to it unchanged on the next turn, as OpenRouter
  recommends for tool use. This applies to every model alike.
- Each method's budget counts failed runs too.
- The agents chose to spend their first run on the design's own settings. AutoTuner and random
  search start from random settings. That is a legitimate strategy, but it explains part of the
  agents' early lead.
- LLMs vary from run to run, and so does random search. Report the spread, not just the best trial.
- `gcd` is a tiny design. A win or a loss on it says little about large designs.

## Related work

- ORFS AutoTuner: <https://openroad-flow-scripts.readthedocs.io/en/latest/user/InstructionsForAutoTuner.html>
- ORFS-agent, an LLM agent tuning ORFS parameters (UC San Diego): <https://arxiv.org/abs/2506.08332>
- MCP4EDA, an MCP server for the open-source RTL-to-GDSII flow: <https://arxiv.org/abs/2507.19570>
- AutoEDA, MCP-based LLM agents for EDA flows: <https://arxiv.org/abs/2508.01012>

## Layout

```
bench.toml            real-flow config
bench.demo.toml       fake-flow config for trying things out
results/              committed snapshots of finished experiments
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
  report.py           summary table, CSV and charts
  fake.py             the fake flow
tests/test_bench.py   tests on the fake flow, including the MCP server over stdio
```

Runs leave their results under the flow folder (`logs/`, `results/`, `reports/`, `objects/`
per variant). Delete old variant folders between experiments if disk space runs low.

## License

MIT. See [LICENSE](LICENSE).
