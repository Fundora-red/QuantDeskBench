"""Oracle portfolio builder for 3.1-02 (Long-Only MinVar)."""

from __future__ import annotations

from typing import Any, Dict

import cvxpy as cp
import numpy as np


class PortfolioBuilder:
    def __init__(self, tc_l1: float = 1.5e-6, l2_reg: float = 0.0, rebalance_every: int = 10) -> None:
        self.tc_l1 = tc_l1
        self.l2_reg = l2_reg
        self.rebalance_every = rebalance_every
        self._step = 0

    def generate_weights(
        self, cov_output: Dict[str, Any], state: Dict[str, Any], constraints: Dict[str, Any]
    ) -> Dict[str, float]:
        sids = cov_output["stock_ids"]
        cov = cov_output["cov"]
        st = state["status"]
        adv = state["adv20"]
        prev_w = np.array([state["prev_weights"].get(s, 0.0) for s in sids], dtype=np.float64)
        min_adv = float(constraints["min_adv20_usd"])
        cap = float(constraints["max_abs_weight"])

        active = np.array([st[s] == "ACTIVE" for s in sids], dtype=bool)
        susp = np.array([st[s] == "SUSPENDED" for s in sids], dtype=bool)
        liquid = np.array([adv[s] >= min_adv for s in sids], dtype=bool)
        tradable = active & liquid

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
        rem_gross = max(0.0, 1.0 - float(np.sum(w[susp])))

        m = len(idx)
        cov_sub = cov[np.ix_(idx, idx)] + self.l2_reg * np.eye(m)
        w_var = cp.Variable(m)
        obj = cp.quad_form(w_var, cp.psd_wrap(cov_sub)) + self.tc_l1 * cp.norm1(w_var - prev_w[idx])
        prob = cp.Problem(cp.Minimize(obj), [w_var >= 0.0, w_var <= cap, cp.sum(w_var) == rem_gross])
        # Fix the update cadence so solver timing cannot change replay weights.
        prob.solve(solver=cp.OSQP, eps_abs=1e-7, eps_rel=1e-7, max_iter=10000,
                   adaptive_rho_interval=25)
        if w_var.value is None:
            prob.solve(solver=cp.CLARABEL)
        sol = np.clip(np.asarray(w_var.value, dtype=np.float64), 0.0, cap)
        sol = sol * (rem_gross / max(float(sol.sum()), 1e-12))
        w[idx] = sol
        return {s: float(w[i]) for i, s in enumerate(sids)}
