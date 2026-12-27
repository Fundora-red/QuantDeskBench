# Data guide for predicting 6-second microprice returns from A-share order flow

- **Data access** — [Obtain the data separately](../../../../README.md#data-access--setup). The package takes about 1.41 GiB after extraction. Use market data and a scoring configuration that match task version `1.4.0`.
- **Coverage** — Each standardized JSON file contains order book snapshots and tick-by-tick order flow for one Shenzhen A-share security-day. Files use anonymized security and trading day IDs and timestamps in milliseconds since midnight. The public data includes `train/` (14 trading days × 25 stocks) and `validation/` (the same stocks over the next 4 trading days). After excluding 1 security-day with no valid labels, the validation set contains 99 files. Observation fields include `ts_ms`, `session_end_ms`, `book`, `quote_age_ms`, and `events`.
- **Fields and requirements** — [scoring.json](scoring.json) · [Task instructions](../../../instruction.md)

## Data layout and local tools

Extract the release package into the task root and check the contents below. We recommend running a Linux container on native amd64 or arm64 hardware. Cross-architecture emulation can cause sandbox preflight checks to fail.

- `data/public/` contains `train/`, `validation/`, and `scoring.json`.
- `data/private/` contains `test/`, `inventory.json`, and `calibration.json`.

From the task root, maintainers can run `python3.12 -B authoring/assemble.py /path/to/release` to verify and prepare a legacy snapshot. Run `python3.12 -B authoring/test_engineering.py` for synthetic engineering tests that require no market data. See the [quickstart](../../../../README.md#quickstart) for container commands.

When converting raw CSV files, the SDK reads the `证券代码` (security code) column by default. If the source uses a different header, set `LEVEL2_SYMBOL_COLUMN` to that header. For example, use `LEVEL2_SYMBOL_COLUMN=万得代码` for the Wind code column.
