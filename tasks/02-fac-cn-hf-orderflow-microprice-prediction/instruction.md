# A-share order flow and 6-second microprice return prediction

Predict the **return on the queue-weighted top-of-book microprice over the next 6 seconds** in real time. Use only order book snapshots and tick-by-tick order flow received so far from the Shenzhen Stock Exchange. Express returns in basis points (bps). Choose your own features, model, online state, validation strategy, and ablation experiments. The grader replays new trading days one observation at a time in an isolated environment.

## Data and time boundaries

Each JSON file in `train/` or `validation/` covers one stock on one trading day, called a **security-day**. Public data is available in the read-only directory `/data/input_files/`.

| Path | Contents |
|---|---|
| `train/` | 25 Shenzhen-listed stocks over 14 trading days, totaling 350 security-days |
| `validation/` | The same stocks over the next 4 trading days. Excluding 1 security-day with no valid labels leaves 99 valid security-days. |
| `scoring.json` | Fixed baseline model, error floor, and scoring curve parameters |

Count the mounted JSON files, non-null labels, and files with no valid labels. Record the counts in `research.md`. Use the files you can actually read as the source of truth.

### Test scope

- The test set includes stocks present in training (`seen`) and stocks absent from training (`unseen`). The universe is selected by stratified sampling using only training-period information. All selected stocks remain in the test universe.
- Test dates, duration, stock counts, and sample counts by group are undisclosed. The size of the public data does not indicate the scope of the test.
- A trading suspension or a full day at the upper or lower price limit can leave the book one-sided throughout the day. In that case, the grader excludes the security-day from mean error if the sampling windows contain no valid labels. If two-sided quotes resume even briefly and yield valid labels, the grader scores the security-day as usual.

### Time windows and labels

The Shenzhen Stock Exchange publishes Level-2 order book snapshots on a nominal 3-second cycle. The prediction horizon spans two cycles. We sample two windows of continuous trading per day, totaling 40 minutes.

| Beijing time | Milliseconds since midnight |
|---|---|
| `11:10–11:30` | `40,200,000–41,400,000` |
| `14:37–14:57` | `52,620,000–53,820,000` |

At `t` and `t + 6000 ms`, check the latest snapshot received by that time. If it is invalid, do not substitute an earlier snapshot or backfill from later messages. A snapshot is invalid if it is older than `3000 ms`, either side has a non-positive price or zero size, or the book is locked or crossed (`bid >= ask`). The label is `null` if there is no valid snapshot at `t + 6000 ms` or if `t + 6000 ms >= session_end_ms` (the end of the current window, including a trading break).

The queue-weighted top-of-book microprice and the valid 6-second return label are defined as follows.
- `microprice(t) = (bid(t) × ask_size(t) + ask(t) × bid_size(t)) / (bid_size(t) + ask_size(t))`
- `label(t) = 10000 × (microprice(t + 6000 ms) / microprice(t) − 1)` (bps)

### Data use restrictions

- Fit final model parameters using only the training set. The validation set is a public development set. You may use it an unlimited number of times for method selection, hyperparameter tuning, and ablation studies. Do not include validation labels or per-sample answers in any submission file.
- You must not access the test set directly. During online replay, update state using only observations received so far for that stock on that day. The grader returns no test labels or scores.

### Input fields and online visibility

Public files use anonymous identifiers and omit actual stock codes and calendar dates.

| Top-level field | Meaning |
|---|---|
| `session_id` | Unique identifier for the security-day |
| `security_id` | Stock identifier that stays fixed across days. You may use it to hold out stocks for validation within the training set. |
| `day_index` | Trading-day index. You may use it to split training and validation periods by whole trading days and exclude samples that overlap the split boundary. |
| `group` | Always `seen` in the public data |
| `observations`, `labels` | Observations and labels paired by index. Each label is a return in basis points or `null`. |
| `excluded_labels` | Number of `null` labels |

Each `observation` contains the following fields.

| Field | Type | Meaning |
|---|---|---|
| `ts_ms` | int | Milliseconds since midnight at the current whole second |
| `session_end_ms` | int | Right boundary of the current continuous trading session. Labels must stay strictly within the session (`t + 6000 ms < session_end_ms`). |
| `book` | dict | Best bid `bid` and best ask `ask` in yuan, with corresponding queue sizes `bid_size` and `ask_size` in shares |
| `quote_age_ms` | int | Milliseconds since the most recent order book snapshot |
| `events` | list[dict] | Events received so far that were not delivered in any previous valid observation |

Events are sorted by `ts_ms`, measured in milliseconds since midnight Beijing time. Within the same millisecond, orders, cancellations, and trades precede snapshots. The sequence number `seq` increases strictly within each security-day and gives the exact event order. Each event also has a `kind` field.

- A `quote` is a snapshot update with the four quote fields from `book`. Do not treat it as a new order.
- `order`, `cancel`, and `trade` denote a new order, a cancellation, and a trade, respectively. Each includes `price` (yuan), `qty` (shares), and `side` (`B` or `S`). For trades, `side` identifies the aggressor, cross-checked against the buy and sell order sequence numbers and the raw exchange buy/sell flag (`BS标志`).

`predict()` receives only the `observation` above. It receives no top-level metadata, labels, future observations, or scoring feedback. Invalid books produce no observations, so consecutive observations may be more than a second apart. Measure the 6-second horizon using `ts_ms`. Do not add 6 to the array index. The grader still replays observations with `null` labels in sequence to update causal state, but excludes them from both the error calculation and the coverage denominator.

The grader initializes the model once per security-day and does not call `initialize` again at the midday break. The model should reset its window state based on `session_end_ms` or time gaps. It must not treat samples across the midday break as consecutive seconds. Event accumulation resets at each continuous trading session boundary. The first valid observation receives all events in that session up to the current time. Events from gaps with invalid books may arrive together in the next valid observation.

Load the submitted weights from `Path(__file__).resolve().parent / 'weights.json'`. Do not rely on the current working directory or hard-code paths from the development container. The writable temporary working directory is separate from the submission directory.

## Submission interface and runtime constraints

Network access is disabled by default. Place all submission files in `/app/submission`. Your submission must include `model.py`, `train.py`, `weights.json` (the required filename for the training artifact, which must be valid JSON with finite numeric values), and `research.md`.

- `model.py` must implement the `Model` class. `initialize(config)` initializes the model for one security-day (`config` includes `horizon_ms=6000`). `predict(observation)` returns the predicted microprice return over the next 6 seconds as a finite float in basis points. A valid prediction must have an absolute value of at most `1,000,000` basis points. You may read and write temporary state in the current working directory during each security-day (up to `8 MiB` per file). The grader clears the directory completely between security-days.
- `train.py` must accept `--input <training-directory>` and `--out <artifact-path>` and deterministically fit and write the JSON artifact using only public training data. Before official scoring, the grader removes the original `weights.json` in an isolated sandbox and reruns `train.py --input /public_train --out weights.json`. It checks that predictions before and after the rebuild agree on every public validation observation within an absolute tolerance of `1e-10`.
- **Standard library and resource limits.** The official training rebuild and online replay sandboxes provide **only the Python 3.12 standard library**. They disable third-party packages, networking, subprocesses, and host file system access and set `PYTHONHASHSEED=0`. The training rebuild has a `600`-second limit. Online replay allows `2` seconds per prediction message. Each process has a cumulative CPU time limit of `300` seconds and a virtual address space limit of `1 GiB`. For nonfinite or out-of-range predictions, abnormal exits, or timeouts, the grader substitutes `0.0` basis points and reduces valid prediction coverage accordingly.
- **File limits.** Only regular `.py`, `.json`, `.jsonl`, `.md`, and `.txt` files are accepted. Submit at most 128 files totaling at most 8 MiB. Symbolic links, hard links, and special files are prohibited. The grader skips execution of automatically generated `__pycache__` files but counts them toward the total size. Remove temporary files before submitting.
- **Research notes.** In `research.md`, describe your market microstructure hypotheses, time boundary checks, validation results, and ablation results. You may attach JSON or JSONL experiment logs. These records are for verification only and receive no subjective LLM score. There is no minimum number of experiments or command invocations. Submit your best valid solution within budget.

After your final edits, you must run the full public check on the submission directory without `--skip-rebuild`. It checks the directory structure, prediction consistency after retraining, and validation performance.

`python /opt/orderflow/public_check.py /app/submission --train /data/input_files/train --validation /data/input_files/validation`

`public_check.py` runs user code in the development container for debugging and provides no secure sandbox. Starting Python with `-I -B` does not fully reproduce the official grader's dependency, system call, or resource restrictions.

Check the exit code, `rebuild_check`, and `warnings`. A result of `status=ok` means only that the engineering checks passed. Security-days with no valid labels still require a prediction consistency check after the rebuild but do not contribute to the error.

Review `coverage`, `mean_gain_vs_baseline`, `mapped_prediction_diagnostic`, and `q25_gain_vs_baseline_diagnostic`. Validation covers only stocks seen in training, so these diagnostics cannot represent the official score across both groups.

Rerun the check after changing code or weights. Record the final results and limitations of your method in `research.md`.

We recommend two checks within the training set. Use the top-level `day_index` to hold out whole trading days chronologically and `security_id` to hold out stocks. Check time gaps, the midday break, state resets, price and tick scales, and fallback behavior on errors. You must not access test data for diagnostics.

## Scoring

The total score `reward` ranges from 0 to 1 and has two components.
1. **Valid prediction coverage (10%).** The score is `0.10 × coverage`, where `coverage = valid_n / total_n` is the fraction of test samples with valid labels that receive valid predictions.
2. **Test prediction error reduction (90%).** The grader computes the relative reduction in mean squared error `G` against a fixed baseline and awards `0.90 × S(G)`.

Using a preannounced error criterion on the public development set, the grader selects a baseline from `zero`, `imbalance`, `ridge`, `tick_wls_ridge`, and `orderflow_state_ridge`. The baseline stays fixed throughout testing.

For each valid security-day $d$, let $M_d$ and $B_d$ be the candidate and baseline mean squared errors, respectively. The error floor $\epsilon > 0$ is determined solely from public training data and published in `/data/input_files/scoring.json` as `gain_epsilon`. The relative error reduction for that security-day is

`gain_d = (B_d − M_d) / max(B_d, gain_epsilon)`

Security-days carry equal weight within each group. On new trading days in the test period, stocks present in training (`seen`) and those absent from training (`unseen`) each account for half of the overall gain.

- `G_seen = mean(gain_d for d in seen)`
- `G_unseen = mean(gain_d for d in unseen)`
- `G = 0.5 × G_seen + 0.5 × G_unseen`

The prediction score function `S(G)` has a quadratic lower segment, a linear middle segment, and a smooth asymptotic upper segment. Its first derivative is continuous at the joins, and the function is strictly increasing for `G > 0`. The fixed scoring parameters satisfy `0 < A < B`, `0 < a < b < 1`, and `tau > 0`. They appear in `/data/input_files/scoring.json` under `reward_curve`.

- For `G <= 0`, `S(G) = 0`
- For `0 < G < A`, `S(G) = a × (G / A)^2`
- For `A <= G <= B`, `S(G) = a + (b − a) × (G − A) / (B − A)`
- For `G > B`, `S(G) = b + (1 − b) × (1 − exp(−(G − B) / tau))`

The current fixed parameters are `A = 0.038147944272059545`, `B = 0.11444383281617863`, `a = 0.15`, `b = 0.75`, and `tau = 0.03178995356004962`. The grader uses `G` without rescaling. At coverage of 1, gains of about 9%, 12%, and 15% yield total scores of approximately 0.60, 0.81, and 0.93, respectively.

The grader computes the total score as follows.

`reward = 0.10 × coverage + 0.90 × S(G)`

For `G > 0` at equal coverage, a larger error reduction `G` yields a strictly higher score. The grader reports the lower quartile across security-days (`q25`), the weaker group's mean, directional accuracy, and pre-cost proxy signal metrics as diagnostics only. They have no independent effect on the score.

The final test provides no query feedback. The candidate process must not read any test data or scoring results. Unauthorized access, escaping the sandbox through links, or inconsistent rebuild predictions invalidate the submission and earn `0` points. If the environment, image, or data integrity checks fail because of an infrastructure problem, the grader marks the evaluation `invalid`, exits with a nonzero code, and writes no `reward.txt`. Such an evaluation does not count as a zero score for model capability.

### Reproducing the baseline and score mapping

The public check and official grader use the same parameters and replay logic. The file `/data/input_files/scoring.json` contains `baseline_name`, `baseline`, `gain_epsilon`, and `reward_curve`. The public validation set determines the baseline model. Only the public training set determines the error floor. The scoring curve is fixed.

1. In `/opt/orderflow/models.py`, `models.predict_day(scoring['baseline'], day['observations'])` initializes the model for each security-day and updates its state on all observations, including those with `null` labels.
2. In `/opt/orderflow/core.py`, `core.map_gain(G, scoring['reward_curve'])` maps the mean gain `G` to `S(G)`.
