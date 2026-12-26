"""Compare the author strategies to the same three baselines as the independent verifier."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from engine import compute_reward, make_constraints
from score import _run_frozen_baseline

ANCHORS = ROOT / "tests/scoring_anchors.json"


def compare(panel, start, end, rows):
    cfg = json.loads(ANCHORS.read_text())
    constraints = make_constraints(cfg["mode"])
    base = {
        key: _run_frozen_baseline(panel, entry["name"], constraints, start, end, 21)
        for key, entry in cfg["baselines"].items()
    }
    days = list(range(start + 2, end + 3))
    for key, result in base.items():
        if not result.valid or result.return_day_ids != days:
            raise ValueError(f"Invalid baseline {key}: {result.violation_reason}")
    methods = {}
    for name, result in rows.items():
        if not result.valid:
            methods[name] = dict(valid=False, reason=result.violation_reason, reward=0.0)
            continue
        metrics = compute_reward(result, base, cfg)
        methods[name] = dict(
            valid=True, vol=result.annualized_vol, turnover=result.annualized_turnover, **metrics
        )
    return dict(baseline_vols={k: r.annualized_vol for k, r in base.items()}, methods=methods)
