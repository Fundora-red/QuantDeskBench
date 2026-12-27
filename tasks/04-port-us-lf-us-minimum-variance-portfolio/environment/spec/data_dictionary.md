# Input data and field definitions

The read-only directory `/app/data/input_files/` in the task container holds two public development files.

- `market_daily.parquet` contains a dense panel of daily total-return data indexed by `(day_id, stock_id)` and anonymized to level B2.
- `public_meta.json` lists the universe size, trading day range, recommended warmup period, first public evaluation day, price scale anchor, and trading status values for the public sample.

The public checker reads the portfolio constraints and submission requirements from `/app/framework/contract.json`. You can also consult this file directly.

## Anonymization

Under B2 anonymization, each ticker maps randomly to an ID that stays fixed across days. Public IDs range from `stock001` to `stock498`. Trading dates map to consecutive integers in chronological order, `day_id = 1, 2, 3, ...`. For each stock, a common scale factor applies to `open`, `high`, `low`, and `close` so that its first valid total-return-adjusted closing price equals `100.0`. Scaling preserves actual returns, relative intraday high–low ranges, and actual dollar volume.

## Market data fields

`market_daily.parquet` contains the following columns.

| Field | Type | Definition and missing values |
| --- | --- | --- |
| `stock_id` | `string` | Anonymous stock ID that stays fixed across days |
| `day_id` | `int32` | Consecutive trading day index |
| `open`, `high`, `low`, `close` | `float64` | Daily prices adjusted for total return using only information available at the time and scaled to a first valid close of `100.0`. For `DELISTED` and `NOT_LISTED`, prices are `NaN`. |
| `dollar_volume` | `float64` | Actual daily trading value in US dollars. For `SUSPENDED`, `DELISTED`, and `NOT_LISTED`, the value is `0.0`. |
| `total_return` | `float64` | Close-to-close total return including stock splits and cash dividends. For `SUSPENDED` and `DELISTED`, the return is `0.0`. The first return after trading resumes captures the cumulative return across the suspension. For `NOT_LISTED` and on the first day of listing, the return is `NaN`. |
| `status` | `string` | Trading status as listed below |

`HistoryView.status` uses the following integer codes for trading status.

| Code | Status | Meaning |
| --- | --- | --- |
| `0` | `ACTIVE` | Trading normally |
| `1` | `SUSPENDED` | Trading suspended |
| `2` | `DELISTING_LAST_DAY` | Last trading day before delisting |
| `3` | `DELISTED` | Delisted |
| `4` | `NOT_LISTED` | Not yet listed |

## Read-only HistoryView object

On each decision day `t`, the backtest engine passes `CovarianceEstimator.fit_and_estimate` a read-only `history` object containing only data with `day_id <= t`. All matrices have shape `(T, N)`. Rows follow `day_ids` in ascending order, and columns follow the order of `stock_ids`. All underlying NumPy arrays are read-only.

| Attribute or method | Type or return type | Description |
| --- | --- | --- |
| `day_ids` | `np.ndarray[int32]` | Consecutive trading day indices through `t`, shape `(T,)` |
| `stock_ids` | `tuple[str, ...]` | Sequence of stock IDs, length `N` |
| `current_day_id` | `int` | Index of the current decision day `t` |
| `open`, `high`, `low`, `close` | `np.ndarray[float64]` | Scaled OHLC prices through `t`, each of shape `(T, N)` |
| `dollar_volume` | `np.ndarray[float64]` | Daily dollar volume through `t`, shape `(T, N)` |
| `total_return` | `np.ndarray[float64]` | Daily total returns through `t`, shape `(T, N)` |
| `status` | `np.ndarray[int8]` | Trading status codes through `t`, ranging from `0` to `4`, shape `(T, N)` |
| `tail_returns(window)` | `np.ndarray[float64]` | Returns a copy of the last `window` rows of `total_return` |
| `latest_status_str()` | `dict[str, str]` | Maps each stock ID to its trading status string on decision day `t` |
| `compute_adv(window=20)` | `np.ndarray[float64]` | Returns average daily dollar volume per stock over eligible days within the last `window` trading days, length `N` |

## Public metadata and sample boundaries

In `public_meta.json`, `public_day_id_min` and `public_day_id_max` identify the first and last trading days in the public sample. For the public check, `recommended_warmup_days` gives the recommended warmup length and `public_eval_start_day_id` gives the first decision day. The checker runs from `public_eval_start_day_id` through `public_day_id_max - 2`, inclusive.
