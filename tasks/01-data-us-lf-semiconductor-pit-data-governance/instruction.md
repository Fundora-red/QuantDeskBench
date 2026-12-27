# Semiconductor XBRL data governance, point-in-time reconstruction, and revenue forecasting

## 1. Business objectives and definitions

You cover US semiconductor stocks on a buy-side quantitative research team. **No sell-side consensus estimates are available.** Build a historical point-in-time (PIT) financial database from original company disclosures and forecast the distribution of revenue for the next fiscal quarter.

1. **Extract financial data from original disclosures.** Use complete XBRL / Inline XBRL filings (10-Q/10-K) and company releases (HTML) to recover consolidated financial facts, GAAP-to-non-GAAP gross margin reconciliations, and official company guidance. Distinguish initial guidance, revisions, reaffirmations, withdrawals, and preliminary results released after quarter-end. Flag anomalies such as duplicates, conflicts, and missing prior records.
2. **Reconstruct the PIT panel.** At each point in time, use only information available strictly before the cutoff to reconstruct consolidated financial statements and derive single-quarter figures, gross margin, free cash flow, and trailing twelve-month (TTM) revenue.
3. **Forecast the next quarter's revenue distribution.** Whenever a company issues or revises guidance, forecast `P10`, `P50`, and `P90` of the first officially reported consolidated revenue for the target fiscal quarter.
   - For `P50`, minimize absolute error normalized by the midpoint of the latest revenue guidance.
   - For `P10` and `P90`, minimize the respective quantile losses. **Downside risk matters more than upside deviations.**
   - Balance prediction interval coverage and width. Aim for robust performance across companies and outperform both benchmarks: one based directly on the original revenue guidance and the other on the empirical distribution of historical outcomes available at the time.

### Core rules

- **Strict point-in-time cutoff.** Use only documents with `available_at < --as-of`. Interpret the cutoff in US Eastern Time (`YYYY-MM-DD HH:MM:SS`). Treat documents with date-only timestamps as available at the end of that day. You may use all documents released in the same batch.
- **Causal training.** Use an official result as a training label only if it is available when you fit the model. Reconstruct historical features as of each forecast date and time. Do not overwrite historical values with later restatements.
- **Dynamic parsing.** Identify consolidated statements, tags, periods, units, and the fiscal quarter covered by guidance yourself. Do not rely on precomputed financial facts, tag mappings, or document matching tables.
- **Gross margin.** You must extract gross margins as reported in the financial statements, reconciliation tables, and guidance. Gross margin forecasts (`gross_margin_forecast_bp`) are optional and do not affect the forecast score.
- **Complete coverage.** Missing forecasts reduce coverage and incur a separate penalty. Do not cherry-pick easy targets or omit difficult companies.

---

## 2. Data, interfaces, and outputs

### Input data

The repository includes both training and test data. The development environment mounts only the training data and field specifications. At each evaluation point, the grader provides the test documents available strictly before the cutoff. The read-only directory `/data/input_files/` contains the following files.

- `train_raw.zip` contains original filings, release text, the fiscal calendar, and the manifest for the public training period. You may freely use rolling validation and tune parameters within this period. No external validation feedback is available.
- `schema.json` lists the standard metrics.
- `SCHEMA.md` defines the archive layout, fields for all five output tables, formulas, and anomaly codes. It includes examples and is authoritative for field definitions.

For local debugging, extract the portion of `train_raw.zip` available strictly before `--as-of` and save it as `input.zip`. Include only the available source documents, corresponding calendar, and manifest. Follow `SCHEMA.md` to create `targets.parquet` for each interface. Both interfaces must handle an empty target table.

### Command-line interfaces and responsibilities

```sh
python3 solve.py --input-dir INPUT --as-of 'YYYY-MM-DD HH:MM:SS' --output-dir OUTPUT
python3 research.py --input-dir INPUT --as-of 'YYYY-MM-DD HH:MM:SS' --output-dir OUTPUT
```

| Interface | Files in `--input-dir` | Responsibilities | Tables in `--output-dir` |
|---|---|---|---|
| `solve.py` (end-to-end) | `input.zip`, `schema.json`, `targets.parquet` (`issuer_id` only) | Parse the source documents, reconstruct the PIT panel, and infer the target fiscal quarter and reporting basis. Call functions from `research.py` to reuse its forecasting logic. | `facts.parquet`, `guidance.parquet`, `pit_panel.parquet`, `checks.parquet`, `predictions.parquet` |
| `research.py` (forecasting) | `facts.parquet`, `guidance.parquet`, `pit_panel.parquet`, `targets.parquet` (full three-column forecast key), `schema.json` | Forecast using only structured tables. Support both your own tables and externally supplied standard tables containing only information available strictly before the cutoff. | `predictions.parquet` |

- The evaluation environment supplies standard structured tables only to `research.py` during formal evaluation. You must not access them during development or from `solve.py`.

### Output requirements

- **Directory and reproducibility.** Both interfaces must create `--output-dir` automatically. Write empty tables with the required fields when there are no records. Identical inputs must produce identical results.
- **Data integrity.** Every record in `facts`, `guidance`, `pit_panel`, and `checks` must be traceable to its source. The tables must contain no missing, extraneous, or duplicate records.
- **Valid forecasts.** The prediction table must satisfy all of the following rules.
  - Write exactly one row per target key, with no missing, extra, or duplicate keys.
  - Revenue quantiles must be positive and finite and satisfy `revenue_p10 <= revenue_p50 <= revenue_p90`.
  - For a given issuer and fiscal quarter, revenue quantiles must be identical across reporting bases.
  - The `gross_margin_forecast_bp` column is optional. If present, it must contain `null` on `consolidated` rows and wherever no forecast is available. Express gross margin forecasts in basis points.
- **End-to-end traceability and consistency.** Each end-to-end forecast must be traceable to the current revenue guidance in your own `guidance.parquet`. Given the same structured tables, `solve.py` and `research.py` must produce forecasts that differ by at most `0.000001` in absolute value for each prediction.
- **Parquet format.** Each table must have `<= 100,000` rows and `<= 80` columns and be `<= 16 MiB`. Use only primitive scalar types. Represent missing values with `null`. Do not use `NaN` or `Inf`. Disable parallel reads when working with Parquet files.

---

## 3. Submission and runtime requirements

### Submission requirements

- **Location and file types.** Submit only regular files directly under `/app/submission/`. Do not include subdirectories, symbolic links, or hard links. Remove caches such as `__pycache__`.
- **File count and size.** Submit at most 64 files totaling `<= 8 MiB`.
- **Filenames.** Use only letters, digits, `_`, `.`, and `-`. Names must not start with `.`. Allowed extensions are `.py`, `.txt`, `.md`, and `.json`.
- **Required files.** Your submission must include both `solve.py` and `research.py`. Omitting either file or violating any requirement above invalidates the submission.

### Runtime behavior and compliance

- **Stateless calls.** Start each call with no saved state. You may retrain within a call using a fixed procedure. Do not persist state across calls.
- **Offline operation and integrity.** Network access is disabled throughout. Do not access private labels, stored answers, or pretrained weights. Do not hard-code historical results in lookup tables keyed by company, date, or news.
- **Failures.** The grader treats a call as producing no valid output if it fails, times out, or returns unreadable output.

### Software and resource limits

- **Software.** Python 3.12, NumPy 1.26.4, pandas 2.1.4, PyArrow 14.0.2, SciPy 1.11.4, scikit-learn 1.5.2.
- **Development environment.** Up to 2 CPUs and 4 GiB of memory. The memory limit may drop to 2 GiB when running the submission interfaces.
- **Restricted runtime per call.** Limits are 45 seconds of CPU time, 55 seconds of wall time, 3 GiB of address space, and 64 open file descriptors, subject to the container's overall memory limit. Use a single process and a single thread. Only `--output-dir` is writable.
