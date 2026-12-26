#!/usr/bin/env python3
"""
Public development check tool using the identical strictly-causal backtest
and constraint-verification engine as the hidden verifier.

Reports public-period compliance, realized annualized volatility, and turnover
without disclosing private scoring parameters or baseline implementations.

Usage:
  python3 /app/framework/public_check.py --submission /app/submission
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

FRAMEWORK_DIR = Path(__file__).resolve().parent
if str(FRAMEWORK_DIR) not in sys.path:
    sys.path.insert(0, str(FRAMEWORK_DIR))

from engine import (
    MarketPanel,
    make_constraints,
    run_backtest,
)


def load_submission(sub_dir: Path):
    cov_path = sub_dir / "cov_estimator.py"
    bld_path = sub_dir / "portfolio_builder.py"
    if not cov_path.is_file() or not bld_path.is_file():
        raise FileNotFoundError(f"Missing cov_estimator.py or portfolio_builder.py in {sub_dir}")

    if str(sub_dir) not in sys.path:
        sys.path.insert(0, str(sub_dir))

    spec_c = importlib.util.spec_from_file_location("sub_cov_estimator", cov_path)
    mod_c = importlib.util.module_from_spec(spec_c)
    spec_c.loader.exec_module(mod_c)

    spec_b = importlib.util.spec_from_file_location("sub_portfolio_builder", bld_path)
    mod_b = importlib.util.module_from_spec(spec_b)
    spec_b.loader.exec_module(mod_b)

    return mod_c.CovarianceEstimator(), mod_b.PortfolioBuilder()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--submission", type=Path, default=Path("/app/submission"))
    parser.add_argument("--data-dir", type=Path, default=Path("/app/data/input_files"))
    args = parser.parse_args()

    contract = json.loads((FRAMEWORK_DIR / "contract.json").read_text(encoding="utf-8"))
    pub_meta = json.loads((args.data_dir / "public_meta.json").read_text(encoding="utf-8"))
    pub_df = pd.read_parquet(args.data_dir / "market_daily.parquet")
    panel = MarketPanel(pub_df)

    mode = contract["mode"]
    constraints = make_constraints(mode)
    dec_start = int(pub_meta["public_eval_start_day_id"])
    dec_end = int(pub_meta["public_day_id_max"]) - 2

    cov_est, builder = load_submission(args.submission)
    t1 = time.perf_counter()
    cand_res = run_backtest(
        panel,
        cov_est,
        builder,
        constraints,
        dec_start,
        dec_end,
        subwindow_days=42,
    )
    t_cand = time.perf_counter() - t1

    report = {
        "mode": mode,
        "public_decision_range": [dec_start, dec_end],
        "candidate": {
            "valid": cand_res.valid,
            "violation_reason": cand_res.violation_reason,
            "annualized_vol": round(cand_res.annualized_vol, 6) if cand_res.valid else None,
            "annualized_return": round(cand_res.annualized_return, 6) if cand_res.valid else None,
            "annualized_turnover": round(cand_res.annualized_turnover, 4) if cand_res.valid else None,
            "passive_freeze_events": cand_res.passive_freeze_events,
            "delisting_liquidations": cand_res.delisting_liquidations,
            "elapsed_sec": round(t_cand, 2),
        },
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not cand_res.valid:
        sys.exit(1)


if __name__ == "__main__":
    main()
