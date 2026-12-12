# Results (autotuner score, lower is better, budget 20 runs)

Design's own settings score 231.17 (the latest `check` run).

| method | trials | median_best_score | vs_default_pct | best_score | worst_trial_best | runs_to_match_random | trials_matching_random | failed_runs_pct | invalid_calls_per_trial | tokens_per_trial | cost_per_trial_usd | flow_hours_total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| random | 1 | 230.733 | 0.19 | 230.733 | 230.733 | 5 | 1/1 | 35 | 0 |  |  | 0.28 |
| agent-qwen3_6-27b | 3 | 226.306 | 2.1 | 225.835 | 226.683 | 5 | 3/3 | 3.3 | 0 | 215583 | 0.0689 | 0.89 |

- median_best_score: the median, across trials, of each trial's best score.
- vs_default_pct: how much better median_best_score is than the design's own settings (positive = better).
- runs_to_match_random: median number of runs a method needed to reach random search's median final score (trials that never reached it are left out; see trials_matching_random).
- invalid_calls_per_trial: tool calls rejected for bad arguments, unknown tools or unknown run ids.
- Best-so-far values per run are in best_so_far.csv; the chart is best_so_far.png.
