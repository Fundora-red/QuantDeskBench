# Data guide for execution costs and pre-trade risk approval for large perpetual futures buy orders

- **Data access** — The repository includes about 283 MiB of data. The agent environment mounts only the development data. The reference solution uses only the Python 3.12 standard library.
- **Coverage** — For the anonymized linear perpetual `PERP-X`, 1 contract represents 1 unit of the underlying. The relative session clock starts at `D01 00:00:00.000 = 0 ms`. The data preserve UTC time of day and the original price and quantity precision. Each historical window and each phase of a work order (pre-trade or execution-window) uses three CSV archives covering aggregated trades (`*_agg_trades.zip`), best bid and ask quotes (`*_book_ticker.zip`), and cumulative depth (`*_book_depth.zip`).
- **Fields and requirements** — [SCHEMA.md](../../../data/public/spec/SCHEMA.md) · [contract.json](../../../data/public/spec/contract.json) · [Task instructions](../../../instruction.md)

## Public files

| Path under `/data/input_files/` in the container | Contents |
| --- | --- |
| `{w01,w02,h01,h02,h03}_*.zip` | Market data for 2 historical replay windows (`W01`, `W02`) and pre-trade data for 3 public development work orders (`H01`–`H03`), totaling 15 archives |
| `dev_post/h0{1,2,3}_post_*.zip` | Execution-window data for retrospective validation (`dev_post/`) of `H01`–`H03`, with 3 archives per work order and 9 in total. Use these only for local validation, never for pre-trade forecasts. |
| `spec/` | `SCHEMA.md`, `contract.json`, `approval_rules.py`, `public_check.py`, `report_checks.py` |

Only the grader can read the test data in `data/private/` directly. The 20 test orders share 15 market data sets. Each set has 3 pre-trade archives and 3 execution-window archives for scoring, for a total of 90 archives.

## Local execution and evaluation

```sh
python3.12 -B tasks/06-eval-crypto-hf-perp-tca-risk-approval/solution/reference_engine.py \
  --data-dir tasks/06-eval-crypto-hf-perp-tca-risk-approval/data/public \
  --config tasks/06-eval-crypto-hf-perp-tca-risk-approval/data/public/spec/contract.json \
  --out-json /tmp/qdb-perp/tca_risk_report.json \
  --out-csv /tmp/qdb-perp/bucket_execution.csv \
  --out-memo /tmp/qdb-perp/risk_decision_memo.md

uvx --from harbor==0.25.0 harbor run --path tasks/06-eval-crypto-hf-perp-tca-risk-approval --agent oracle
```
