"""Causal factor selection: full-spectrum non-negative decorrelation with persistent-failure gating."""

import argparse
from collections import deque
import json
import os
from pathlib import Path
import sys
from typing import NamedTuple

# The cross-sectional matrices have 100 factor columns; single-threaded BLAS avoids contention.
for variable in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
    os.environ[variable] = "1"

import numpy as np
import pyarrow.parquet as pq
from scipy.optimize import minimize

FACTORS = tuple(f"factor{i}" for i in range(1, 101))
WINDOW = 480
CORR_WINDOW = 180
HALF_LIFE = 240.0
RECENT_HALF_LIFE = 120.0
UPDATE_INTERVAL = 21
MAX_HORIZON = 5
CORR_RIDGE = 0.15


class Day(NamedTuple):
    instruments: np.ndarray
    adjusted_open: np.ndarray
    factors: np.ndarray


def standardize(matrix):
    centered = matrix - matrix.mean(axis=0)
    scale = np.sqrt(np.mean(centered * centered, axis=0))
    return np.divide(centered, scale, out=np.zeros_like(centered), where=scale > 1e-12)


def make_target(returns):
    unique_returns, inverse, counts = np.unique(returns, return_inverse=True, return_counts=True)
    if len(unique_returns) < 2:
        return None
    midranks = np.cumsum(counts) - (counts + 1) / 2.0
    rank_part = standardize(midranks[inverse][:, None])[:, 0]
    clipped = np.clip(returns, *np.quantile(returns, [0.005, 0.995]))
    clip_part = standardize(clipped[:, None])[:, 0]
    return 0.5 * rank_part + 0.5 * clip_part


def history_files(history, max_files):
    calendar = history / "calendar.json"
    if calendar.is_file():
        dates = json.loads(calendar.read_text())
        return [history / f"{date:04d}.parquet" for date in dates[-max_files:]]
    files = sorted(
        path for path in history.glob("*.parquet")
        if len(path.stem) == 4 and path.stem.isascii() and path.stem.isdigit()
    )
    return files[-max_files:]


def solve_nonnegative_decorrelation(sigma, target):
    """Minimize 0.5 * u^T sigma u - target^T u subject to u >= 0."""
    n = len(target)
    u0 = np.maximum(target / np.maximum(np.diag(sigma), 1e-6), 0.0)
    if u0.sum() <= 1e-12:
        return np.ones(n) / n

    def objective(u):
        su = sigma @ u
        return 0.5 * float(u @ su) - float(target @ u)

    def gradient(u):
        return sigma @ u - target

    result = minimize(
        objective,
        u0,
        jac=gradient,
        method="L-BFGS-B",
        bounds=[(0.0, None)] * n,
        options={"ftol": 1e-12, "gtol": 1e-10, "maxiter": 400},
    )
    weights = np.maximum(result.x, 0.0)
    return weights if np.isfinite(weights).all() and weights.sum() > 1e-12 else u0


class CausalDecorrelatedSelection:
    def __init__(self, history):
        self.days = deque(maxlen=MAX_HORIZON + 2)
        self.ic1_hist = deque(maxlen=WINDOW)
        self.ic5_hist = deque(maxlen=WINDOW)
        self.xcov_hist = deque(maxlen=CORR_WINDOW)
        self.directive = None
        self.decisions = 0
        for path in history_files(history, WINDOW + MAX_HORIZON + 2):
            self.observe(path)

    def observe(self, path):
        cols = ["instrument", "prev_open", "prev_adj", *FACTORS]
        table = pq.read_table(path, columns=cols, use_threads=False)
        instruments = table["instrument"].to_numpy()
        prev_open = table["prev_open"].to_numpy() * table["prev_adj"].to_numpy()
        matrix = np.column_stack([table[name].to_numpy() for name in FACTORS]).astype(np.float64)
        for col in matrix.T:
            valid = np.isfinite(col)
            if not valid.all():
                col[~valid] = np.median(col[valid]) if valid.any() else 0.0
        factors = standardize(matrix)
        self.days.append(Day(instruments, prev_open, factors.astype(np.float32)))
        self.xcov_hist.append((factors.T @ factors / len(factors)).astype(np.float32))
        if len(self.days) >= 3:
            self._record_ic(1, self.ic1_hist)
        if len(self.days) >= 7:
            self._record_ic(5, self.ic5_hist)

    def _record_ic(self, horizon, buffer):
        signal = self.days[-(horizon + 2)]
        entry = self.days[-(horizon + 1)]
        exit_ = self.days[-1]
        _, i_sig, i_ent = np.intersect1d(signal.instruments, entry.instruments, return_indices=True)
        _, pair, i_ext = np.intersect1d(entry.instruments[i_ent], exit_.instruments, return_indices=True)
        initial = entry.adjusted_open[i_ent[pair]]
        final = exit_.adjusted_open[i_ext]
        valid = np.isfinite(initial) & (initial > 0) & np.isfinite(final) & (final > 0)
        if valid.sum() < 50:
            return
        returns = final[valid] / initial[valid] - 1.0
        target = make_target(returns)
        if target is None:
            return
        rows = signal.factors[i_sig[pair[valid]]].astype(np.float64)
        buffer.append((rows.T @ target) / len(target))

    def _weighted_tstat(self, sequence, half_life, horizon):
        arr = np.asarray(sequence, dtype=np.float64)
        age = np.arange(len(arr) - 1, -1, -1, dtype=np.float64)
        decay = np.exp2(-age / half_life)
        decay /= decay.sum()
        mean = decay @ arr
        variance = np.sum(decay[:, None] * (arr - mean) ** 2, axis=0) / max(1.0 - float(decay @ decay), 1e-8)
        effective_n = 1.0 / float(decay @ decay)
        stderr = np.sqrt(np.maximum(variance, 1e-10) / max(effective_n / horizon, 1.0))
        return mean / stderr

    def fit(self):
        xcov = np.mean(np.asarray(self.xcov_hist, dtype=np.float64), axis=0)
        scale = np.sqrt(np.maximum(np.diag(xcov), 1e-12))
        corr = xcov / np.outer(scale, scale)
        corr = 0.5 * (corr + corr.T)
        sigma = corr + CORR_RIDGE * np.eye(len(FACTORS))

        target = np.ones(len(FACTORS))
        if len(self.ic5_hist) >= 60:
            t1_long = self._weighted_tstat(self.ic1_hist, HALF_LIFE, 1)
            t5_long = self._weighted_tstat(self.ic5_hist, HALF_LIFE, 5)
            t5_recent = self._weighted_tstat(self.ic5_hist, RECENT_HALF_LIFE, 5)
            # Suppress a factor only when long-horizon 1d & 5d and recent 5d all confirm persistent decay.
            failing = (t1_long < -0.5) & (t5_long < -0.5) & (t5_recent < -0.5)
            severity = np.minimum(t5_long, t5_recent)
            target = np.where(failing, np.clip(np.exp(severity + 0.5), 0.0, 1.0), 1.0)

        weights = solve_nonnegative_decorrelation(sigma, target)
        total = float(np.abs(weights).sum())
        if not np.isfinite(total) or total <= 0:
            weights = np.ones(len(FACTORS)) / len(FACTORS)
        else:
            weights = weights / total

        return {
            "weights": {name: float(val) for name, val in zip(FACTORS, weights) if abs(val) > 1e-8},
            "neutralize": "none",
            "standardize": True,
        }

    def __call__(self, path):
        self.observe(path)
        if self.decisions % UPDATE_INTERVAL == 0 or self.directive is None:
            self.directive = self.fit()
        self.decisions += 1
        return self.directive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, required=True)
    args = parser.parse_args()
    policy = CausalDecorrelatedSelection(args.history)
    for line in sys.stdin:
        directive = policy(Path(line.rstrip("\n")))
        print(json.dumps(directive, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
