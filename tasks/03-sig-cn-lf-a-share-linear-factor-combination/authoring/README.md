# Design notes on A-share stock selection with a linear combination of 100 candidate factors

## Task design

- The task tests whether a model can select and combine factors linearly as new data arrive, using only historical returns available at each decision. The anonymous factors are highly correlated, and their predictive power changes over time.
- Before each market open, the program reads the path to the day's cross-section from stdin and writes a JSON directive to stdout. It specifies linear weights for 100 anonymous factors and 42 style and industry exposure columns, plus neutralization and standardization settings. The shared trading engine executes trades at adjusted opening prices and maintains a fully invested, long-only portfolio. It caps individual stock weights, targets 50% each in large and small caps, and limits absolute exposure deviations to $<0.30$ for each style and $<0.03$ for each industry. It applies a tiered one-way turnover limit starting at 15% and restricts trading at price limits and in stocks with zero daily volume. Buys and sells each incur 2.5 bps in commission and a combined 2 bps for slippage and market impact. Sales also incur 5 bps in stamp duty.
- The main metric is the test-period information ratio $S$ against the equally weighted market benchmark, net of transaction costs and annualized over 242 trading days. The performance score is $H = 1 / (1 + 4^{1.9 - S})$. The final score, $0.8H + 0.2HD$, lies in `[0, 1]`. The risk adjustment $D$ depends on the maximum drawdown of relative net asset value ($d_{\text{ref}} = 0.10$).
- The historical factor cache comes from an existing factor matrix. We cannot independently verify that each factor's definition was final in the corresponding historical year.

## Reference approach

- The reference solution (`solution/run.py`) aligns training labels with the first time returns become available. For a signal on day $D$, the 1-day return becomes available before the open on $D+2$ and the 5-day return before the open on $D+6$. The target equally weights standardized return ranks and standardized winsorized returns, both computed cross-sectionally.
- Over a rolling 480-day window, the solution computes exponentially weighted t-statistics with half-lives of 240 and 120 days to identify persistently weak factors and reduce their target weights. It converts the 180-day average of cross-sectional factor covariance matrices to a correlation matrix and adds a ridge term of 0.15. It uses L-BFGS-B to solve for nonnegative weights that account for factor correlations and updates the directive every 21 trading days.

## Data and evaluation periods

- The public history covers 808 anonymized trading days (`0001.parquet`–`0808.parquet`, corresponding to 2020–2023). Each daily cross-section contains 100 anonymous factor columns with stable IDs and possible missing values. It also includes the previous trading day's 10 style exposures, 32 industry exposures, unadjusted prices, cumulative price adjustment factor, and number of tradable A-shares.
- Test replay begins on trading day 809. The authors examined signal decay during 2024–2025 while screening factors, so those years serve as an unscored transition period. Only trading days 1294–1510 (2026) count toward the official score.
