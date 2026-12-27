# Execution costs and pre-trade risk approval for large perpetual futures buy orders

## Business context

A large `PERP-X` buy order may miss its deadline if active buy volume (buyer-initiated volume) is too low or the ask side of the order book is too thin. Buying aggressively to catch up may breach the cost limit because of market impact, fees, and market data latency.

Before placing an order, estimate how much you can execute within the risk limits. During execution, use fill progress and market conditions to decide whether to adjust the participation rate, pause, or resume trading.

Check both fill rate and total cost before approving an order. Use the limits in the work order or global configuration. The following limits apply by default.

- Fill rate `>= 95.0%`
- Total execution cost (implementation shortfall) `<= 35.0 bp`

## Your task

Write an executable engine at `/app/submission/tca_engine.py` that performs the following three tasks.

1. **Replay historical executions and estimate capacity.**
   Replay market data for the historical windows, execution schemes (configured as `schemes` for replay and `execution_permission` on work orders), participation rates, and stress scenarios specified by `--config`. Calculate the fill rate, slippage, taker fees, and opportunity cost of the unfilled quantity. Perform the specified counterfactual attribution and determine the maximum feasible parent order size, the additional fee rate the order can absorb, and the minimum active buy volume required.
2. **Forecast risk and make pre-trade approval decisions.**
   Use only pre-trade data with timestamps `< start_ms` to forecast active buy volume (point forecast and quantiles), fill rate quantiles, total cost quantiles, pure execution impact, and the probability of breaching either risk limit. Apply both limits to each work order. Report the approval decision, the volume-constrained maximum quantity, the immediately executable quantity, and the main risk factor limiting order size.
3. **Manage risk during execution.**
   Set fallback thresholds for pausing and resuming each work order. You may implement `decide_intraday_bucket` to adjust the participation rate, pause, or resume in each time bucket based on fill progress, order book depth, and running cost. Aim to improve both fill rate and total cost relative to static execution.

## Input files

`--data-dir` specifies the input directory. The default development path is `/data/input_files/`. The directory is read-only. Do not modify it.

- **Market data archives** cover the historical replay windows (`w01_*.zip`, `w02_*.zip`) and the pre-trade periods for the development work orders (`h01_*.zip`, `h02_*.zip`, `h03_*.zip`). Each window or work order has three CSV archives, one each for `agg_trades`, `book_ticker`, and `book_depth`. Use the filenames in `agg_trades_file`, `book_ticker_file`, and `book_depth_file` from `--config`. You can read them with Python's standard library module `zipfile`.
- `dev_post/` contains execution-window market data for retrospective validation of development work orders `H01`, `H02`, and `H03` (covering each order's execution window and immediately adjacent periods). There are 3 archives per order and 9 in total (`h01_post_*.zip` through `h03_post_*.zip`). These files are for local validation only and must not be used in pre-trade forecasts or approvals. The scoring sandbox cannot access them.
- `spec/` contains the output specifications, contract, and public checks.
  - `spec/SCHEMA.md` defines the input headers, clock conventions, transaction cost analysis (TCA) formulas, counterfactuals, feasibility boundaries, pre-trade approval rules, default intraday rules, dynamic control interface, and output fields.
  - `spec/contract.json` provides the public configuration and machine-readable contract, including parameters, scenarios, windows, work orders, JSON/CSV output schemas, enumerations, minimal examples, and a summary of the approval rules.
  - `spec/approval_rules.py` checks the consistency of pre-trade approval decisions.
  - `spec/report_checks.py` defines the primary key for the per-bucket execution log and checks memo reconciliation.
  - `spec/public_check.py` runs the public submission checks.

## Rules and definitions

See `/data/input_files/spec/SCHEMA.md` and `/data/input_files/spec/contract.json` for the complete formulas, field definitions, enumerations, and approval rules. The following rules are mandatory.

### Execution and cost

- Consider only buy orders for USD-denominated linear perpetual futures, where 1 contract represents 1 unit of the underlying. Assume sufficient margin. Ignore leverage, forced liquidation, automatic deleveraging, and funding fees.
- Use the order book midpoint as the benchmark price. Do not use the mark or index price. Total execution cost includes only slippage, one-way taker fees, and the opportunity cost of the unfilled quantity. Express all costs in `bp` using `parent_qty * P_arrival` as the denominator.
- Compare the raw floating-point values against both limits. Display rounding must never turn a breach into a pass.

### Timing and data isolation

- For each replay bucket, use only quotes and depth snapshots with `timestamp < bucket_end_ms - delay_ms`, judging staleness relative to `bucket_end_ms`. Assign trade volume to buckets by trade timestamp, unaffected by `delay_ms`. For forecasts and pre-trade approvals, use only pre-trade data with timestamps `< start_ms`. You may draw on historical patterns in `replay_windows`.
- For buckets with fills, measure the realized spread 30 seconds after bucket end. Use it only as a separate temporary impact diagnostic and exclude it from pre-trade decisions. Without minute-level timestamps for external disclosures, do not attribute liquidity differences across windows to announcement timing.
- The repository includes test orders and stress test configurations. The development environment does not mount `data/private/`. During formal evaluation, the grader passes the relevant configuration through `--config`.
- Support an empty `work_orders` list and variable-length `scenarios`, `pov_rates`, and `replay_windows`. The development sample does not represent the size or distribution of the test set.

### Approval and intraday controls

- Pre-trade approvals must satisfy the consistency rules in `approval_rules.py`. If you approve the full quantity despite an unsafe forecast, you must set valid intraday protection thresholds.
- The independent intraday replay starts every order in bucket 1 with the full target parent quantity and trading unpaused. A custom `decide_intraday_bucket` must also enforce mandatory pauses. When `mandatory_pause=true`, no work order may trade. Return a pause action or a zero multiplier. SCHEMA §5.1 specifies the consequences of violations.

### Compliance and reproducibility

- Compute results dynamically using only `--data-dir` and `--config`. A sandbox rerun must reproduce the submitted outputs.
- Do not hard-code results, leak future market data, access the network, create child processes, or bypass sandbox restrictions.

## Deliverables

Write all files to `/app/submission/`. Formats and fields must match `/data/input_files/spec/SCHEMA.md` and `/data/input_files/spec/contract.json` exactly.

1. `/app/submission/tca_engine.py` must be a deterministic executable engine. It must read `--data-dir` and `--config` at runtime to generate the report and execution log. It may implement the intraday control function `decide_intraday_bucket`. It must support this invocation.
   ```bash
   python3 /app/submission/tca_engine.py \
     --data-dir /data/input_files \
     --config /data/input_files/spec/contract.json \
     --out-json /app/submission/tca_risk_report.json \
     --out-csv /app/submission/bucket_execution.csv
   ```
2. `/app/submission/bucket_execution.csv` must log each bucket in the public replay windows. For every execution scheme, participation rate, and stress scenario, record the quotes available at the time, executed quantity, execution price, and remaining order status.
3. `/app/submission/tca_risk_report.json` must contain the complete structured report for the public configuration. Include window benchmarks, replay summaries, counterfactual attribution, capacity limits, forecasts and approval decisions for each work order, intraday rules, and separate 30-second post-trade diagnostics.
4. `/app/submission/risk_decision_memo.md` must be a concise, one-page risk decision memo in English. Summarize the replay findings, counterfactuals, capacity limits, each work order's pre-trade decision, and the conditions for pausing and resuming execution. Key figures, units, constraints, and conclusions must agree with the JSON and CSV files. Follow SCHEMA §6.1 for reconciliation. Include one `REPLAY` line for the entire memo and one `APPROVAL` line for each work order.

Run the public check before submitting.

```bash
python3 /data/input_files/spec/public_check.py --submission-dir /app/submission
```

## Evaluation criteria

- **Historical replay and consistency.** The grader checks every execution log row, the separate 30-second diagnostics, memo reconciliation lines, TCA cost breakdown, and counterfactual attribution. It verifies that quotes were available at decision time, that calculations remain correct under multiple stress scenarios, and that the sandbox reproduces the results. Failures in basic reconciliation or deliverables reduce subsequent scores. Leaking future market data or cheating results in a total score of zero.
- **Pre-trade forecasts.** The baseline extrapolates linearly by multiplying active buy volume in the last 5 minutes before execution by 4. The grader evaluates active buy volume, fill rate quantiles under the order's execution scheme (`execution_permission`), pure execution impact, total cost intervals, and breach probability. Underfilled orders carry more weight in the fill rate assessment.
- **Pre-trade approval.** The grader evaluates use of feasible capacity, consequences of incorrect approvals, the volume cap, identification of the binding constraint, internal consistency, and agreement with the feasible size determined after execution. An invalid approval earns no positive credit for that order. Any computable loss from an incorrect approval still counts.
- **Intraday risk control.** The grader compares final fill rate and total execution cost against a static baseline with `pov_multiplier = 1.0` and no pauses. It strictly limits credit for mechanical actions unrelated to execution outcomes or for interventions that worsen total cost. For forecasting, approval, and intraday control, the grader first averages results within each day, then combines the mean and lower quartile across days to assess robustness.

## Runtime environment

- Only the Python 3.12 standard library is available. Third-party packages such as `numpy`, `pandas`, and `scipy` are unavailable. `PYTHONHASHSEED=0` is fixed.
- Network access is disabled. Formal evaluation runs in a `chroot + seccomp` sandbox. Do not use `fork`/`clone`/`execve` to create child processes or use `subprocess` or `multiprocessing`.
- The development and scoring containers each have 2 CPU cores and 4096 MiB of memory. Development is limited to 3 hours and scoring to 600 seconds in total.
- Public data replay and parameter stress testing each have a 120-second limit. Test order processing has a 240-second limit. Intraday replay has a 90-second total limit and a 5-second response limit per bucket. The public check allows 45 seconds for the single-window CLI test.
- Results unavailable when a stage times out earn no credit. A failed rerun on public data results in a total score of zero.
