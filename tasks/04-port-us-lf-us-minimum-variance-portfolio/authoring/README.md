# Design notes on the US minimum-variance portfolio

[Task instructions](../instruction.md) · [Data overview](../environment/data/input_files/README.md) · [Trading and position rules](../environment/spec/rules.md)

## Task design

This task tests whether risk estimation improves portfolio performance under realistic constraints. The long-only, fully invested mandate prevents strategies from reducing volatility by holding cash. Position caps, liquidity limits, and transaction costs require researchers to account for both covariance estimation error and rebalancing costs.

## Data preparation

The [anonymized daily panel](../environment/data/input_files/README.md) covers 498 stocks over 1,747 trading days, totaling 870,006 rows. Stock IDs remain stable across days. Consecutive integers identify trading days. Prices are scaled so that each stock's first valid adjusted close equals 100. See the [data dictionary](../environment/spec/data_dictionary.md) for status codes and missing-value conventions.

The [preparation script](prepare_data.py) verifies the full panel's checksum and extracts the first 1,258 days (626,484 rows) under the [development configuration](public_meta.json). Held-out evaluation uses decision days 1,257–1,745 and the corresponding return days 1,259–1,747. The first evaluation decision precedes the end of the development period because returns are realized two trading days after each decision.

## Reference method

The [covariance estimator](../solution/cov_estimator.py) applies shrinkage to estimate the correlation matrix from up to 504 days of standardized returns. It estimates volatility separately using up to 252 days of data. This lets correlations draw on a longer history while volatility tracks recent changes in risk. The [portfolio builder](../solution/portfolio_builder.py) adds a penalty for weight changes to the variance objective and reserves capital for suspended holdings.

## Scoring

On each decision day, the strategy may use only information available through that day. The portfolio rebalances at the next close and realizes its net return the following trading day. Initial positions incur no transaction costs. Subsequent trades cost 5 basis points per unit of one-way turnover. The grader checks causality and portfolio constraints before comparing volatility reductions over the same return days.

| Baseline portfolio | Weight | What it tests |
|---|---:|---|
| 60-day inverse volatility | 25% | Individual stock volatility estimates |
| 126-day low beta | 25% | Exposure to common market movements |
| Daily Ledoit–Wolf minimum-variance portfolio | 50% | Incremental benefit of covariance-based optimization |

For each baseline, the [scoring function](../tests/engine.py) computes (baseline volatility − candidate volatility) / baseline volatility. It applies a smooth transformation with [baseline-specific parameters](../tests/scoring_anchors.json), then weights the resulting scores. Do not average the three baseline volatilities first. The midpoints and scales vary across baselines.

## Common pitfalls

- Applying weights computed after the close to that day's return introduces look-ahead bias.
- Treating target weights as actual holdings ignores frozen positions during suspensions, forced liquidation at delisting, and weight drift as prices change.
- Frequent optimization may reduce estimated variance while increasing turnover enough to breach limits or raise costs.

## Limitations and reproducibility

The full panel is public and fixed for reproducibility. The agent environment contains only development data. The grader supplies the available history one day at a time. For formal comparisons, hold the [evaluation period](../data/private/eval_plan.json), baselines, and solver versions fixed. The development check reports only constraint compliance and portfolio performance. The [independent grader](../tests/score.py) computes the final score.

## Author tools and experiments

**This version uses 498 stocks and three fixed baseline portfolios.** Portfolios must be long-only and fully invested, with a 2% cap per stock. Do not increase a position if the stock's average daily dollar volume over the past 20 trading days is below $5 million. Annualized one-way turnover cannot exceed 12 times portfolio value. The independent grader also perturbs future market data and checks whether the maximum absolute change in target weights during the probe window exceeds `1e-8`. The tools below run only the bundled fixed strategies. Evaluate external submissions in isolation.

### Reproducing the experiments

Use Python 3.12 and install the [Python dependencies](../environment/requirements.txt) from the task root. The commands below read the bundled partitions directly. Development comparisons load only development records. No private container image is required. Save intermediate reports outside the repository.

```bash
python3 -m pip install -r environment/requirements.txt
python3 -B authoring/audit_split.py
bash authoring/reproduce.sh > /tmp/minvar-development.json
python3 -B authoring/reward_audit.py < /tmp/minvar-development.json
bash authoring/check_frozen.sh > /tmp/minvar-evaluation.json
bash authoring/audit_split.sh
```

| Entry point | Purpose |
|---|---|
| [prepare_data.py](prepare_data.py) and [public_meta.json](public_meta.json) | Maintainers use `--panel <source-panel> --out <new-directory>` to generate the public and private partitions and their metadata. |
| [audit_split.py](audit_split.py) | Checks both partition checksums, stock-day uniqueness, status values, trading-day continuity, and the mapping from decision days to return days. |
| [research.py](research.py) and [compare.py](compare.py) | Implement 15 fixed strategies and run the current grader's three baselines to compare volatility, turnover, and score contributions over the same return window. |
| [reproduce.sh](reproduce.sh) | Runs all development comparisons and writes a JSON summary to standard output. |
| [check_frozen.sh](check_frozen.sh) | Runs evaluation diagnostics on three fixed strategies (LW, EWMA, and Oracle) without tuning. |
| [reward_audit.py](reward_audit.py) | Reads the summary from standard input and independently recomputes relative volatility reductions, component scores, and the total score without replaying the backtest. |
| [audit_split.sh](audit_split.sh) | Verifies the split, backtests all strategies on the evaluation period, and checks the score breakdown. For author review only. |

The comparisons cover equal weighting, inverse volatility, low volatility, low beta, sample covariance, shrinkage over different windows, exponential weighting, principal components, multiscale models, and hybrid strategies. To compare just two methods, run `python3 -B authoring/research.py --split development --methods LW Oracle`. Progress goes to standard error. In the JSON output, `baseline_vols` lists the three baseline volatilities for the same window, and `methods` records each strategy's results. If a strategy violates a constraint, check `reason` first.
