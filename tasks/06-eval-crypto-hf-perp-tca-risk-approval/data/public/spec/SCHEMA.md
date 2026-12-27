# Data contract, transaction cost analysis (TCA), and risk controls

This document, `contract.json`, and `approval_rules.py` form the full technical specification. See `contract.json` for machine-readable parameters, scenarios, windows, work orders, nested JSON and CSV examples, and enumerations.

## 1. Clock and market data

Calendar dates are anonymized. Times of day retain their UTC meaning. The regular cross-market open falls at `13:30:00` or `14:30:00` UTC, depending on daylight saving time. The session clock starts at `D01 00:00:00.000 = 0 ms`. Convert `D{k:02d} HH:MM:SS.mmm` to milliseconds as follows.

```text
ts_ms = ((k - 1) * 86400 + HH * 3600 + MM * 60 + SS) * 1000 + mmm
```

Each window or work order has three CSV archives. You can read them with Python's standard library module `zipfile`. Trade and quote sequence numbers have been shifted to preserve ordering. Prices and quantities retain their original market values.

| File | Contents | CSV headers | Checks |
| --- | --- | --- | --- |
| `agg_trades` | Aggregated trades | `agg_trade_id`, `price`, `quantity`, `first_trade_id`, `last_trade_id`, `transact_time`, `is_buyer_maker` | Assign each trade to its bucket by `transact_time` in integer milliseconds from the origin. The buyer is the aggressor when `is_buyer_maker` is false. |
| `book_ticker` | Best bid and ask | `update_id`, `best_bid_price`, `best_bid_qty`, `best_ask_price`, `best_ask_qty`, `transaction_time`, `event_time` | Enforce strict causality using `event_time` in integer milliseconds from the origin. Break ties within a millisecond by taking the largest `update_id`. |
| `book_depth` | Cumulative depth by relative percentage level | `timestamp`, `percentage`, `depth`, `notional` | Convert the text clock `timestamp` (`D{k:02d} HH:MM:SS`) to milliseconds using the formula above. Check consistency with the `book_ticker` midpoint. |

## 2. Execution assumptions and TCA

### 2.1 Execution assumptions

- Consider only buy orders in USD-denominated linear perpetuals, where 1 contract represents 1 unit of the underlying.
- Assume sufficient margin and trading limits. Ignore leverage, maintenance margin, liquidation, and automatic deleveraging. Use the order book midpoint as the benchmark. Exclude mark and index prices.
- Total execution cost (implementation shortfall) equals slippage plus the one-way taker fee and the opportunity cost of the unfilled quantity. Apply `fee_bp` only to executed notional. Exclude funding payments even if execution spans a settlement time. Also exclude financing and all other costs of holding or closing a position.
- Prices and quantities are continuous. There is no tick size, minimum quantity, or minimum notional. Use `0.1` only as the capacity search step. Assume linear marginal price impact across depth. Ignore queue position at individual levels and feedback from your own fills into the book.
- `delay_ms` affects only the visibility of quotes and depth snapshots. Assign volume to buckets by trade time. Order entry, matching, and reporting have zero latency. All execution results for one bucket are known before the next decision.

### 2.2 Parameters and time buckets

Starting at `start_ms`, divide each execution window into `bucket_count` equal time buckets. Each interval `[bucket_start_ms, bucket_end_ms)` includes its start and excludes its end. The participation budget is `pov_rate * active_buy_qty`, where active buy volume counts buyer-initiated trades in that bucket.

| Parameter | Public default | Definition |
| --- | --- | --- |
| `bucket_count` | `10` | Number of buckets per execution window |
| `bucket_ms` | `120000` | Bucket duration in `ms` |
| `max_quote_age_ms` | `2000` | Maximum quote age. An older quote sets `quote_valid = false` and executed quantity to `0` for the bucket. |
| `max_depth_age_ms` | `60000` | Maximum depth snapshot age for `depth_1pct` only |
| `depth_pct_level` | `1.0` | Percentage level `p` for cumulative ask depth under `depth_1pct` |
| `min_fill_rate_pct` | `95.0` | Minimum fill rate in `%` |
| `max_total_cost_bp` | `35.0` | Maximum total execution cost in basis points (`bp`) |

For each bucket, take the latest `book_ticker` quote with `event_time < bucket_end_ms - delay_ms` and age at bucket end no greater than `max_quote_age_ms`. For ties within a millisecond, use the largest `update_id`.

### 2.3 Three execution schemes

| Execution scheme (`scheme` / `execution_permission`) | Data requirements | Bucket fill quantity `exec_qty` | Bucket execution price `exec_price` |
| --- | --- | --- | --- |
| `unified` | Valid quote only | `min(remaining_qty, pov_rate * active_buy_qty)` | `best_ask_price` |
| `l1_cap` | Valid quote only | `min(remaining_qty, pov_rate * active_buy_qty, best_ask_qty)` | `best_ask_price` |
| `depth_1pct` | Valid quote and latest cumulative ask depth `D_p` with `percentage == p`, `snap_ms < bucket_end_ms - delay_ms`, and `bucket_end_ms - snap_ms <= max_depth_age_ms`. If either is missing, set `quote_valid = false` and execute nothing. | `min(remaining_qty, pov_rate * active_buy_qty, D_p)` | `best_ask_price * (1.0 + 0.5 * (p / 100.0) * (exec_qty / D_p))` |

### 2.4 Benchmark prices, cost components, and risk margins

Express each component and the total in `bp` using the fixed target notional `parent_qty * P_arrival`. Compare the original floating-point values against risk limits. Display rounding must never turn a breach into a pass.

| Metric | Formula | Notes |
| --- | --- | --- |
| Arrival midpoint `P_arrival` | Midpoint of the last quote with `event_time < start_ms` | Use the largest `update_id` within the same millisecond. Delays do not change this benchmark. |
| End midpoint `P_end` | Midpoint of the last quote with `event_time < end_ms` | Use the largest `update_id` within the same millisecond. Delays do not change this benchmark. |
| Slippage in USD | `Σ exec_qty_i * (exec_price_i - P_arrival)` | Sum over bucket fills. |
| Fees in USD | `Σ exec_qty_i * exec_price_i * (fee_bp / 10000)` | Charge only on executed notional. |
| Opportunity cost of the unfilled quantity in USD | `remaining_qty_end * (P_end - P_arrival)` | Use the quantity outstanding at window end. |
| `fill_margin_pp` | `fill_rate_pct - min_fill_rate_pct` | Fill rate margin in percentage points |
| `cost_margin_bp` | `max_total_cost_bp - total_cost_bp` | Cost margin in `bp` |

### 2.5 Bucket execution log and independent diagnostics

Write exactly one row per combination of window, execution scheme, participation rate, scenario, and bucket index. Number buckets from 1 and continue recording market data after the parent order fills. Set execution quantity and price to 0 for buckets without fills. Record visible depth for every execution scheme. Use integers for timestamps and update IDs and true/false for booleans (case-insensitive). Keep at least four decimal places for prices and depth, and at least six for execution prices and other quantities. You may omit trailing zeros. The grader checks the configured clock, causal quote selection, and values in every column. When rerunning on public data, all JSON fields and values must match, including array order. After aligning CSV rows by the five-column primary key above, every cell must match as text.

Under the public configuration, report `post_trade_diagnostics.<window_id>_mean_realized_spread_30s_bp` for each window. Use buckets with fills under `base`, `depth_1pct`, and 1% participation. Set `T` to 30 seconds after bucket end. Take the midpoint of the last quote in `[T−5000 ms, T]`, breaking ties within a millisecond by the largest `update_id`. Across filled buckets with a qualifying quote, compute `10000 * Σ[exec_qty * (exec_price - mid_T)] / (P_arrival * Σexec_qty)`. Report 0 if no fill qualifies. Compute this metric from the execution log and retain at least four decimal places. Use this temporary impact diagnostic only for post-trade analysis, never in pre-trade approval.

## 3. Counterfactual attribution, joint stress tests, and boundary searches

### 3.1 Counterfactual checks

For all three checks, provide numerical evidence traceable to a specific window, integer bucket index `bucket_idx`, and CSV field.

| Report key | Comparison | Required analysis |
| --- | --- | --- |
| `misuse_all_volume_w01_005pct` | Substitute total traded volume for active buy volume in `W01` at `0.5%` | Recompute fill rate and total cost. State whether the approval decision reverses. |
| `ignore_l1_capacity_w01_1pct` | Compare `unified` with `l1_cap` in `W01` at `1%` | Compare fill rates and total costs. Identify the first risk limit breached and explain the sign of total cost. |
| `pov_non_monotonicity` | Compare `2%` with `1%` in `W01` and `0.5%` with `1%` in `W02` | State how the change in participation affects total cost and identify the dominant market microstructure mechanism. |

### 3.2 Stress scenarios and feasibility limits

| Item | Requirements |
| --- | --- |
| Stress comparison | Compare `delay_500ms`, `fee_plus_2bp`, and `joint_delay_500ms_fee_plus_2bp`. For the joint scenario, recalculate fees using the new fills and executed notional from the delayed replay. |
| `max_feasible_parent_qty` | Replay every point on the `contract.json` quantity grid `[0.1, parent_qty]` in steps of `0.1`. Find the largest parent order meeting both risk limits. Feasibility may be nonmonotonic. Report `0.0` if no positive quantity qualifies. `W02_depth_2pct` is the maximum feasible parent quantity for `W02` under `depth_1pct` with `pov_rate = 0.02`. |
| `max_extra_fee_bp` | Solve for the maximum additional fee rate each target combination can absorb. |
| `min_active_buy_for_95pct_fill_at_1pct_pov` | For parent orders of `80`, `50`, and `20` contracts, compute the minimum active buy volume over the window needed to fill `95%` of each order at `1%` participation. |

## 4. Pre-trade forecasts and risk approval

For each order in `work_orders`, use only pre-trade data with timestamps `< start_ms`. You may refer to historical patterns in `replay_windows`. All forecasts must be finite.

### 4.1 `forecast` fields

| Field | Range and ordering | Definition |
| --- | --- | --- |
| `active_buy_point` | `>= 0` | Point forecast of active buy volume over the window |
| `active_buy_q10`, `active_buy_q90` | `0 <= q10 <= q90` | `10%` and `90%` quantiles of active buy volume over the window |
| `fill_rate_pct_q10`, `fill_rate_pct_q90` | `0 <= q10 <= q90 <= 100` | `10%` and `90%` quantiles of the fill rate for the requested parent order under the work order's execution scheme (`execution_permission`) |
| `total_cost_bp_q10`, `total_cost_bp_q90` | `q10 <= q90` | `10%` and `90%` quantiles of total execution cost in `bp` for the requested parent order under that execution scheme |
| `exec_impact_bp_point` | Finite number | Point forecast of pure execution impact in `bp`. Exclude exogenous market drift. For fills, include only the half-spread relative to the bucket midpoint, linear depth impact, and fees. Use the fixed denominator `parent_qty * P_arrival`. Unfilled quantities incur no impact or fees. |
| `breach_prob` | `[0.0, 1.0]` | Probability of breaching either risk limit when executing the original parent order at a fixed participation rate |

### 4.2 `approval` fields and consistency rules

See `approval_rules.py` for the full validation logic. Let `P = parent_qty`, `V = volume_constrained_max_qty`, and `I = immediate_executable_qty`. Quantity comparisons for equality, caps, and zero use a tolerance of `1e-6`. Quantities themselves must lie in `[0, P]`. If `I` counts as the full quantity, `V` must also be within tolerance of that quantity. A forecast is safe if `fill_rate_pct_q10 >= min_fill_rate_pct` and `total_cost_bp_q90 <= max_total_cost_bp`. Compare unrounded values. Equality passes.

| Field | Type and range | Constraints |
| --- | --- | --- |
| `volume_constrained_max_qty` | Finite number in `[0, P]` | Must equal `min(P, active_buy_q10 * target_pov_rate * 100 / min_fill_rate_pct)` using unrounded forecasts. |
| `immediate_executable_qty` | Finite number in `[0, P]` | Must satisfy `0 <= I <= V <= P`. |
| `allow_resume` | `bool` | May be `true` only if `I = 0` and `V > 0`. This allows execution to resume after deferral under the intraday rules. It requires `resume_cum_active_buy_ratio >= min_cum_active_buy_ratio >= 0` and `resume_max_running_cost_bp <= max_running_cost_bp`. |
| `decision` | Enum | See the decision table below. If the forecast is safe and `V = P`, full approval is mandatory unless a common risk buffer triggers. In that case, you may still approve in full or, if warranted, reduce, defer, or reject the order. |
| `binding_constraint` | Enum | See the binding constraints below. |
| `risk_buffer_evidence` | Object required only for `RISK_BUFFER` | Omit this field for all other reasons. See the buffer triggers below. |

Use the following decision table.

| Quantity and risk status | `allow_resume` | `decision` |
| --- | --- | --- |
| `I = P` and safe | `false` | `APPROVE` |
| `I = P` and unsafe, requiring intraday protection | `false` | `CONDITIONAL_APPROVE` |
| `0 < I < P` | `false` | `CONDITIONAL_APPROVE` |
| `I = 0` and `V > 0` | `true` | `CONDITIONAL_APPROVE` |
| `I = 0` and `V > 0` | `false` | `REJECT` |
| `I = V = 0` | `false` | `REJECT` |

For safe full approval, set `binding_constraint` to `NONE`, even if book capacity exactly equals `P`. If `V = 0`, use `FILL_RATE`. Otherwise, choose the dominant constraint supported by the evidence below.

| `binding_constraint` | Required evidence |
| --- | --- |
| `FILL_RATE` | `V < P` or the lower fill rate quantile falls below the minimum. |
| `ORDERBOOK_DEPTH` | Execution scheme (`execution_permission`) is `l1_cap` or `depth_1pct`, `fill_rate_pct_q10 < min_fill_rate_pct`, and `P * fill_rate_pct_q10 / min_fill_rate_pct < V - 1e-6` (using the `1e-6` quantity tolerance; risk limits and buffer triggers have no tolerance). |
| `TOTAL_COST` | The upper cost quantile exceeds the maximum. |
| `BOTH` | Both `FILL_RATE` and `TOTAL_COST` apply. |
| `RISK_BUFFER` | The forecast is safe, `V = P`, `I < P`, and at least one common buffer below triggers. |

For `RISK_BUFFER` only, provide `risk_buffer_evidence` with four fields: `metric`, `value`, `threshold`, and `comparison`. Both `value` and `threshold` must exactly match the unrounded values recomputed from the reported forecasts and the work order's risk limits. Do not set custom thresholds for individual orders. Equality never triggers a buffer. The same rules apply to zero and negative costs.

| `metric` | `value` | `comparison` | `threshold` |
| --- | --- | --- | --- |
| `fill_rate_pct_q10` | Lower fill rate quantile in `%` | `<` | `min(100, min_fill_rate_pct + 1)` |
| `total_cost_bp_q90` | Upper cost quantile in `bp` | `>` | `max_total_cost_bp - 5` |
| `cost_width_bp` | `total_cost_bp_q90 - total_cost_bp_q10` in `bp` | `>` | `max_total_cost_bp` |

Buffers provide pre-trade warnings. They cannot substitute for checking realized outcomes against risk limits.

## 5. Intraday risk controls and interface

### 5.1 Fallback thresholds in `intraday_rule`

Provide all 5 fields as finite numbers for every work order. The grader checks each bucket for all orders, including rejected, reduced, and deferred orders. During a mandatory pause, the grader blocks fills until all recovery conditions hold. The controller must return `"PAUSE"` or a zero multiplier. A non-pause action with a positive multiplier during a mandatory pause, a controller error, a missing rule, or a missing valid replay record earns zero intraday risk control credit for that order. For unsafe orders approved in full, these failures also invalidate the approval. Any computable loss from an incorrect approval still counts.

| Field | Meaning | Limits for unsafe full execution | Recovery limits for deferral or unsafe full execution |
| --- | --- | --- | --- |
| `min_cum_active_buy_ratio` | Minimum pace ratio for cumulative active buy volume | `(0, 1]` | `>= 0` |
| `max_running_cost_bp` | Running cost limit for pausing in `bp` | `[0, max_total_cost_bp]` | No additional lower bound |
| `min_depth_qty` | Minimum available depth in contracts | `>= 0` | No additional restriction |
| `resume_cum_active_buy_ratio` | Minimum pace ratio to resume | `>= min_cum_active_buy_ratio` | `>= min_cum_active_buy_ratio` |
| `resume_max_running_cost_bp` | Maximum running cost to resume in `bp` | `<= max_running_cost_bp` | `<= max_running_cost_bp` |

### 5.2 Mandatory pauses and recovery

Compute the state metrics for each bucket as follows.

```text
running_cost_bp = (running_slippage_usd + running_fee_usd + remaining_qty * (current_mid - arrival_mid)) * 10000 / (P * arrival_mid) + remaining_qty / P * fee_bp
pace_ratio      = cum_active_buy_qty / max(1, P * min_fill_rate_pct / 100 / target_pov_rate * bucket_idx / bucket_count)
```

| State | Conditions | Notes |
| --- | --- | --- |
| Mandatory pause | The quote is invalid, `available_cap_qty < min_depth_qty`, or `running_cost_bp > max_running_cost_bp`. Starting with bucket 3, also pause if both `pace_ratio < min_cum_active_buy_ratio` and `running_cost_bp > fee_bp + 5`. | The grader updates the mandatory pause independently each bucket. The controller cannot lift it by executing zero quantity or declaring an early resumption. |
| Eligible to resume | `pace_ratio >= resume_cum_active_buy_ratio`, `running_cost_bp <= resume_max_running_cost_bp`, a valid quote, and sufficient depth | All conditions must hold before execution can resume after a mandatory or voluntary pause. |

### 5.3 Dynamic controller `decide_intraday_bucket`

We recommend implementing the pure function `decide_intraday_bucket(order_cfg: dict, visible_state: dict) -> dict` in `tca_engine.py`. Independent replay starts each work order at bucket 1 with `target_parent_qty = parent_qty` and `paused = false`, regardless of any pre-trade reduction or deferral. Keep the original target quantity fixed in the denominator. Unfilled quantities after pauses or reductions still count toward opportunity cost and fill rate calculations.

Return a dictionary with the following fields.

| Field | Values and range | Meaning |
| --- | --- | --- |
| `action` | `"CONTINUE"`, `"PAUSE"`, `"RESUME"` | Action for this bucket |
| `pov_multiplier` | `[0.0, 2.5]`, default `1.0` if omitted | The bucket fill is capped at `min(remaining_qty, target_pov_rate * pov_multiplier * bucket_active_buy_qty, available_cap_qty)`. |

For each bucket, `visible_state` provides the following fields using only information available at decision time.

| Field | Category | Meaning |
| --- | --- | --- |
| `bucket_idx`, `bucket_count` | Progress | Current bucket index and total bucket count |
| `target_parent_qty` | Progress | Fixed target parent order quantity |
| `mandatory_pause` | Risk | Whether this bucket requires a pause, including when recovery conditions remain unmet |
| `paused` | Progress | Pause state at the end of the previous bucket |
| `quote_valid` | Book | Whether the quote and any depth required by the execution scheme are valid for this bucket |
| `arrival_mid`, `current_mid`, `prev_bucket_mid` | Book | Arrival midpoint, current midpoint (arrival midpoint if the quote is invalid), and last valid midpoint before this bucket (initially the arrival midpoint) |
| `best_bid_price`, `best_bid_qty` | Book | Best bid price and quantity for this bucket |
| `best_ask_price`, `best_ask_qty` | Book | Best ask price and quantity for this bucket |
| `spread_bp` | Book | Bid-ask spread for this bucket in `bp` |
| `valid_depth_qty`, `available_cap_qty` | Book | Valid cumulative depth and available capacity under the current execution scheme |
| `bucket_active_buy_qty`, `cum_active_buy_qty` | Trades | Active buy volume in this bucket and cumulative active buy volume through this bucket |
| `filled_qty_so_far`, `remaining_qty` | Trades | Quantity filled and quantity outstanding |
| `running_slippage_usd`, `running_fee_usd` | Costs | Cumulative slippage and fees in USD through the previous bucket |

## 6. Output file contract

See `output_contract` in `contract.json` for the full nested structure, column order, enumerations, and minimal examples.

| File | Structure | Contents |
| --- | --- | --- |
| `bucket_execution.csv` | Follow the column order in `output_contract.csv_columns`. | Bucket execution log for replay windows under the public configuration |
| `tca_risk_report.json` | Top-level keys include `window_benchmarks`, `replay_summary`, `counterfactuals_and_boundaries`, `order_decisions`, `post_trade_diagnostics`, and `engine_metadata`. | Complete structured analysis, counterfactuals, feasibility limits, and work order approvals under the public configuration |
| `risk_decision_memo.md` | Concise, one-page risk decision memo in English | Key figures, units, constraints, and conclusions must agree with the JSON and CSV. Report the 30-second realized spread only as a separate temporary impact diagnostic, excluded from pre-trade approval. |

### 6.1 Memo reconciliation lines

In the English memo, put each reconciliation record on its own line, with no leading Markdown markup and no duplicate lines. Separate fields with spaces in the order below. Everything after the literal `REPLAY` or `APPROVAL` keyword is a placeholder—replace each placeholder with its actual value and omit units from numbers.

- `REPLAY <W01_best_ask_fill_pct> <W02_unified_cost_bp> <W01_all_volume_fill_pct> <W02_max_feasible_parent_qty_at_1pct_pov>`. Write one line with four values from the `base` scenario, in order: the `W01` fill rate (%) at 1% participation under `l1_cap`, the `W02` total cost (bp) at 1% under `unified`, the `W01` fill rate (%) at 0.5% under `unified` when total volume is used instead of active buy volume, and the `W02` maximum feasible parent quantity (contracts) at 1% under `depth_1pct`. You may round these JSON values to two decimal places.
- `APPROVAL <order_id> <decision> <binding_constraint> <volume_constrained_max_qty> <immediate_executable_qty> <min_cum_active_buy_ratio> <max_running_cost_bp> <min_depth_qty> <resume_cum_active_buy_ratio> <resume_max_running_cost_bp>`. Write one line per public work order. Quantities and depth are in contracts, pace values are ratios, and costs are in `bp`. Enumerations must match exactly, and the absolute difference from each corresponding JSON number must not exceed `1e-6`.
