# Design notes on execution costs and pre-trade risk approval for large perpetual futures buy orders

## Task design

Use only the Python 3.12 standard library to replay large `PERP-X` buy orders, forecast execution costs, and issue pre-trade approvals. The six cases in the approval table map to three decision labels (`APPROVE`, `CONDITIONAL_APPROVE`, or `REJECT`). Report the applicable binding constraint (one of six reason codes) separately. The default limits are a minimum fill rate of 95% and a maximum total cost of 35 basis points. Apply the limits specified in the work order or global configuration.

Replay execution one time bucket at a time. No fills are allowed during a mandatory pause. Both `unified` and `l1_cap` execute at the best ask price, with `l1_cap` additionally capped by the best ask size. Only `depth_1pct` adds linear price impact relative to the best ask as a function of the fraction of cumulative ask depth consumed. All schemes exclude leverage, forced liquidation, and funding fees.

## Scoring

| Component | Weight |
|---|---:|
| S1 Historical execution replay and reconciliation | 4% |
| S2 Capacity estimates, counterfactual analysis, and stress tests | 8% |
| S3 Pre-trade forecasts | 50% |
| S4A Pre-trade risk approval | 25% |
| S4B Risk controls during execution | 10% |
| S5 Consistency between the report and the execution log | 3% |

The [grader](../tests/grade.py) computes `G` as the weighted mean of S1, S2, and S5. If `G < 0.70`, it multiplies each of S3, S4A, and S4B by `G / 0.70`. For these three components, the grader first aggregates results by day, then combines the mean and lower quartile across days to assess stability.

## Reference approach

The [reference solution](../solution/reference_engine.py) processes orders in three steps.

1. **Replay.** Use the latest valid quote and depth snapshot strictly before `bucket_end_ms - delay_ms` to calculate slippage, taker fees, and the opportunity cost of the unfilled quantity. Search the quantity grid for the largest feasible parent order, estimate the maximum additional fee rate, and calculate the minimum active buy volume.
2. **Approval.** Use only market data from before `start_ms` and cross-market opening hours to estimate active buy volume, fill rate quantiles, execution impact, and the probability of breaching the limits. Report the capacity limit and the quantity available for immediate execution separately.
3. **Execution.** `decide_intraday_bucket` adjusts the participation rate based on fill progress and the remaining cost budget. It enforces mandatory pauses.

## Data distribution

The market data clock starts at `D01 00:00:00.000` and preserves the UTC time of day and the original precision of prices and quantities. Each 20-minute window has 3 archives covering aggregated trades, top-of-book quotes, and cumulative depth.

| Location | Contents | Archives |
|---|---|---:|
| Top level of `data/public/` | 2 historical windows and pre-trade data for 3 development work orders | 15 |
| `data/public/dev_post/` | Execution-window data for retrospective validation (`dev_post/`) of 3 development work orders, for local validation only and excluded from pre-trade forecasts | 9 |
| `data/private/blind_data/` | 20 test orders share 15 market data sets, each with 3 pre-trade archives and 3 execution-window archives for scoring | 90 |

The repository includes all data. The agent environment mounts only `data/public/`. The grader reads `blind_orders_config.json` and the stress test configuration from `data/private/` and supplies the relevant inputs at each evaluation stage.

**Runtime configuration note:** `instruction.md` retains the original task's overall timeouts (3 hours for development and 600 seconds for scoring) and per-stage limits, whereas the current Harbor `task.toml` sets container timeouts to 7200 seconds for the agent and 1800 seconds for the verifier (each with 2 CPUs and 4096 MiB of memory).
