"""Fixed author strategies for paired diagnostics. Use trusted code only."""

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from sklearn.covariance import OAS
from sklearn.utils.extmath import randomized_svd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "solution")]
from baseline import DailyLWCovEstimator, DailyLWGMVPBuilder, LowBetaCovEstimator, LowBetaBuilder
from cov_estimator import CovarianceEstimator
from portfolio_builder import PortfolioBuilder
from engine import make_constraints, run_backtest

NAMES = [
    "EW",
    "IV60",
    "LowVol60",
    "LowBeta",
    "Sample",
    "LW",
    "LW126",
    "LW504",
    "OAS",
    "EWMA",
    "Multi",
    "PCA",
    "FactorShrink",
    "Oracle",
    "Blend",
]


class Estimate:
    def __init__(self, name, traces, start):
        self.start = start
        self.name = name
        self.traces = traces
        self.last = -100
        self.multi = CovarianceEstimator()
        self.lw = DailyLWCovEstimator()

    def fit_and_estimate(self, history, day_id, universe_ids):
        if day_id - self.last < 10:
            return self.out
        self.last = day_id
        x = np.nan_to_num(history.tail_returns(252))
        x = x - x.mean(axis=0)
        out = {"stock_ids": universe_ids}
        if self.name in ("EW", "IV60", "LowVol60"):
            out["beta"] = np.maximum(x[-60:].std(axis=0), 1e-6)
        elif self.name == "Sample":
            out["cov"] = x.T @ x / len(x)
        elif self.name == "OAS":
            out["cov"] = OAS(assume_centered=True).fit(x).covariance_
        elif self.name == "EWMA":
            w = np.exp2(np.arange(1 - len(x), 1) / 63)
            out["cov"] = (x.T * (w / w.sum())) @ x
        elif self.name in ("PCA", "FactorShrink"):
            _, s, v = randomized_svd(x, 10, random_state=0)
            factors = (v.T * (s**2 / len(x))) @ v
            residual = x.T @ x / len(x) - factors
            keep = 0.5 if self.name == "FactorShrink" else 0
            out["cov"] = factors + keep * residual + (1 - keep) * np.diag(residual.diagonal())
        elif self.name == "Blend":
            # At t, return t is available. First evaluated return is start+2.
            stop = day_id - self.start - 1
            risk = np.ones(2)
            if stop >= 42:
                risk = self.traces[:, max(0, stop - 126) : stop].std(axis=1)
            weights = np.maximum(risk, 1e-8) ** -2
            matrices = [
                model.fit_and_estimate(history, day_id, universe_ids)["cov"]
                for model in (self.lw, self.multi)
            ]
            out["cov"] = np.average(matrices, axis=0, weights=weights)
        else:
            raise ValueError(self.name)
        self.out = out
        return out


class Weighted:
    def __init__(self, equal):
        self.equal = equal

    def generate_weights(self, cov, state, constraints):
        ids = cov["stock_ids"]
        frozen = {
            s: state["prev_weights"].get(s, 0) for s in ids if state["status"][s] == "SUSPENDED"
        }
        raw = {
            s: 1 if self.equal else 1 / risk
            for s, risk in zip(ids, cov["beta"])
            if state["status"][s] == "ACTIVE" and state["adv20"][s] >= constraints["min_adv20_usd"]
        }
        budget = 1 - sum(frozen.values())
        while raw:
            scale = budget / sum(raw.values())
            capped = [s for s in raw if raw[s] * scale > constraints["max_abs_weight"]]
            if not capped:
                return frozen | {s: v * scale for s, v in raw.items()}
            for s in capped:
                frozen[s] = constraints["max_abs_weight"]
                budget -= frozen[s]
                del raw[s]
        return frozen


def evaluate(name, panel, start, end, traces=None):
    model, builder = Estimate(name, traces, start), DailyLWGMVPBuilder()
    if name in ("EW", "IV60"):
        builder = Weighted(name == "EW")
    if name in ("LowVol60", "LowBeta"):
        builder = LowBetaBuilder()
    if name == "LowBeta":
        model = LowBetaCovEstimator()
    if name.startswith("LW"):
        model = DailyLWCovEstimator(window=int(name[2:] or 252))
    if name in ("Multi", "Oracle"):
        model = CovarianceEstimator()
    if name in ("Oracle", "Blend"):
        builder = PortfolioBuilder()
    result = run_backtest(
        panel, model, builder, make_constraints("long_only"), start, end, subwindow_days=21
    )
    print(name, result.violation_reason, result.annualized_vol, file=sys.stderr, flush=True)
    return result


def main():
    from audit_split import load_split
    from compare import compare

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["development", "evaluation"], default="development")
    parser.add_argument("--methods", nargs="+", choices=NAMES, default=NAMES)
    args = parser.parse_args()
    panel, start, end, meta = load_split(args.split)
    wanted = set(args.methods)
    required = wanted | ({"LW", "Oracle"} if "Blend" in wanted else set())
    results = {}
    for name in NAMES:
        if name not in required:
            continue
        traces = None
        if name == "Blend":
            inputs = [results[k] for k in ("LW", "Oracle")]
            if (
                not all(r.valid for r in inputs)
                or inputs[0].return_day_ids != inputs[1].return_day_ids
            ):
                raise ValueError("Blend requires two valid aligned histories")
            traces = np.array([r.daily_net_returns for r in inputs])
        results[name] = evaluate(name, panel, start, end, traces)
    rows = {name: r for name, r in results.items() if name in wanted}
    diagnostics = compare(panel, start, end, rows)
    print(json.dumps(dict(split=meta, **diagnostics), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
