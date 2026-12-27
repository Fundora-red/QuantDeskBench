# Data guide for the US minimum-variance portfolio

- **Data access** — The repository includes about 41 MiB of market data split into a [development period](../../../data/public/market_daily.parquet) and a [holdout evaluation period](../../../data/private/market_daily.parquet).
- **Coverage** — The panel covers 498 anonymized US stocks (`stock001`–`stock498`) across 1,747 consecutive anonymized trading days (`day_id = 1..1747`), for a total of 870,006 rows. Prices are scaled so that each stock's first valid total-return-adjusted close equals `100.0`. Scaling preserves actual returns, relative intraday high–low ranges, and dollar trading volume (`dollar_volume`).
- **Fields and requirements** — [data_dictionary.md](../../spec/data_dictionary.md) · [rules.md](../../spec/rules.md) · [Task instructions](../../../instruction.md)

## Files and data splits

| Period | Coverage | Container path or use |
| --- | --- | --- |
| Public development | `day_id` 1–1,258 (626,484 rows) | At startup, the container mounts the data read-only at `/app/data/input_files/market_daily.parquet` alongside `public_meta.json` |
| Holdout evaluation | Decision days 1,257–1,745 / return days 1,259–1,747 | The grader combines both panels. On each decision day *t*, it gives the submission access only to history with `day_id <= t`. |

## Local setup and self-check

The local checker imports and runs the submitted Python code directly. Run it only on trusted code in an isolated environment.

Run these commands from the task root.

```sh
python3.12 -m pip install -r environment/requirements.txt
python3.12 -B environment/framework/public_check.py --submission solution --data-dir data/public
```
