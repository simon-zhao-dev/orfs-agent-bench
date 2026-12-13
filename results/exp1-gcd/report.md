# Results (autotuner score, lower is better, budget 20 runs)

Design's own settings score 231.17 (the latest `check` run).

| method | trials | median_best_score | vs_default_pct | best_score | worst_trial_best | runs_to_match_random | trials_matching_random | failed_runs_pct | invalid_calls_per_trial | tokens_per_trial | cost_per_trial_usd | flow_hours_total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| random | 3 | 227.917 | 1.41 | 225.046 | 228.425 | 14.5 | 2/3 | 3.3 | 0 |  |  | 0.84 |
| autotuner | 3 | 227.674 | 1.51 | 224.408 | 229.688 | 11.5 | 2/3 | 0 | 0 |  |  | 0 |
| agent-gpt-oss-120b | 3 | 226.306 | 2.1 | 226.248 | 227.666 | 14 | 3/3 | 1.7 | 0 | 116179 | 0.0038 | 0.87 |
| agent-qwen3_6-27b | 3 | 225.508 | 2.45 | 224.535 | 226.217 | 10 | 3/3 | 0 | 0 | 159574 | 0.0518 | 0.91 |

- median_best_score: the median, across trials, of each trial's best score.
- vs_default_pct: how much better median_best_score is than the design's own settings (positive = better).
- runs_to_match_random: median number of runs a method needed to reach random search's median final score (trials that never reached it are left out; see trials_matching_random).
- invalid_calls_per_trial: tool calls rejected for bad arguments, unknown tools or unknown run ids.
- Best-so-far values per run are in best_so_far.csv; the chart is best_so_far.png.
