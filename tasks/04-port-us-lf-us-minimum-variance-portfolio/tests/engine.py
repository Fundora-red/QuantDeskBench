#!/usr/bin/env python3
"""
Core strictly-causal daily backtest and constraint verification
shared identically by public_check.py and tests/score.py for QuantBench
3.1-02 (Long-Only MinVar) and 3.1-02-1 (Long-Short MinVar).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

STATUS_ACTIVE = 0
STATUS_SUSPENDED = 1
STATUS_DELISTING_LAST_DAY = 2
STATUS_DELISTED = 3
STATUS_NOT_LISTED = 4

STATUS_STR_TO_INT = {
    "ACTIVE": STATUS_ACTIVE,
    "SUSPENDED": STATUS_SUSPENDED,
    "DELISTING_LAST_DAY": STATUS_DELISTING_LAST_DAY,
    "DELISTED": STATUS_DELISTED,
    "NOT_LISTED": STATUS_NOT_LISTED,
}
STATUS_INT_TO_STR = {v: k for k, v in STATUS_STR_TO_INT.items()}


@dataclass(frozen=True)
class TaskConstraints:
    mode: str  # "long_only" or "long_short"
    max_abs_weight: float = 0.02
    gross_exposure_target: float = 1.0
    net_exposure_min: float = 1.0  # 1.0 for long_only; -0.10 for long_short
    net_exposure_max: float = 1.0  # 1.0 for long_only; +0.10 for long_short
    min_adv20_usd: float = 5_000_000.0
    tc_bps_one_way: float = 5.0
    short_borrow_bps_annual: float = 0.0  # 0.0 for long_only; 50.0 for long_short
    max_annual_turnover_one_way: float = 12.0  # 1200% annualized one-way
    weight_sum_tol: float = 1e-4
    bound_tol: float = 1e-5
    net_tol: float = 1e-4
    adv_window: int = 20

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "max_abs_weight": self.max_abs_weight,
            "gross_exposure_target": self.gross_exposure_target,
            "net_exposure_min": self.net_exposure_min,
            "net_exposure_max": self.net_exposure_max,
            "min_adv20_usd": self.min_adv20_usd,
            "tc_bps_one_way": self.tc_bps_one_way,
            "short_borrow_bps_annual": self.short_borrow_bps_annual,
            "max_annual_turnover_one_way": self.max_annual_turnover_one_way,
            "weight_sum_tol": self.weight_sum_tol,
            "bound_tol": self.bound_tol,
            "net_tol": self.net_tol,
            "adv_window": self.adv_window,
        }


def make_constraints(mode: str) -> TaskConstraints:
    if mode == "long_only":
        return TaskConstraints(
            mode="long_only",
            max_abs_weight=0.02,
            gross_exposure_target=1.0,
            net_exposure_min=1.0,
            net_exposure_max=1.0,
            min_adv20_usd=5_000_000.0,
            tc_bps_one_way=5.0,
            short_borrow_bps_annual=0.0,
            max_annual_turnover_one_way=12.0,
        )
    if mode == "long_short":
        return TaskConstraints(
            mode="long_short",
            max_abs_weight=0.02,
            gross_exposure_target=1.0,
            net_exposure_min=-0.10,
            net_exposure_max=0.10,
            min_adv20_usd=5_000_000.0,
            tc_bps_one_way=5.0,
            short_borrow_bps_annual=50.0,
            max_annual_turnover_one_way=12.0,
        )
    raise ValueError(f"Unsupported mode: {mode}")


class MarketPanel:
    """Compact matrix representation of the anonymized daily panel (T x N)."""

    def __init__(self, df: pd.DataFrame) -> None:
        df = df.sort_values(["day_id", "stock_id"]).reset_index(drop=True)
        self.day_ids: np.ndarray = np.sort(df["day_id"].unique().astype(np.int32))
        self.stock_ids: List[str] = sorted(df["stock_id"].unique().tolist())
        self.stock_to_idx: Dict[str, int] = {s: i for i, s in enumerate(self.stock_ids)}
        self.day_to_idx: Dict[int, int] = {int(d): i for i, d in enumerate(self.day_ids)}

        n_t = len(self.day_ids)
        n_s = len(self.stock_ids)
        assert len(df) == n_t * n_s, f"Panel not dense: {len(df)} != {n_t}*{n_s}"

        def _reshape(col: str, dtype: Any) -> np.ndarray:
            arr = df[col].to_numpy(dtype=dtype).reshape(n_t, n_s).copy()
            arr.setflags(write=False)
            return arr

        self.open = _reshape("open", np.float64)
        self.high = _reshape("high", np.float64)
        self.low = _reshape("low", np.float64)
        self.close = _reshape("close", np.float64)
        self.dollar_volume = _reshape("dollar_volume", np.float64)
        self.total_return = _reshape("total_return", np.float64)
        status_int = df["status"].map(STATUS_STR_TO_INT).to_numpy(dtype=np.int8).reshape(n_t, n_s).copy()
        status_int.setflags(write=False)
        self.status = status_int

    def slice_history(self, end_idx_inclusive: int) -> "HistoryView":
        return HistoryView(self, end_idx_inclusive)


class HistoryView:
    """Strictly causal read-only view exposing only day_id <= current_day_id."""

    def __init__(self, panel: MarketPanel, end_idx_inclusive: int) -> None:
        sl = slice(0, end_idx_inclusive + 1)
        self.day_ids: np.ndarray = panel.day_ids[sl].copy()
        self.day_ids.setflags(write=False)
        self.stock_ids: Tuple[str, ...] = tuple(panel.stock_ids)
        self.current_day_id: int = int(panel.day_ids[end_idx_inclusive])

        self.open: np.ndarray = panel.open[sl].copy()
        self.high: np.ndarray = panel.high[sl].copy()
        self.low: np.ndarray = panel.low[sl].copy()
        self.close: np.ndarray = panel.close[sl].copy()
        self.dollar_volume: np.ndarray = panel.dollar_volume[sl].copy()
        self.total_return: np.ndarray = panel.total_return[sl].copy()
        self.status: np.ndarray = panel.status[sl].copy()
        for arr in (
            self.open,
            self.high,
            self.low,
            self.close,
            self.dollar_volume,
            self.total_return,
            self.status,
        ):
            arr.setflags(write=False)

    def tail_returns(self, window: int) -> np.ndarray:
        return self.total_return[-window:].copy()

    def latest_status_str(self) -> Dict[str, str]:
        row = self.status[-1]
        return {sid: STATUS_INT_TO_STR[int(row[i])] for i, sid in enumerate(self.stock_ids)}

    def compute_adv(self, window: int = 20) -> np.ndarray:
        """Trailing mean dollar_volume over ACTIVE days within the last `window` trading days."""
        dv = self.dollar_volume[-window:]
        st = self.status[-window:]
        active = (st == STATUS_ACTIVE) | (st == STATUS_DELISTING_LAST_DAY)
        cnt = active.sum(axis=0)
        tot = np.where(active, dv, 0.0).sum(axis=0)
        return np.where(cnt > 0, tot / np.maximum(cnt, 1), 0.0)


@dataclass
class BacktestResult:
    valid: bool
    violation_reason: Optional[str]
    annualized_vol: float
    annualized_return: float
    sharpe_ratio: float
    mean_daily_turnover: float
    annualized_turnover: float
    total_days: int
    passive_freeze_events: int
    delisting_liquidations: int
    daily_net_returns: List[float] = field(default_factory=list)
    return_day_ids: List[int] = field(default_factory=list)
    subwindow_vols: List[float] = field(default_factory=list)


def _validate_target_weights(
    w_target: np.ndarray,
    w_prev: np.ndarray,
    status_t: np.ndarray,
    adv20_t: np.ndarray,
    constraints: TaskConstraints,
    day_id: int,
) -> Optional[str]:
    if not np.all(np.isfinite(w_target)):
        return f"day_id={day_id}: non-finite weight detected"

    # Untradable / delisted / not-listed at decision day t must have 0 target weight
    # (unless currently SUSPENDED at day t, where passive holding of w_prev is allowed)
    dead_mask = (status_t == STATUS_DELISTED) | (status_t == STATUS_DELISTING_LAST_DAY) | (status_t == STATUS_NOT_LISTED)
    if np.any(np.abs(w_target[dead_mask]) > 1e-6):
        return f"day_id={day_id}: non-zero target weight on delisted/delisting/unlisted stock"

    susp_mask = status_t == STATUS_SUSPENDED
    if constraints.mode == "long_only" and np.any(
        np.abs(w_target[susp_mask] - w_prev[susp_mask]) > constraints.bound_tol
    ):
        return f"day_id={day_id}: suspended position must remain unchanged"
    # Liquidity gate: for ACTIVE stocks with ADV20 < threshold, cannot actively initiate or increase |w|
    illiquid_active = (status_t == STATUS_ACTIVE) & (adv20_t < constraints.min_adv20_usd)
    if np.any(illiquid_active):
        w_t_ill = w_target[illiquid_active]
        w_p_ill = w_prev[illiquid_active]
        # Disallow increasing |w| or flipping sign on illiquid stocks
        inc = np.abs(w_t_ill) > (np.abs(w_p_ill) + 1e-5)
        flip = (w_t_ill * w_p_ill) < -1e-9
        if np.any(inc | flip):
            return f"day_id={day_id}: liquidity violation (increasing/initiating position below ADV20 threshold)"

    # Per-stock upper/lower bounds (exempt passively frozen stocks whose prev weight drifted above bound)
    eff_cap = np.maximum(constraints.max_abs_weight, np.where(susp_mask, np.abs(w_prev), 0.0))
    if constraints.mode == "long_only":
        if np.any(w_target < -constraints.bound_tol):
            return f"day_id={day_id}: negative weight violates long-only constraint (min={w_target.min():.6f})"
        if np.any(w_target > eff_cap + constraints.bound_tol):
            return f"day_id={day_id}: weight exceeds cap {constraints.max_abs_weight} (max={w_target.max():.6f})"
        w_sum = float(np.sum(w_target))
        if abs(w_sum - constraints.gross_exposure_target) > constraints.weight_sum_tol:
            return f"day_id={day_id}: weight sum {w_sum:.6f} != {constraints.gross_exposure_target}"
    else:
        if np.any(np.abs(w_target) > eff_cap + constraints.bound_tol):
            return f"day_id={day_id}: |weight| exceeds cap {constraints.max_abs_weight} (max={np.abs(w_target).max():.6f})"
        gross = float(np.sum(np.abs(w_target)))
        if abs(gross - constraints.gross_exposure_target) > constraints.weight_sum_tol:
            return f"day_id={day_id}: gross exposure {gross:.6f} != {constraints.gross_exposure_target}"
        net = float(np.sum(w_target))
        if net < constraints.net_exposure_min - constraints.net_tol or net > constraints.net_exposure_max + constraints.net_tol:
            return (
                f"day_id={day_id}: net exposure {net:.6f} outside "
                f"[{constraints.net_exposure_min}, {constraints.net_exposure_max}]"
            )

    return None


def _execute_rebalance(
    w_target: np.ndarray,
    w_drift: np.ndarray,
    status_exec: np.ndarray,
    constraints: TaskConstraints,
) -> Tuple[np.ndarray, int, int]:
    """
    Execute target weights on day t+1 close with passive freeze for unexpected SUSPENDED
    and automatic liquidation for DELISTING_LAST_DAY / DELISTED.
    """
    n = len(w_target)
    w_actual = np.zeros(n, dtype=np.float64)

    frozen_mask = status_exec == STATUS_SUSPENDED
    delist_mask = (status_exec == STATUS_DELISTING_LAST_DAY) | (status_exec == STATUS_DELISTED) | (status_exec == STATUS_NOT_LISTED)
    active_mask = status_exec == STATUS_ACTIVE

    freeze_events = int(np.sum(frozen_mask & (np.abs(w_drift) > 1e-8)))
    delist_events = int(np.sum(delist_mask & (np.abs(w_drift) > 1e-8)))

    w_actual[frozen_mask] = w_drift[frozen_mask]
    w_actual[delist_mask] = 0.0

    # Active sleeve fills remaining budget proportionally if unexpected freeze/delist perturbed budget
    w_act_raw = w_target[active_mask].copy()
    if constraints.mode == "long_only":
        frozen_sum = float(np.sum(w_actual[frozen_mask]))
        rem_budget = max(0.0, constraints.gross_exposure_target - frozen_sum)
        raw_sum = float(np.sum(w_act_raw))
        if raw_sum > 1e-12:
            w_actual[active_mask] = w_act_raw * (rem_budget / raw_sum)
        elif np.any(active_mask):
            w_actual[active_mask] = rem_budget / float(np.sum(active_mask))
    else:
        frozen_gross = float(np.sum(np.abs(w_actual[frozen_mask])))
        rem_gross = max(0.0, constraints.gross_exposure_target - frozen_gross)
        raw_gross = float(np.sum(np.abs(w_act_raw)))
        if raw_gross > 1e-12:
            w_actual[active_mask] = w_act_raw * (rem_gross / raw_gross)

    return w_actual, freeze_events, delist_events


def run_backtest(
    panel: MarketPanel,
    cov_estimator: Any,
    portfolio_builder: Any,
    constraints: TaskConstraints,
    decision_start_day_id: int,
    decision_end_day_id: int,
    subwindow_days: int = 21,
) -> BacktestResult:
    """
    Strictly causal daily simulation:
      For each decision day t in [decision_start_day_id .. decision_end_day_id]:
        1. Provide HistoryView(day_id <= t) + current actual weights w_prev
        2. Call cov_estimator.fit_and_estimate(history, day_id, universe_ids)
        3. Call portfolio_builder.generate_weights(cov_out, state, constraints_dict)
        4. Validate target weights against day-t observable constraints
        5. Execute rebalance at day t+1 close (passive freeze on SUSPENDED, auto-liquidate DELISTING)
        6. Realize close-to-close total return on day t+2, net of turnover & short borrow costs
    """
    n = len(panel.stock_ids)
    stock_to_idx = panel.stock_to_idx
    start_idx = panel.day_to_idx[decision_start_day_id]
    end_idx = panel.day_to_idx[decision_end_day_id]
    assert end_idx + 2 < len(panel.day_ids), "Not enough days after decision_end_day_id for t+2 return"

    w_actual = np.zeros(n, dtype=np.float64)
    has_position = False
    daily_net_rets: List[float] = []
    return_day_ids: List[int] = []
    turnovers: List[float] = []
    total_freeze = 0
    total_delist = 0
    constraints_dict = constraints.to_dict()

    for t_idx in range(start_idx, end_idx + 1):
        day_id = int(panel.day_ids[t_idx])
        hist = panel.slice_history(t_idx)
        status_t = panel.status[t_idx]
        adv20_t = hist.compute_adv(constraints.adv_window)

        prev_w_dict = {sid: float(w_actual[i]) for i, sid in enumerate(panel.stock_ids)}
        state = {
            "day_id": day_id,
            "prev_weights": prev_w_dict,
            "status": hist.latest_status_str(),
            "adv20": {sid: float(adv20_t[i]) for i, sid in enumerate(panel.stock_ids)},
        }

        try:
            cov_out = cov_estimator.fit_and_estimate(hist, day_id, list(panel.stock_ids))
            raw_weights = portfolio_builder.generate_weights(cov_out, state, constraints_dict)
        except Exception as exc:
            return BacktestResult(
                valid=False,
                violation_reason=f"day_id={day_id}: runtime exception: {type(exc).__name__}: {exc}",
                annualized_vol=float("nan"),
                annualized_return=float("nan"),
                sharpe_ratio=float("nan"),
                mean_daily_turnover=float("nan"),
                annualized_turnover=float("nan"),
                total_days=len(daily_net_rets),
                passive_freeze_events=total_freeze,
                delisting_liquidations=total_delist,
            )

        if not isinstance(raw_weights, dict):
            return BacktestResult(
                valid=False,
                violation_reason=f"day_id={day_id}: generate_weights must return dict[str, float]",
                annualized_vol=float("nan"),
                annualized_return=float("nan"),
                sharpe_ratio=float("nan"),
                mean_daily_turnover=float("nan"),
                annualized_turnover=float("nan"),
                total_days=len(daily_net_rets),
                passive_freeze_events=total_freeze,
                delisting_liquidations=total_delist,
            )

        w_target = np.zeros(n, dtype=np.float64)
        for k, v in raw_weights.items():
            if k not in stock_to_idx:
                return BacktestResult(
                    valid=False,
                    violation_reason=f"day_id={day_id}: unknown stock_id '{k}'",
                    annualized_vol=float("nan"),
                    annualized_return=float("nan"),
                    sharpe_ratio=float("nan"),
                    mean_daily_turnover=float("nan"),
                    annualized_turnover=float("nan"),
                    total_days=len(daily_net_rets),
                    passive_freeze_events=total_freeze,
                    delisting_liquidations=total_delist,
                )
            try:
                w_target[stock_to_idx[k]] = float(v)
            except (TypeError, ValueError):
                return BacktestResult(
                    valid=False,
                    violation_reason=f"day_id={day_id}: non-numeric weight for '{k}'",
                    annualized_vol=float("nan"),
                    annualized_return=float("nan"),
                    sharpe_ratio=float("nan"),
                    mean_daily_turnover=float("nan"),
                    annualized_turnover=float("nan"),
                    total_days=len(daily_net_rets),
                    passive_freeze_events=total_freeze,
                    delisting_liquidations=total_delist,
                )

        err = _validate_target_weights(w_target, w_actual, status_t, adv20_t, constraints, day_id)
        if err is not None:
            return BacktestResult(
                valid=False,
                violation_reason=err,
                annualized_vol=float("nan"),
                annualized_return=float("nan"),
                sharpe_ratio=float("nan"),
                mean_daily_turnover=float("nan"),
                annualized_turnover=float("nan"),
                total_days=len(daily_net_rets),
                passive_freeze_events=total_freeze,
                delisting_liquidations=total_delist,
            )

        # Drift from t to t+1 close
        exec_idx = t_idx + 1
        r_exec = np.nan_to_num(panel.total_return[exec_idx], nan=0.0)
        if has_position:
            port_r_exec = float(np.dot(w_actual, r_exec))
            denom = max(1.0 + port_r_exec, 1e-6)
            w_drift = (w_actual * (1.0 + r_exec)) / denom
        else:
            w_drift = np.zeros(n, dtype=np.float64)

        w_new, f_ev, d_ev = _execute_rebalance(w_target, w_drift, panel.status[exec_idx], constraints)
        total_freeze += f_ev
        total_delist += d_ev

        if has_position:
            one_way_to = 0.5 * float(np.sum(np.abs(w_new - w_drift)))
        else:
            one_way_to = 0.0  # Initial portfolio formation excluded from ongoing turnover cost
            has_position = True

        turnovers.append(one_way_to)
        w_actual = w_new

        # Realize t+2 close-to-close total return
        ret_idx = t_idx + 2
        r_next = np.nan_to_num(panel.total_return[ret_idx], nan=0.0)
        gross_ret = float(np.dot(w_actual, r_next))
        tc_cost = (constraints.tc_bps_one_way / 10_000.0) * one_way_to
        short_notional = float(np.sum(np.maximum(0.0, -w_actual)))
        borrow_cost = (constraints.short_borrow_bps_annual / 10_000.0 / 252.0) * short_notional
        net_ret = gross_ret - tc_cost - borrow_cost

        daily_net_rets.append(net_ret)
        return_day_ids.append(int(panel.day_ids[ret_idx]))

    rets = np.asarray(daily_net_rets, dtype=np.float64)
    mean_to = float(np.mean(turnovers[1:])) if len(turnovers) > 1 else 0.0
    ann_to = mean_to * 252.0

    if ann_to > constraints.max_annual_turnover_one_way + 1e-6:
        return BacktestResult(
            valid=False,
            violation_reason=(
                f"annualized one-way turnover {ann_to:.2f} exceeds cap "
                f"{constraints.max_annual_turnover_one_way:.2f}"
            ),
            annualized_vol=float(np.std(rets, ddof=1) * math.sqrt(252.0)),
            annualized_return=float(np.mean(rets) * 252.0),
            sharpe_ratio=float("nan"),
            mean_daily_turnover=mean_to,
            annualized_turnover=ann_to,
            total_days=len(rets),
            passive_freeze_events=total_freeze,
            delisting_liquidations=total_delist,
            daily_net_returns=daily_net_rets,
            return_day_ids=return_day_ids,
        )

    ann_vol = float(np.std(rets, ddof=1) * math.sqrt(252.0))
    ann_ret = float(np.mean(rets) * 252.0)
    sharpe = ann_ret / ann_vol if ann_vol > 1e-12 else 0.0

    # Non-overlapping subwindow realized annualized volatilities
    sub_vols: List[float] = []
    n_sub = len(rets) // subwindow_days
    for k in range(n_sub):
        chunk = rets[k * subwindow_days : (k + 1) * subwindow_days]
        sub_vols.append(float(np.std(chunk, ddof=1) * math.sqrt(252.0)))

    return BacktestResult(
        valid=True,
        violation_reason=None,
        annualized_vol=ann_vol,
        annualized_return=ann_ret,
        sharpe_ratio=sharpe,
        mean_daily_turnover=mean_to,
        annualized_turnover=ann_to,
        total_days=len(rets),
        passive_freeze_events=total_freeze,
        delisting_liquidations=total_delist,
        daily_net_returns=daily_net_rets,
        return_day_ids=return_day_ids,
        subwindow_vols=sub_vols,
    )


def rolling_vol(returns, days):
    values = np.lib.stride_tricks.sliding_window_view(np.asarray(returns), days)
    return values.std(axis=-1, ddof=1) * math.sqrt(252)


def decision_market_vol(panel, return_days):
    """For return t+2 use only the market history through decision t."""
    market = np.nan_to_num(panel.total_return).mean(axis=1)
    indices = np.array([panel.day_to_idx[int(day)] - 2 for day in return_days])
    if indices.min() < 20:
        raise ValueError("insufficient market warmup")
    return rolling_vol(market, 21)[indices - 20]


def stress_weighted_rolling_vol(
    returns: np.ndarray,
    risk: np.ndarray,
    theta: float,
    tau: float,
    window: int = 21,
) -> float:
    """Continuous causal risk-weighted average of rolling annualized volatility."""
    if tau <= 0.0 or not math.isfinite(tau) or not math.isfinite(theta):
        raise ValueError("invalid stress weighting parameters")
    r_arr = np.asarray(returns, dtype=np.float64)
    k_arr = np.asarray(risk, dtype=np.float64)
    if r_arr.shape != k_arr.shape or len(r_arr) < window:
        raise ValueError("insufficient or misaligned history for stress volatility")
    rv = rolling_vol(r_arr, window)
    risk_win = np.lib.stride_tricks.sliding_window_view(k_arr, window).mean(axis=-1)
    z = np.clip((risk_win - theta) / tau, -40.0, 40.0)
    u = 1.0 / (1.0 + np.exp(-z))
    w = u / float(np.sum(u))
    return float(np.sum(w * rv))


def algebraic_sigmoid(x: float, m: float, s: float) -> float:
    z = (x - m) / s
    return 0.5 * (1.0 + z / math.sqrt(1.0 + z * z))


def _relative_vol_gain(base_vol: float, cand_vol: float) -> float:
    return (base_vol - cand_vol) / max(base_vol, 1e-8)


def compute_reward(
    cand: BacktestResult,
    baseline_results: Dict[str, BacktestResult],
    anchors: Dict[str, Any],
) -> Dict[str, Any]:
    if not cand.valid or not math.isfinite(cand.annualized_vol):
        return {"reward": 0.0}
    x = np.asarray(cand.daily_net_returns, dtype=np.float64)
    if len(x) == 0 or len(x) != len(cand.return_day_ids) or not np.isfinite(x).all():
        raise ValueError("invalid candidate return history")

    baselines_cfg = anchors["baselines"]
    total_w = sum(float(cfg["weight"]) for cfg in baselines_cfg.values())
    if total_w <= 0.0 or not math.isfinite(total_w):
        raise ValueError("invalid baseline weights")

    result: Dict[str, Any] = {"reward": 0.0}
    for key, cfg in baselines_cfg.items():
        if key not in baseline_results:
            raise ValueError(f"missing baseline result: {key}")
        base_res = baseline_results[key]
        b = np.asarray(base_res.daily_net_returns, dtype=np.float64)
        if (
            not base_res.valid
            or not math.isfinite(base_res.annualized_vol)
            or b.shape != x.shape
            or cand.return_day_ids != base_res.return_day_ids
            or not np.isfinite(b).all()
        ):
            raise ValueError(f"invalid or unpaired baseline return history: {key}")

        g_full = _relative_vol_gain(base_res.annualized_vol, cand.annualized_vol)
        s_val = algebraic_sigmoid(g_full, float(cfg["m"]), float(cfg["s"]))
        weight = float(cfg["weight"]) / total_w
        contribution = s_val * weight
        result[f"g_{key}"] = g_full
        result[f"score_{key}"] = s_val
        result[f"contribution_{key}"] = contribution
        result["reward"] += contribution
    return result
