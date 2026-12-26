"""Materialize the public and private partitions of the frozen B2 panel."""

import argparse
import hashlib
import json
from pathlib import Path

import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    meta = json.loads((HERE / "public_meta.json").read_text())
    plan = json.loads((HERE.parent / "data/private/eval_plan.json").read_text())
    expected = plan["full_market_daily_sha256"]
    if hashlib.sha256(args.panel.read_bytes()).hexdigest() != expected:
        raise ValueError("Unexpected full panel digest")
    table = pq.read_table(args.panel, filters=[("day_id", "<=", meta["public_day_id_max"])])
    if table.num_rows != 626484 or len(table["stock_id"].unique()) != meta["n_stocks"]:
        raise ValueError("Unexpected development split")
    hidden = pq.read_table(args.panel, filters=[("day_id", ">", meta["public_day_id_max"])])
    if hidden.num_rows != 489 * meta["n_stocks"]:
        raise ValueError("Unexpected evaluation split")
    public = args.out / "public"
    private = args.out / "private"
    args.out.mkdir(parents=True, exist_ok=False)
    public.mkdir()
    private.mkdir()
    pq.write_table(hidden, private / "market_daily.parquet")
    panel = public / "market_daily.parquet"
    pq.write_table(table, panel)
    meta["market_daily_sha256"] = hashlib.sha256(panel.read_bytes()).hexdigest()
    plan["public_market_daily_sha256"] = meta["market_daily_sha256"]
    plan["private_market_daily_sha256"] = hashlib.sha256((private / panel.name).read_bytes()).hexdigest()
    (private / "eval_plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    (public / "public_meta.json").write_text(json.dumps(meta, indent=2) + "\n")


if __name__ == "__main__":
    main()
