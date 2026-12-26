#!/usr/bin/env python3
"""
Frozen strong baseline (Daily-LW-GMVP) shared identically by public_check.py
and tests/score.py for QuantBench 3.1-02 and 3.1-02-1.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Tuple

import cvxpy as cp
import numpy as np
from sklearn.covariance import LedoitWolf

from engine import HistoryView


def _tradable_mask(
    state: Dict[str, Any], stock_ids: List[str], min_adv20: float
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    prev_w = np.array([state["prev_weights"].get(s, 0.0) for s in stock_ids], dtype=np.float64)
    st = state["status"]
    adv = state["adv20"]
    active = np.array([st[s] == "ACTIVE" for s in stock_ids], dtype=bool)
    susp = np.array([st[s] == "SUSPENDED" for s in stock_ids], dtype=bool)
    liquid = np.array([adv[s] >= min_adv20 for s in stock_ids], dtype=bool)
    return active & liquid, susp, prev_w


class DailyLWCovEstimator:
    """252-day close-to-close return Ledoit-Wolf shrinkage covariance estimator."""

    def __init__(self, window: int = 252, refresh_every: int = 10) -> None:
        self.window = window
        self.refresh_every = refresh_every
        self._last_day: int = -999
        self._cached_cov: np.ndarray | None = None

    def fit_and_estimate(
        self, history: HistoryView, day_id: int, universe_ids: List[str]
    ) -> Dict[str, Any]:
        if self._cached_cov is None or (day_id - self._last_day) >= self.refresh_every:
            rets = np.nan_to_num(history.tail_returns(self.window), nan=0.0)
            rets = np.clip(rets, -0.25, 0.25)
            lw = LedoitWolf(assume_centered=False).fit(rets)
            cov = 0.5 * (lw.covariance_ + lw.covariance_.T) + np.eye(rets.shape[1]) * 1e-7
            self._cached_cov = cov
            self._last_day = day_id
        return {"cov": self._cached_cov, "stock_ids": universe_ids}


def _solve_qp_long_only(cov_sub: np.ndarray, cap: float, rem_gross: float) -> np.ndarray:
    m = cov_sub.shape[0]
    w = cp.Variable(m)
    prob = cp.Problem(
        cp.Minimize(cp.quad_form(w, cp.psd_wrap(cov_sub))),
        [w >= 0.0, w <= cap, cp.sum(w) == rem_gross],
    )
    prob.solve(solver=cp.OSQP, eps_abs=1e-7, eps_rel=1e-7, max_iter=10000)
    if w.value is None:
        prob.solve(solver=cp.CLARABEL)
    sol = np.clip(np.asarray(w.value, dtype=np.float64), 0.0, cap)
    return sol * (rem_gross / max(float(sol.sum()), 1e-12))


def _solve_qp_long_short(
    cov_sub: np.ndarray,
    prev_sub: np.ndarray,
    cap: float,
    rem_gross: float,
    net_min: float,
    net_max: float,
    frozen_net: float,
) -> np.ndarray:
    m = cov_sub.shape[0]
    if np.sum(np.abs(prev_sub)) > 0.5:
        s = np.where(prev_sub >= 0.0, 1.0, -1.0)
    else:
        _, eigvecs = np.linalg.eigh(cov_sub)
        v0 = eigvecs[:, 0]
        s = np.where(v0 >= np.median(v0), 1.0, -1.0)

    min_side = int(math.ceil(0.45 * rem_gross / cap)) + 2
    if np.sum(s > 0) < min_side or np.sum(s < 0) < min_side:
        ord_d = np.argsort(np.diag(cov_sub))
        s = np.ones(m, dtype=np.float64)
        s[ord_d[1::2]] = -1.0

    best_w = None
    best_obj = float("inf")
    cov_psd = cp.psd_wrap(cov_sub)
    for it in range(2):
        u = cp.Variable(m, nonneg=True)
        w_expr = cp.multiply(s, u)
        cons = [
            u <= cap,
            cp.sum(u) == rem_gross,
            cp.sum(w_expr) + frozen_net >= net_min,
            cp.sum(w_expr) + frozen_net <= net_max,
        ]
        prob = cp.Problem(cp.Minimize(cp.quad_form(w_expr, cov_psd)), cons)
        prob.solve(solver=cp.OSQP, eps_abs=1e-7, eps_rel=1e-7, max_iter=12000)
        if u.value is None:
            prob.solve(solver=cp.CLARABEL)
        if u.value is None:
            break
        u_val = np.clip(np.asarray(u.value, dtype=np.float64), 0.0, cap)
        w_val = s * u_val
        val_obj = float(w_val @ cov_sub @ w_val)
        if val_obj < best_obj:
            best_obj = val_obj
            best_w = w_val
        if it == 0:
            grad = cov_sub @ w_val
            near_zero = u_val < 1e-5
            if np.any(near_zero):
                new_s = s.copy()
                new_s[near_zero] = np.where(grad[near_zero] <= 0.0, 1.0, -1.0)
                if np.sum(new_s > 0) >= min_side and np.sum(new_s < 0) >= min_side:
                    s = new_s

    if best_w is None:
        best_w = np.zeros(m, dtype=np.float64)
        half = m // 2
        best_w[:half] = (0.5 * rem_gross) / half
        best_w[half : 2 * half] = -(0.5 * rem_gross) / half
    else:
        g = float(np.sum(np.abs(best_w)))
        if g > 1e-12:
            best_w = best_w * (rem_gross / g)
    return best_w


class DailyLWGMVPBuilder:
    def __init__(self, rebalance_every: int = 10) -> None:
        self.rebalance_every = rebalance_every
        self._step = 0

    def generate_weights(
        self, cov_out: Dict[str, Any], state: Dict[str, Any], constraints: Dict[str, Any]
    ) -> Dict[str, float]:
        sids = cov_out["stock_ids"]
        cov = cov_out["cov"]
        tradable, susp, prev_w = _tradable_mask(state, sids, constraints["min_adv20_usd"])
        cap = constraints["max_abs_weight"]
        mode = constraints["mode"]

        self._step += 1
        if self._step > 1 and (self._step - 1) % self.rebalance_every != 0:
            w_hold = np.zeros(len(sids), dtype=np.float64)
            w_hold[susp] = prev_w[susp]
            if mode == "long_only":
                w_hold[tradable] = np.clip(prev_w[tradable], 0.0, cap)
                rem = max(0.0, 1.0 - float(np.sum(w_hold[susp])))
                s_act = float(np.sum(w_hold[tradable]))
                if s_act > 0.5 and np.all(w_hold[tradable] * (rem / s_act) <= cap + 1e-6):
                    w_hold[tradable] *= rem / s_act
                    return {s: float(w_hold[i]) for i, s in enumerate(sids)}
            else:
                w_hold[tradable] = np.clip(prev_w[tradable], -cap, cap)
                rem = max(0.0, 1.0 - float(np.sum(np.abs(w_hold[susp]))))
                g_act = float(np.sum(np.abs(w_hold[tradable])))
                if g_act > 0.5 and np.all(np.abs(w_hold[tradable]) * (rem / g_act) <= cap + 1e-6):
                    w_hold[tradable] *= rem / g_act
                    net = float(np.sum(w_hold))
                    if constraints["net_exposure_min"] + 1e-3 <= net <= constraints["net_exposure_max"] - 1e-3:
                        return {s: float(w_hold[i]) for i, s in enumerate(sids)}

        idx = np.where(tradable)[0]
        w = np.zeros(len(sids), dtype=np.float64)
        w[susp] = prev_w[susp]
        frozen_net = float(np.sum(w[susp]))
        rem_gross = (
            max(0.0, 1.0 - frozen_net)
            if mode == "long_only"
            else max(0.0, 1.0 - float(np.sum(np.abs(w[susp]))))
        )
        cov_sub = cov[np.ix_(idx, idx)]
        if mode == "long_only":
            sol = _solve_qp_long_only(cov_sub, cap, rem_gross)
        else:
            sol = _solve_qp_long_short(
                cov_sub,
                prev_w[idx],
                cap,
                rem_gross,
                constraints["net_exposure_min"],
                constraints["net_exposure_max"],
                frozen_net,
            )
        w[idx] = sol
        return {s: float(w[i]) for i, s in enumerate(sids)}


class LowBetaCovEstimator:
    """126-day trailing market-beta estimator (closed-form, solver-free)."""

    def __init__(self, window: int = 126, refresh_every: int = 10) -> None:
        self.window = window
        self.refresh_every = refresh_every
        self._last_day: int = -999
        self._cached_beta: np.ndarray | None = None

    def fit_and_estimate(
        self, history: HistoryView, day_id: int, universe_ids: List[str]
    ) -> Dict[str, Any]:
        if self._cached_beta is None or (day_id - self._last_day) >= self.refresh_every:
            rets = np.nan_to_num(history.tail_returns(self.window), nan=0.0)
            mkt = np.mean(rets, axis=1)
            mkt_c = mkt - np.mean(mkt)
            var_m = max(float(np.mean(mkt_c ** 2)), 1e-8)
            rets_c = rets - np.mean(rets, axis=0, keepdims=True)
            beta = np.mean(rets_c * mkt_c[:, None], axis=0) / var_m
            self._cached_beta = beta
            self._last_day = day_id
        return {"beta": self._cached_beta, "stock_ids": universe_ids}


class LowBetaBuilder:
    """Long-only top-K lowest-beta equal-weighted portfolio (rebalanced every N days)."""

    def __init__(self, rebalance_every: int = 10, top_k: int = 60) -> None:
        self.rebalance_every = rebalance_every
        self.top_k = top_k
        self._step = 0

    def generate_weights(
        self, cov_out: Dict[str, Any], state: Dict[str, Any], constraints: Dict[str, Any]
    ) -> Dict[str, float]:
        sids = cov_out["stock_ids"]
        beta = cov_out["beta"]
        tradable, susp, prev_w = _tradable_mask(state, sids, constraints["min_adv20_usd"])
        cap = float(constraints["max_abs_weight"])

        self._step += 1
        if self._step > 1 and (self._step - 1) % self.rebalance_every != 0:
            w_hold = np.zeros(len(sids), dtype=np.float64)
            w_hold[susp] = prev_w[susp]
            w_hold[tradable] = np.clip(prev_w[tradable], 0.0, cap)
            rem = max(0.0, 1.0 - float(np.sum(w_hold[susp])))
            s_act = float(np.sum(w_hold[tradable]))
            if s_act > 0.5 and np.all(w_hold[tradable] * (rem / s_act) <= cap + 1e-6):
                w_hold[tradable] *= rem / s_act
                return {s: float(w_hold[i]) for i, s in enumerate(sids)}

        idx = np.where(tradable)[0]
        w = np.zeros(len(sids), dtype=np.float64)
        w[susp] = prev_w[susp]
        rem = max(0.0, 1.0 - float(np.sum(w[susp])))
        if len(idx) > 0 and rem > 0.0:
            order = idx[np.argsort(beta[idx], kind="mergesort")]
            min_needed = int(math.ceil(rem / cap))
            k = max(min(self.top_k, len(order)), min(min_needed, len(order)))
            chosen = order[:k]
            wt = np.full(len(chosen), rem / len(chosen), dtype=np.float64)
            wt = np.minimum(wt, cap)
            wt = wt * (rem / max(float(np.sum(wt)), 1e-12))
            w[chosen] = wt
        return {s: float(w[i]) for i, s in enumerate(sids)}


class InverseVolCovEstimator:
    """60-day trailing inverse-volatility risk estimator (closed-form, solver-free)."""

    def __init__(self, window: int = 60, refresh_every: int = 10) -> None:
        self.window = window
        self.refresh_every = refresh_every
        self._last_day: int = -999
        self._cached_vol: np.ndarray | None = None

    def fit_and_estimate(
        self, history: HistoryView, day_id: int, universe_ids: List[str]
    ) -> Dict[str, Any]:
        if self._cached_vol is None or (day_id - self._last_day) >= self.refresh_every:
            rets = np.nan_to_num(history.tail_returns(self.window), nan=0.0)
            rets = rets - np.mean(rets, axis=0, keepdims=True)
            self._cached_vol = np.maximum(np.std(rets, axis=0), 1e-6)
            self._last_day = day_id
        return {"vol": self._cached_vol, "stock_ids": universe_ids}


class InverseVolBuilder:
    """Long-only capped inverse-volatility full-universe portfolio."""

    def generate_weights(
        self, cov_out: Dict[str, Any], state: Dict[str, Any], constraints: Dict[str, Any]
    ) -> Dict[str, float]:
        sids = cov_out["stock_ids"]
        vols = cov_out["vol"]
        cap = float(constraints["max_abs_weight"])
        min_adv = float(constraints["min_adv20_usd"])
        st = state["status"]
        adv = state["adv20"]
        prev_w = state["prev_weights"]

        frozen = {s: float(prev_w.get(s, 0.0)) for s in sids if st[s] == "SUSPENDED"}
        raw = {
            s: 1.0 / float(v)
            for s, v in zip(sids, vols)
            if st[s] == "ACTIVE" and adv[s] >= min_adv
        }
        budget = max(0.0, 1.0 - sum(frozen.values()))
        while raw and budget > 0.0:
            total_raw = sum(raw.values())
            if total_raw <= 1e-12:
                break
            scale = budget / total_raw
            capped = [s for s, val in raw.items() if val * scale > cap]
            if not capped:
                return frozen | {s: val * scale for s, val in raw.items()}
            for s in capped:
                frozen[s] = cap
                budget = max(0.0, budget - cap)
                del raw[s]
        return frozen


