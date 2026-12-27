# US minimum-variance portfolio

## Objective

Use an anonymized panel of daily US stock prices and dollar trading volumes to estimate stock risk and determine portfolio weights each trading day. Use only information available at the time. Identical inputs must produce identical results. Build a long-only, fully invested portfolio satisfying $\sum_i w_i = 1,\; w_i \ge 0$. Minimize the realized annualized volatility of portfolio returns after transaction costs, using actual holdings after execution. Respect the per-stock weight cap, liquidity threshold, position freezes during trading suspensions, liquidation on delisting, and turnover cap. You may use any risk estimation or modeling method.

## Inputs and specifications

The following paths are read-only in the container.

- `/app/data/input_files/` contains the public development data, including `market_daily.parquet` and `public_meta.json`.
- `/app/spec/data_dictionary.md` lists the input files and describes B2 anonymization, field definitions, status codes, and the `HistoryView` interface.
- `/app/spec/rules.md` covers daily execution and weight drift formulas, suspensions and delistings, turnover and cost calculations, daily constraint tolerances, and causality checks.
- `/app/spec/output_spec.md` defines submission directory requirements, class and method signatures, and the structure of `state` and `constraints`. It includes a minimal valid example.
- `/app/framework/` contains the self-check script `public_check.py`, the backtest engine `engine.py`, and the machine-readable contract `contract.json`.
- `/app/starter/` provides a minimal equal-weight template with `cov_estimator.py` and `portfolio_builder.py`.

The isolated replay sandbox mounts only `/app/submission/`. The directories `/app/spec/`, `/app/framework/`, `/app/starter/`, and `/app/data/input_files/` are unavailable. Your code must not import or read files from these directories at runtime. Obtain all data and constraints through method arguments. Resolve paths to any auxiliary files in your submission relative to `__file__`.

## Core rules

- Each replay starts with no positions and fresh class instances. On decision day `t`, you may access only the historical view for `day_id <= t` and the current day's state. You may freely train and validate locally on the public development data. In `public_meta.json`, `public_eval_start_day_id` specifies when the public self-check starts evaluating your portfolio.
- You must not trade using lookup tables keyed by day index, stock ID, or specific event. Do not apply parameters selected in hindsight for individual time periods. Do not hard-code assumptions about public-period length, day indices, window counts, or dataset statistics.
- **Execution timing.** After the close on day `t`, output target weights for the next trading day. At the close on `t + 1`, the engine executes trades according to each stock's status at that time, freezing positions in suspended stocks and liquidating positions on delisting. It calculates the net return at the close on `t + 2`.
- **Transaction costs.** Transaction costs are 5 bps of one-way turnover. Initial portfolio formation incurs no transaction costs.
- **Portfolio constraints.** Keep the portfolio long-only and fully invested, and respect the per-stock weight cap. Assign zero weight to stocks before listing, on their last trading day before delisting, and after delisting. Maintain existing positions in suspended stocks, and do not increase positions in stocks below the liquidity threshold. Annualized one-way turnover for the full evaluation period must stay within the cap. See `/app/spec/rules.md` for all formulas and tolerances.

## Submission and self-check

Submit your code in `/app/submission/`. It must include `cov_estimator.py` and `portfolio_builder.py`, which must define `CovarianceEstimator.fit_and_estimate` and `PortfolioBuilder.generate_weights`, respectively. See `/app/spec/output_spec.md` for permitted file types, size limits, determinism requirements, and full signatures.

The local self-check executes your Python code directly. Run it only on trusted code in an isolated environment. The following command checks daily weights and turnover limits and reports realized annualized volatility over the development period.

```bash
python3 /app/framework/public_check.py --submission /app/submission
```

## Runtime environment

- The working directory is `/app`.
- The environment includes Python 3.12, `numpy`, `scipy`, `pandas`, `pyarrow`, `scikit-learn`, `cvxpy`, and the `OSQP` and `CLARABEL` solvers.
- Network access is disabled and `PYTHONHASHSEED=0` is fixed. Keep the runtime of each replay reasonable.
