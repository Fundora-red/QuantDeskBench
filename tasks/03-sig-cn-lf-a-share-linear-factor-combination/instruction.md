# A-share stock selection with a linear combination of 100 candidate factors

## Background

Build an online stock selection program that screens 100 candidate factors, combines them linearly, and outputs factor weights before each market open. The daily stock data are anonymized. The 100 factor IDs stay fixed across days, and values may be missing. A shared trading engine uses your weights to build a long-only equity portfolio.

## Your task

Choose the factors, their signs and weights, the neutralization and standardization settings, and how to update the model over time. Local backtests are for development only. Scoring evaluates only the submitted program's performance net of transaction costs on subsequent market data; written reports receive no credit.

## Input files

The data directories are read-only. Do not modify them.

- `/data/agent/DDDD.parquet` contains historical data from `0001.parquet` through `0808.parquet`, covering 808 trading days. Each table has unique `date, instrument` pairs. The securities in the table form that day's eligible universe.
- `/data/dev-market/` contains historical valuation tables for local backtests.

All fields in each daily cross-section are available before the open.

- `factor1` through `factor100` are anonymous stock-level factors. Values may be missing.
- `style_prev_*` / `ind_prev_*` give the previous trading day's 10 style and 32 industry exposures.
- `prev_open, prev_high, prev_low, prev_close` are the previous trading day's unadjusted prices.
- `prev_adj, prev_float_a` give the previous trading day's cumulative price adjustment factor and number of tradable A-shares, respectively.

**Data availability and return labels**

- Factors on day `D` predict the adjusted return from the open on `D` to the open on `D+1`. Train only on historical returns you can already compute. The adjusted opening price for `D` is `prev_open * prev_adj` in the table for `D+1`. The price for `D+1` appears in the table for `D+2`. The earliest you can use a 1-day return label is **before the open on `D+2`**. For an `H`-day return label, it is **before the open on `D+H+1`**.
- A missing price at either endpoint or a security leaving the eligible universe can make a label unavailable. You may use raw market data for research and decisions. The final linear combination may use only the 142 permitted factor and style/industry exposure columns.
- After the historical period, the system sends the path to each new daily cross-section one day at a time. Program state and portfolio positions carry over across days. The system provides no additional return or evaluation feedback during this period.

## Output requirements

The system invokes `/app/submission/run.py` with the command below. Locate any bundled models or local modules relative to `Path(__file__).parent`.

```bash
python -u /app/submission/run.py --history /data/agent
```

**Interaction protocol**

- Read one absolute path to the day's Parquet file per line from stdin. Write one line of JSON to stdout per input line and flush immediately.
- On EOF, exit within 5 seconds with exit code 0. Write nothing to stdout after the last response. Send all logs to stderr.
- Each JSON object must contain exactly the following 3 fields. Extra fields, duplicate keys, and Boolean coefficients are prohibited.

```json
{"weights":{"factor3":0.7,"factor19":-0.2,"style_prev_size":0.1},"neutralize":"industry","standardize":true}
```

  - `weights` maps column names to coefficients. Keys must name one of the 100 anonymous factors or 42 style/industry exposure columns. Omitted coefficients default to 0. All coefficients must be finite numbers, and at least one must be nonzero.
  - `neutralize` must be one of `"none"`, `"industry"`, `"style"`, or `"both"`.
  - `standardize` must be a Boolean.

**Local development tools**

```bash
cp /app/starter/run.py /app/submission/run.py
python /app/tools/check_submission.py --submission /app/submission
python /app/tools/dev_backtest.py --submission /app/submission --split walk_forward --out /app/experiments/run_001
```

- `/app/starter/run.py` is a minimal working template. `check_submission.py` checks protocol compliance and exit behavior.
- `dev_backtest.py` uses the same trading and accounting logic as the official evaluation. It supports `walk_forward`, `continuous`, and `custom` modes.
- `/app/tools/factor_utils.py` provides helper functions for label alignment and factor transformations. If your program uses it, copy it into `/app/submission/`.

## Rules and definitions

### Factor processing and signal construction

The engine computes each stock's score in the following order.

1. Fill missing values in each anonymous factor column with the median of that day's finite values. If none are finite, fill the column with 0.
2. If neutralization is enabled, replace only the anonymous factors with residuals from equally weighted cross-sectional ordinary least squares regressions with an intercept. The `both` setting controls for style and industry exposures jointly. This step leaves directly weighted style and industry exposures unchanged.
3. If standardization is enabled, subtract the cross-sectional mean from each weighted column and divide by its cross-sectional population standard deviation. Set constant columns to 0.
4. Take the dot product with the coefficient vector to obtain each stock's score. Multiplying all coefficients by the same positive number leaves target holdings unchanged and cannot reduce the amount invested.

### Portfolio construction and execution

- Each day the engine values positions at adjusted opening prices and executes all trades at the open. Trade amounts are continuous. The portfolio is long-only and fully invested. Subject to the constraints, the engine maximizes the sum of each stock's portfolio weight times its score. For nearly equal objective values, it favors lower traded value.
- The relative spacing of scores affects holdings. Identical rankings can produce different portfolios. The optimizer does not use scores as expected returns to decide whether a trade would cover its costs.
- **Allocation limits.** Each stock's weight is capped at `1 / ceil(0.10 * N)`, where `N` is the number of eligible stocks that day. The smallest `floor(N/2)` stocks by the previous day's float-adjusted market capitalization (`prev_close * prev_float_a`) form the small-cap group. The remainder form the large-cap group. Each group has a target weight of 50%. Relative to the equally weighted eligible universe for the day, absolute exposure deviations must be `< 0.30` for each style and `< 0.03` for each industry.
- **Turnover.** Rebalancing starts with a 15% one-way turnover limit. Only if the current limit is infeasible does the engine raise it to the next level in the sequence 25%, 35%, …, 95%, 100%. The engine cannot buy stocks outside the eligible universe and must sell them as soon as permitted.
- **Trading restrictions.** No buying at the upper price limit at the open, no selling at the lower price limit at the open, and no trading in stocks with zero daily volume. Only existing inventory may be sold. Shares bought that day cannot be sold the same day. Trading restrictions take precedence over allocation limits.
- **Transaction costs.** The engine deducts costs from cash flows based on traded value. Buys and sells each incur 2.5 bps in commission and a combined 2 bps for slippage and market impact. Sales also incur 5 bps in stamp duty.

### Performance measures

- The daily portfolio return net of costs equals net asset value at the open on `D+1` divided by pre-rebalancing net asset value at the open on `D`, minus one. The benchmark is the gross return from holding the eligible universe at equal weights from the open on `D` to the open on `D+1`.
- The main evaluation metrics on subsequent market data are the **annualized information ratio net of transaction costs** (against the equally weighted benchmark) and the **maximum drawdown of relative net asset value** (portfolio net asset value divided by the equally weighted benchmark). Annualization uses 242 trading days. A higher information ratio and a smaller maximum drawdown of relative net asset value are better.

## Deliverables

- `/app/submission/run.py` with all required models and local modules in the same directory

## Runtime environment

- The working directory is `/app`.
- The environment provides 8 CPUs, 32 GiB of memory, and no GPU.
- The total time limit is 7,200 seconds. The limit for first-day initialization and for each daily response is 1,200 seconds. Each JSON line must be ≤ 64 KiB. The system retains the last 16 KiB of stderr. During evaluation, `/app/submission` and `/data/agent` are read-only. Write temporary files to `$TMPDIR`.
- The environment includes Python 3.12, NumPy, SciPy, pandas, PyArrow, and scikit-learn. See `/app/tools/dependencies.txt` for the full list.
- Network access is disabled.
