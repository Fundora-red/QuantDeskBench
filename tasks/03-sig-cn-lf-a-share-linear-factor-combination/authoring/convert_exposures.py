"""Convert daily feature panels with a shared exposure prefix into the public schema."""
import argparse
from pathlib import Path
import shutil
import sys

import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "environment/tools"))
from portfolio import PUBLIC_COLUMNS, RISK_EXPOSURES


def convert(source, target, prefix):
    panels = sorted(source.glob("[0-9][0-9][0-9][0-9].parquet"))
    if not prefix or not panels:
        raise ValueError("Expected a nonempty prefix and daily feature panels")
    mapping = {prefix + col.split("_prev_", 1)[1]: col for col in RISK_EXPOSURES}
    for path in panels:
        names = [mapping.get(col, col) for col in pq.read_schema(path).names]
        if len(names) != len(set(names)) or set(names) != PUBLIC_COLUMNS:
            raise ValueError(f"Missing, conflicting or unexpected columns in {path.name}")
    target.mkdir(parents=True, exist_ok=False)
    for path in panels:
        table = pq.read_table(path)
        names = [mapping.get(col, col) for col in table.column_names]
        pq.write_table(table.rename_columns(names), target / path.name)
    if (source / "calendar.json").is_file():
        shutil.copyfile(source / "calendar.json", target / "calendar.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--prefix", required=True)
    args = parser.parse_args()
    convert(args.source, args.target, args.prefix)
