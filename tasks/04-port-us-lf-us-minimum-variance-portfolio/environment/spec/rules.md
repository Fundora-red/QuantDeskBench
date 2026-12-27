# Trade execution, portfolio constraints, and validation

Each replay starts with no positions and fresh instances of `CovarianceEstimator` and `PortfolioBuilder`. It then advances one trading day at a time. These rules apply to both the public self-check and independent scoring.

## Decision, execution, and settlement timeline

The following sequence applies to each decision day `day_id = t`.

1. **Available information.** The strategy may access only the history for `day_id <= t` through `HistoryView` and the current day's state. This includes the actual portfolio weights `prev_weights` at the close of decision day `t` after execution of the previous decision (all zero on the first decision day), trading status `status`, and liquidity measure `adv20`.
2. **Target weights.** After the close on `day_id = t`, the engine calls `fit_and_estimate` followed by `generate_weights` to set the target weights for execution on `t + 1`. The latter method returns the dictionary `w_target`.
3. **Drift and execution at the close on `day_id = t + 1`.** For existing positions, the engine first computes drifted weights using the returns for day `t + 1` (`r_{t+1}`). Missing returns count as `0.0`.
   $$w_{i, t+1}^{\text{drift}} = \frac{w_{i, t}^{\text{actual}}(1 + r_{i, t+1})}{\max\left(1 + \sum_j w_{j, t}^{\text{actual}} r_{j, t+1},\; 10^{-6}\right)}$$
   Before the initial portfolio is formed, all drifted weights are `0`. The engine then rebalances according to each stock's status on `t + 1`.
   - `SUSPENDED` stocks cannot trade. The actual weight stays frozen at $w_{i, t+1}^{\text{drift}}$ without incurring a violation.
   - The engine automatically liquidates `DELISTING_LAST_DAY`, `DELISTED`, and `NOT_LISTED` stocks, setting their actual weights to `0.0`.
   - For `ACTIVE` stocks, the budget remaining after frozen positions is $B_{\text{rem}} = \max(0,\; 1.0 - \sum_{j \in \text{SUSPENDED}} w_{j, t+1}^{\text{actual}})$. The engine allocates the entire balance in proportion to the target weights of `ACTIVE` stocks. If the sum of `ACTIVE` target weights is at most $10^{-12}$, the engine divides the balance equally among all `ACTIVE` stocks.
4. **Turnover and net return at the close on `day_id = t + 2`.**
   - One-way turnover is $\text{TO}_{t+1} = \frac{1}{2}\sum_i |w_{i, t+1}^{\text{actual}} - w_{i, t+1}^{\text{drift}}|$. Initial portfolio formation has turnover of `0.0`, incurs no transaction costs, and is excluded from average turnover over the evaluation period.
   - Gross portfolio return is $R_{p, t+2}^{\text{gross}} = \sum_i w_{i, t+1}^{\text{actual}} \cdot r_{i, t+2}$. Missing returns count as `0.0`.
   - Net portfolio return is $R_{p, t+2}^{\text{net}} = R_{p, t+2}^{\text{gross}} - 0.0005 \cdot \text{TO}_{t+1}$. The one-way transaction cost is fixed at 5 bps. There are no stock borrowing costs in `long_only` mode.

## Daily target weight constraints

The engine checks all constraints except the full-period turnover cap each day using only information available on decision day `t`. Target weights must satisfy every condition below.

| Constraint | Rule and tolerance |
| --- | --- |
| Valid weights | Return a `dict[str, float]` with all keys in `universe_ids`. Weights must be finite floats. Neither `NaN` nor `Inf` is allowed. Omitted stocks receive a weight of `0.0`. |
| Zero weights | For stocks marked `DELISTED`, `DELISTING_LAST_DAY`, or `NOT_LISTED` on the decision day, the target weight must satisfy $\lvert w_i \rvert \le 10^{-6}$. |
| Suspended positions | For stocks marked `SUSPENDED` on the decision day, keep existing positions unchanged within the tolerance $\lvert w_i - w_{i,\text{prev}} \rvert \le 10^{-5}$. Do not open new positions in suspended stocks. |
| Liquidity threshold | For `ACTIVE` stocks with `ADV20 < 5,000,000` USD on the decision day, you may only reduce, close, or maintain a position. Either $\lvert w_i \rvert > \lvert w_{i,\text{prev}} \rvert + 10^{-5}$ or $w_i \cdot w_{i,\text{prev}} < -10^{-9}$ constitutes a violation. When closing an illiquid position, you should set any residual weight from rounding errors to `0.0` to prevent a small negative weight from triggering a sign reversal violation. |
| Long-only, fully invested | $w_i \ge -10^{-5}$ and $\left\lvert \sum_i w_i - 1.0 \right\rvert \le 10^{-4}$. |
| Per-stock weight cap | $w_i \le \max\left(0.02,\; \mathbb{I}(\text{status}_t = \text{SUSPENDED}) \cdot \lvert w_{i,\text{prev}} \rvert\right) + 10^{-5}$. The standard cap does not apply when an existing suspended position has drifted above `0.02`. |

`ADV20` uses the most recent trading days through decision day `t`, up to 20 days in total. For each stock, the engine selects the days in that window with status `ACTIVE` or `DELISTING_LAST_DAY` and takes the arithmetic mean of `dollar_volume` over those days. If no days qualify, the value is `0.0`. Your program can read `state["adv20"]` directly.

## Full-period turnover cap and performance metrics

Excluding initial portfolio formation, annualized average one-way turnover over the evaluation period is $\text{TO}_{\text{ann}} = \text{mean}(\text{TO}_{2..T}) \times 252$. The cap is `12.0` (with a tolerance of `1e-6`), equivalent to 1200% annual turnover.

To calculate realized volatility, the engine annualizes the sample standard deviation of daily net portfolio returns over the entire evaluation period.

$$\sigma_{\text{cand}} = \text{std}(R_p^{\text{net}},\; \text{ddof}=1) \cdot \sqrt{252}$$

## Causality and determinism checks

Your program must be strictly causal and deterministic. The grader perturbs returns, closing prices, and dollar volume after the probe window and replays the window in a fresh, isolated process. The maximum absolute difference in target weights between the original and perturbed replays must not exceed `1e-8` on any decision day in the window.
