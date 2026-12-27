# Data guide for A-share stock selection with 100 candidate factors

- **Data access** — [Obtain the data separately](../../../../README.md#data-access--setup). The package takes about 4.21 GiB when unpacked. Any data you supply must follow the schema below.
- **Coverage** — Each Parquet file contains an anonymized daily cross-section of the entire A-share market. The primary key is `(date, instrument)`. File names use a 4-digit trading day index. The public history spans `0001.parquet`–`0808.parquet` (808 trading days). Market data, style exposures, and industry exposures all come from the previous trading day. You can first use a 1-day return before the open on `D+2`.
- **Fields and requirements** — [Task instructions](../../../instruction.md) · [portfolio.py](../../tools/portfolio.py) · [replay.py](../../tools/replay.py)

## Data directories and fields

Unpack the data package in the task root. Compose mounts the following directories read-only in the appropriate containers. No field conversion or configuration changes are required.

| Path relative to the task root | Container path | Contents |
| --- | --- | --- |
| `data/public/agent/` | `/data/agent/` | Daily features for the public period (`0001.parquet`–`0808.parquet`) and an optional `calendar.json` |
| `data/public/dev-market/` | `/data/dev-market/` | Valuation data at the open for the same period, used by `dev_backtest.py` |
| `data/private/hidden/` | `/grader/task/hidden/` | Daily test features supplied by the verifier one day at a time |
| `data/private/market/` | `/grader/task/market/` | Test-period order matching and valuation data for the verifier only |

- **Daily feature columns** — `date`, `instrument`, `factor1`–`factor100` (values may be missing), 10 style exposure columns (`style_prev_*`), 32 industry exposure columns (`ind_prev_*`), `prev_open`, `prev_high`, `prev_low`, `prev_close`, `prev_adj`, and `prev_float_a`.
- **Valuation and order matching columns** — `instrument`, `open`, and `adj` are required. Either include all three optional columns (`limitup`, `limitdown`, and `can_trade`) or omit them all.

## Running and scoring

After unpacking the data, follow the [quickstart](../../../../README.md#quickstart) to run the task. The [grading script](../../../tests/test.sh) starts scoring on trading day 1294 and replays through trading day 1510. To reproduce the scoring with your own data, the trading calendar must match the digest specified in the script.

## Local unit tests

Run the following command from the repository root to check annualization, scoring rules, and field validation. The tests use synthetic data and require no data download.

```sh
python3.12 -B -m unittest tasks/03-sig-cn-lf-a-share-linear-factor-combination/tests/test_annualization.py
```
