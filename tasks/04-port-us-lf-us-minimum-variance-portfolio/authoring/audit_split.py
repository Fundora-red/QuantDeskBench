"""Validate the bundled panel and derive decision and return windows from the task metadata."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from engine import MarketPanel


def load_split(split):
    if split not in ("development", "evaluation"):
        raise ValueError("Expected development or evaluation")
    public = json.loads((ROOT / "data/public/public_meta.json").read_text())
    plan = json.loads((ROOT / "data/private/eval_plan.json").read_text())
    path = ROOT / "data/public/market_daily.parquet"
    digest = sha256(path.read_bytes()).hexdigest()
    if digest != public["market_daily_sha256"]:
        raise ValueError("Panel digest mismatch")
    last = public["public_day_id_max"]
    if last != plan["public_end_day_id"] or plan["n_stocks"] != public["n_stocks"]:
        raise ValueError("Development and evaluation metadata disagree")
    if split == "development":
        start, end = public["public_eval_start_day_id"], last - 2
        stop = last
    else:
        start, end = plan["eval_decision_start_day_id"], plan["eval_decision_end_day_id"]
        stop = plan["eval_return_end_day_id"]
        if (
            start + 2 != plan["eval_return_start_day_id"]
            or start + 2 != last + 1
            or end + 2 != stop
        ):
            raise ValueError("Misaligned t+2 evaluation window")
    frame = pd.read_parquet(path, filters=[("day_id", "<=", stop)])
    if split == "evaluation":
        hidden = ROOT / "data/private/market_daily.parquet"
        digest = sha256(hidden.read_bytes()).hexdigest()
        if digest != plan["private_market_daily_sha256"]:
            raise ValueError("Private panel digest mismatch")
        frame = pd.concat([frame, pd.read_parquet(hidden)], ignore_index=True)
    days = np.arange(public["public_day_id_min"], stop + 1)
    if not np.array_equal(np.sort(frame.day_id.unique()), days):
        raise ValueError("Non-contiguous trading days")
    if (
        frame.stock_id.nunique() != plan["n_stocks"]
        or frame.stock_id.isna().any()
        or len(frame) != len(days) * plan["n_stocks"]
        or frame.duplicated(["stock_id", "day_id"]).any()
    ):
        raise ValueError("Incomplete or duplicate stock-day records")
    if not frame.status.isin(public["status_values"]).all():
        raise ValueError("Unexpected market status")
    meta = dict(
        split=split,
        panel_sha256=digest,
        stocks=plan["n_stocks"],
        rows=len(frame),
        decision_days=[start, end],
        return_days=[start + 2, end + 2],
        observations=end - start + 1,
    )
    return MarketPanel(frame), start, end, meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["development", "evaluation", "both"], default="both")
    args = parser.parse_args()
    splits = ["development", "evaluation"] if args.split == "both" else [args.split]
    print(json.dumps([load_split(name)[3] for name in splits], indent=2))
