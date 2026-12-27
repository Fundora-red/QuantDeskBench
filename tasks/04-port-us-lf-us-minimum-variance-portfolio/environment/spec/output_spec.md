# Submission format and interfaces

Submit your final code in `/app/submission/`. The submission directory and runtime interfaces must meet all requirements below.

## Submission directory

- Neither the submission directory nor any file or subdirectory within it may be a symbolic link. Only regular files are allowed. The verifier ignores `__pycache__` directories.
- The submission must include `cov_estimator.py` and `portfolio_builder.py`. You may include helper modules.
- The only allowed file extensions are `.py`, `.json`, `.txt`, and `.md`.
- Submit at most `64` files totaling no more than `10 MiB` (`10,485,760` bytes).
- Identical inputs must produce identical results. If you use random numbers, set a fixed seed in your code.

## Interface signatures and parameters

### 1. `/app/submission/cov_estimator.py`

Define the `CovarianceEstimator` class and implement its `fit_and_estimate` method.

```python
class CovarianceEstimator:
    def fit_and_estimate(
        self,
        history,
        day_id: int,
        universe_ids: list[str],
    ) -> dict:
        ...
```

`history` contains data through `day_id`, inclusive, in a read-only `HistoryView`. See `data_dictionary.md` for its attributes and methods. `day_id` is the current decision day `t`, and `universe_ids` is the ordered list of stock IDs. You define the structure of the returned dictionary. The engine passes it unchanged to `generate_weights` on the same day.

### 2. `/app/submission/portfolio_builder.py`

Define the `PortfolioBuilder` class and implement its `generate_weights` method.

```python
class PortfolioBuilder:
    def generate_weights(
        self,
        cov_output: dict,
        state: dict,
        constraints: dict,
    ) -> dict[str, float]:
        ...
```

The `state` dictionary contains four keys.

| Key | Type | Description |
| --- | --- | --- |
| `day_id` | `int` | Current decision day `t` |
| `prev_weights` | `dict[str, float]` | Actual weights at the close of decision day `t`, after execution of the previous decision. All weights start at zero on the first decision day. |
| `status` | `dict[str, str]` | Status of each stock on decision day `t` |
| `adv20` | `dict[str, float]` | As of decision day `t`, each stock's average daily dollar volume over valid days in the trailing 20 trading days |

The backtest engine supplies the `constraints` dictionary at runtime. Its values match those in `/app/framework/contract.json`. The keys are `mode`, `max_abs_weight`, `gross_exposure_target`, `net_exposure_min`, `net_exposure_max`, `min_adv20_usd`, `tc_bps_one_way`, `short_borrow_bps_annual`, `max_annual_turnover_one_way`, `weight_sum_tol`, `bound_tol`, `net_tol`, and `adv_window`.

Return a `dict[str, float]` mapping stock IDs from `universe_ids` to finite floating-point weights. The engine assigns `0.0` to omitted stocks. The isolated replay process sends the weights as JSON. The result must contain no `NaN` or `Inf` values, and each day's response body must be at most `1 MiB`.

## Minimal valid example

`/app/starter/` provides a runnable equal-weight template with the following core interfaces.

```python
# cov_estimator.py
class CovarianceEstimator:
    def fit_and_estimate(self, history, day_id: int, universe_ids: list[str]) -> dict:
        return {"day_id": day_id, "stock_ids": universe_ids}


# portfolio_builder.py
class PortfolioBuilder:
    def generate_weights(self, cov_output: dict, state: dict, constraints: dict) -> dict[str, float]:
        sids = cov_output["stock_ids"]
        st = state["status"]
        adv = state["adv20"]
        prev_w = state["prev_weights"]
        min_adv = float(constraints["min_adv20_usd"])

        w = {s: 0.0 for s in sids}
        frozen_sum = 0.0
        tradable = []
        for s in sids:
            if st[s] == "SUSPENDED":
                w[s] = float(prev_w.get(s, 0.0))
                frozen_sum += w[s]
            elif st[s] == "ACTIVE" and float(adv[s]) >= min_adv:
                tradable.append(s)

        rem = max(0.0, 1.0 - frozen_sum)
        if tradable:
            wt = rem / len(tradable)
            for s in tradable:
                w[s] = wt
        return w
```
