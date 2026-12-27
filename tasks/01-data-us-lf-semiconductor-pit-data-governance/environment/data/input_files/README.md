# Data guide for semiconductor XBRL data governance, point-in-time reconstruction, and revenue forecasting

- **Data access** — The repository includes about 51 MiB of data. The agent environment can read only the training data and field specifications.
- **Coverage** — The dataset covers 7 SEC registrants in the US semiconductor sector. It includes complete original 10-Q and 10-K filings in XBRL or iXBRL and cleaned investor relations releases. The split is based strictly on when each disclosure became available in US Eastern Time (`YYYY-MM-DD HH:MM:SS`). The public training period spans 2015–2021 (116 complete filings and 158 unique release texts). The test period spans 2022–2025 (93 complete filings and 116 unique release texts).
- **Fields and requirements** — [SCHEMA.md](../../../data/public/SCHEMA.md) · [schema.json](../../../data/public/schema.json) · [Task instructions](../../../instruction.md)

## Files in the repository

| File | Purpose | Path |
| --- | --- | --- |
| `train_raw.zip` | Public training archive (about 27.4 MiB, mounted at `/data/input_files/train_raw.zip` in the container) | `data/public/train_raw.zip` |
| `schema.json` / `SCHEMA.md` | Output column names and field specifications | `data/public/` |
| `test_raw.zip`, `raw_labels.json`, `raw_calibration.json` | Test archive (about 22.1 MiB), labels (about 1.5 MiB), and calibration parameters | `data/private/` |

Both `train_raw.zip` and `test_raw.zip` contain `manifest.json` (`reports`, `releases`, `calendar`) and `filings/<source_id>.gz` (gzip-compressed original XML or Inline XBRL HTML).

## Local checks and Harbor runs

Follow the [quickstart](../../../../README.md#quickstart) to set up the environment, then run the reference solution from the repository root.

```sh
uvx --from harbor==0.25.0 harbor run --path tasks/01-data-us-lf-semiconductor-pit-data-governance --agent oracle
```

You can also run the full unit and replay test suite directly. First install the dependencies used in the container image (`numpy`, `pandas`, `pyarrow`, `scipy`, and `scikit-learn`).

```sh
python3.12 -B -m unittest tasks/01-data-us-lf-semiconductor-pit-data-governance/tests/test_pit.py
```
