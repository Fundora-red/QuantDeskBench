# Data guide for adaptive order execution

- **Data access** — [Obtain the data separately](../../../../README.md#data-access--setup). The package takes about 116 MiB after extraction. Using your own market data changes the evaluation scenarios and scores.
- **Coverage** — The slices contain ten levels of order book depth and individual order, cancellation, and trade events for 500 anonymized A-shares (`s001`–`s500`). The data omit actual security codes and calendar dates. Timestamps are integer milliseconds since midnight. The public development set includes `train/` (34 trading days) and `validation/` (4 trading days).
- **Fields and requirements** — [data_dictionary.md](../../spec/data_dictionary.md) · [field_dictionary.json](../../spec/field_dictionary.json) · [Task instructions](../../../instruction.md)

## Input format and directory layout

The raw input directory specified by `--input "$EXECUTION_DATA_DIR"` must contain `train/`, `validation/`, and `test/`, covering strictly chronological, nonoverlapping periods in that order. Each `<slice_id>.gz` file contains a gzip-compressed UTF-8 JSON object. See [data_dictionary.md](../../spec/data_dictionary.md) for the full schema and [field_dictionary.json](../../spec/field_dictionary.json) for tuple positions.

`train_full_day_volume` records full-day volume in `train/` for estimating historical liquidity priors and is `null` in `validation/` and `test/`. If raw CSV files use a security code column other than the default `证券代码`, set `LEVEL2_SYMBOL_COLUMN` to that column name before conversion. Unlike this raw input directory, `prepare_data.py --out <out>` writes staged `public/` and `private/` subdirectories directly under `<out>` (organizing slices alongside generated indexes, contracts, and context files). These correspond to `data/public/` and `data/private/` when placed under the task root's `data/` directory, or can be kept externally and passed via `QDB_DATA_DIR=<out>`.

## Setup and execution

Extract the release package into the task root. See the [quickstart](../../../../README.md#quickstart) for launch commands.

- `data/public/` contains training and validation slices, indexes, contracts, and `validation_context.json`. The public validation service uses only these data.
- `data/private/` contains test slices, `private_inventory.json`, `frozen_context.json` (evaluation settings), and `seals.json` (data integrity checks).

Maintainers should run the commands below from the task root. To reproduce the original 501 scenarios, point `--frozen-tests` to the original 1.3.0 scoring directory containing `scoring.json` and `private_data/`. Omitting this option regenerates scenarios from the slices, so results apply only to the local snapshot. The output directory must be outside both the repository and the input directory and must not already exist. Older releases may use Chinese descriptions for `symbol` and `day_index`. These describe the anonymized security ID and trading day index. The field names and values are unchanged. New bundles built with `authoring/prepare_data.py` copy the latest `field_dictionary.json`.

```sh
python3.12 -B authoring/prepare_data.py --input "$EXECUTION_DATA_DIR" --frozen-tests "$FROZEN_TESTS" --out "$HOME/r2a-staged/data"
QDB_DATA_DIR="$HOME/r2a-staged/data" uvx --from harbor==0.25.0 harbor run --path . --agent oracle
```
