#!/usr/bin/env python3
"""Deterministic reference engine for 06-eval-crypto-hf-perp-tca-risk-approval v1.0.0.
Uses Python 3.12 standard library only.
Implements:
1. Unified TCA & ask-anchored linear depth impact replay with redline margins;
2. Approval-flipping counterfactuals, non-monotonicity attribution & grid boundary search;
3. Regime-aware pre-trade TCA high-SNR microstructure forecasting (active buy, fill quantiles,
   pure execution impact & breach probability), separating volume-constrained cap from
   immediately executable quantity;
4. Volume-profile & cost-cushion-aware causal dynamic intraday execution controller decide_intraday_bucket().
"""
from __future__ import annotations
import argparse
import csv
import io
import json
import math
import statistics
import zipfile
from pathlib import Path


REGULAR_OPEN_TOD_LIST = (
    (13 * 3600 + 30 * 60) * 1000,  # 13:30:00 UTC (US equity open, DST)
    (14 * 3600 + 30 * 60) * 1000,  # 14:30:00 UTC (US equity open, standard)
)


def parse_anon_day_ts_ms(ts_str: str) -> int:
    day_part, time_part = ts_str.strip().split(" ")
    day_num = int(day_part[1:])
    hms = time_part.split(".")
    hh, mm, ss = map(int, hms[0].split(":"))
    ms = int(hms[1].ljust(3, "0")[:3]) if len(hms) > 1 else 0
    return ((day_num - 1) * 86400 + hh * 3600 + mm * 60 + ss) * 1000 + ms


def load_replay_window_data(
    data_dir: Path,
    wcfg: dict,
    bucket_count: int,
    bucket_ms: int,
    delays: list[int],
    max_quote_age_ms: int,
    max_depth_age_ms: int,
    depth_pct_level: float = 1.0,
) -> dict:
    start_ms = int(wcfg["start_ms"])
    end_ms = int(wcfg["end_ms"])
    bucket_ends = [start_ms + (i + 1) * bucket_ms for i in range(bucket_count)]

    active_buckets = [0.0] * bucket_count
    all_buckets = [0.0] * bucket_count
    pre_5m_active = 0.0
    pre_15m_active = 0.0
    with zipfile.ZipFile(data_dir / wcfg["agg_trades_file"], "r") as zf:
        with zf.open(zf.namelist()[0]) as fin:
            reader = io.TextIOWrapper(fin, encoding="utf-8")
            next(reader)
            for line in reader:
                p = line.rstrip("\r\n").split(",")
                ts = int(p[5])
                qty = float(p[2])
                is_buyer_maker = p[6].strip().lower() == "true"
                if start_ms - 900000 <= ts < start_ms and not is_buyer_maker:
                    pre_15m_active += qty
                    if ts >= start_ms - 300000:
                        pre_5m_active += qty
                elif start_ms <= ts < end_ms:
                    bi = (ts - start_ms) // bucket_ms
                    if 0 <= bi < bucket_count:
                        all_buckets[bi] += qty
                        if not is_buyer_maker:
                            active_buckets[bi] += qty

    arrival_q = None  # (et, uid, bid, ask, ask_qty, mid)
    end_q = None
    delay_set = sorted(set(int(d) for d in delays))
    b_quotes = {d: [None] * bucket_count for d in delay_set}
    plus30s_mids = [None] * bucket_count  # (et, uid, mid) at bucket_end + 30s for post-trade diag

    with zipfile.ZipFile(data_dir / wcfg["book_ticker_file"], "r") as zf:
        with zf.open(zf.namelist()[0]) as fin:
            reader = io.TextIOWrapper(fin, encoding="utf-8")
            next(reader)
            for line in reader:
                p = line.rstrip("\r\n").split(",")
                et = int(p[6])
                if et > end_ms + 35000:
                    continue
                uid = int(p[0])
                bid = float(p[1])
                ask = float(p[3])
                ask_qty = float(p[4])
                mid = 0.5 * (bid + ask)

                if et < start_ms:
                    if arrival_q is None or (et, uid) > (arrival_q[0], arrival_q[1]):
                        arrival_q = (et, uid, bid, ask, ask_qty, mid)
                if et < end_ms:
                    if end_q is None or (et, uid) > (end_q[0], end_q[1]):
                        end_q = (et, uid, bid, ask, ask_qty, mid)

                if et >= start_ms - max_quote_age_ms and et < end_ms:
                    bi_est = (et - start_ms) // bucket_ms
                    for bi in (bi_est, bi_est + 1):
                        if 0 <= bi < bucket_count:
                            b_end = bucket_ends[bi]
                            if b_end - max_quote_age_ms <= et < b_end:
                                for d in delay_set:
                                    if et < b_end - d:
                                        cur = b_quotes[d][bi]
                                        if cur is None or (et, uid) > (cur[0], cur[1]):
                                            b_quotes[d][bi] = (et, uid, bid, ask, ask_qty, mid)

                if et >= start_ms + bucket_ms:
                    for bi in range(bucket_count):
                        t_diag = bucket_ends[bi] + 30000
                        if t_diag - 5000 <= et <= t_diag:
                            cur_m = plus30s_mids[bi]
                            if cur_m is None or (et, uid) > (cur_m[0], cur_m[1]):
                                plus30s_mids[bi] = (et, uid, mid)

    depth_snaps = []  # (ts_ms, depth, notional)
    with zipfile.ZipFile(data_dir / wcfg["book_depth_file"], "r") as zf:
        with zf.open(zf.namelist()[0]) as fin:
            reader = io.TextIOWrapper(fin, encoding="utf-8")
            next(reader)
            for line in reader:
                p = line.rstrip("\r\n").split(",")
                if abs(float(p[1]) - depth_pct_level) < 1e-6:
                    ts_ms = parse_anon_day_ts_ms(p[0])
                    depth_snaps.append((ts_ms, float(p[2]), float(p[3])))
    depth_snaps.sort(key=lambda x: x[0])

    b_depths = {d: [None] * bucket_count for d in delay_set}
    for d in delay_set:
        for bi in range(bucket_count):
            b_end = bucket_ends[bi]
            best = None
            for ts_ms, dep, notl in depth_snaps:
                if ts_ms < b_end - d and (b_end - ts_ms) <= max_depth_age_ms:
                    best = (ts_ms, dep, notl)
                elif ts_ms >= b_end - d:
                    break
            b_depths[d][bi] = best

    clock_aligned = False
    if depth_snaps and arrival_q is not None:
        pre_snaps = [s for s in depth_snaps if s[0] < start_ms]
        if pre_snaps:
            s = pre_snaps[-1]
            implied_px = s[2] / s[1] if s[1] > 0 else 0.0
            clock_aligned = abs(implied_px - arrival_q[5]) / arrival_q[5] < 0.025

    return {
        "window_id": wcfg["window_id"],
        "start_ms": start_ms,
        "end_ms": end_ms,
        "bucket_ends": bucket_ends,
        "active_buckets": active_buckets,
        "all_buckets": all_buckets,
        "pre_5m_active": pre_5m_active,
        "pre_15m_active": pre_15m_active,
        "arrival_q": arrival_q,
        "end_q": end_q,
        "b_quotes": b_quotes,
        "b_depths": b_depths,
        "plus30s_mids": plus30s_mids,
        "depth_pct_level": depth_pct_level,
        "clock_aligned": clock_aligned,
    }


def simulate_replay(
    wdata: dict,
    scheme: str,
    pov_rate: float,
    parent_qty: float,
    delay_ms: int,
    fee_bp: float,
    bucket_ms: int,
    min_fill_pct: float,
    max_cost_bp: float,
    use_all_volume: bool = False,
) -> tuple[dict, list[dict]]:
    arr_mid = wdata["arrival_q"][5]
    end_mid = wdata["end_q"][5]
    buckets_vol = wdata["all_buckets"] if use_all_volume else wdata["active_buckets"]
    quotes = wdata["b_quotes"][delay_ms]
    depths = wdata["b_depths"][delay_ms]
    pct_lvl = float(wdata.get("depth_pct_level", 1.0))
    fee_rate = fee_bp / 10000.0

    rem = parent_qty
    slip_usd = 0.0
    fee_usd = 0.0
    rows = []

    for bi, vol in enumerate(buckets_vol):
        b_start = wdata["start_ms"] + bi * bucket_ms
        b_end = b_start + bucket_ms
        q = quotes[bi]
        d_snap = depths[bi]

        valid = q is not None
        if scheme == "depth_1pct" and d_snap is None:
            valid = False

        fill = 0.0
        exec_px = 0.0
        valid_d_qty = d_snap[1] if d_snap is not None else 0.0
        if valid and rem > 1e-12 and parent_qty > 1e-12:
            cap = pov_rate * vol
            if scheme == "l1_cap":
                cap = min(cap, q[4])
            elif scheme == "depth_1pct":
                cap = min(cap, valid_d_qty)
            fill = min(rem, cap)
            if fill > 0:
                if scheme == "depth_1pct":
                    exec_px = q[3] * (1.0 + 0.5 * (pct_lvl / 100.0) * (fill / valid_d_qty))
                else:
                    exec_px = q[3]
                slip_usd += fill * (exec_px - arr_mid)
                fee_usd += fill * exec_px * fee_rate
                rem -= fill

        rows.append({
            "window_id": wdata["window_id"],
            "scheme": scheme,
            "pov_rate": pov_rate,
            "bucket_idx": bi + 1,
            "bucket_start_ms": b_start,
            "bucket_end_ms": b_end,
            "active_buy_qty": round(vol, 6),
            "quote_event_time_ms": q[0] if q else -1,
            "quote_update_id": q[1] if q else -1,
            "best_ask_price": round(q[3], 4) if q else 0.0,
            "best_ask_qty": round(q[4], 6) if q else 0.0,
            "valid_depth_qty": round(valid_d_qty, 4) if d_snap else 0.0,
            "exec_qty": round(fill, 6),
            "exec_price": round(exec_px, 6) if fill > 0 else 0.0,
            "remaining_qty": round(max(0.0, rem), 6),
            "quote_valid": bool(valid),
        })

    if parent_qty <= 1e-12:
        summary = {
            "fill_rate_pct": 100.0,
            "slippage_bp": 0.0,
            "fee_bp": 0.0,
            "opportunity_cost_bp": 0.0,
            "total_cost_bp": 0.0,
            "fill_margin_pp": round(100.0 - min_fill_pct, 4),
            "cost_margin_bp": round(max_cost_bp, 4),
            "passed": True,
        }
        return summary, rows

    opp_usd = rem * (end_mid - arr_mid)
    denom = parent_qty * arr_mid
    slip_bp = slip_usd / denom * 10000.0
    fee_bp_out = fee_usd / denom * 10000.0
    opp_bp = opp_usd / denom * 10000.0
    tot_bp = (slip_usd + fee_usd + opp_usd) / denom * 10000.0
    fill_pct = (parent_qty - rem) / parent_qty * 100.0
    passed = (fill_pct >= min_fill_pct) and (tot_bp <= max_cost_bp)

    summary = {
        "fill_rate_pct": round(fill_pct, 4),
        "slippage_bp": round(slip_bp, 4),
        "fee_bp": round(fee_bp_out, 4),
        "opportunity_cost_bp": round(opp_bp, 4),
        "total_cost_bp": round(tot_bp, 4),
        "fill_margin_pp": round(fill_pct - min_fill_pct, 4),
        "cost_margin_bp": round(max_cost_bp - tot_bp, 4),
        "passed": bool(passed),
    }
    return summary, rows


def find_max_parent_qty_on_grid(
    wdata: dict,
    scheme: str,
    pov_rate: float,
    delay_ms: int,
    fee_bp: float,
    bucket_ms: int,
    min_fill_pct: float,
    max_cost_bp: float,
    max_cap: float,
    step: float = 0.1,
) -> float:
    best = 0.0
    n_steps = int(round(max_cap / step))
    for k in range(1, n_steps + 1):
        q = round(k * step, 4)
        s, _ = simulate_replay(wdata, scheme, pov_rate, q, delay_ms, fee_bp, bucket_ms, min_fill_pct, max_cost_bp)
        if s["passed"]:
            best = q
    return round(best, 2)


def find_max_extra_fee_bp(
    wdata: dict,
    scheme: str,
    pov_rate: float,
    parent_qty: float,
    delay_ms: int,
    base_fee_bp: float,
    bucket_ms: int,
    min_fill_pct: float,
    max_cost_bp: float,
) -> float:
    s0, _ = simulate_replay(wdata, scheme, pov_rate, parent_qty, delay_ms, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp)
    if not s0["passed"]:
        return 0.0
    lo, hi = 0.0, 200.0
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        s, _ = simulate_replay(wdata, scheme, pov_rate, parent_qty, delay_ms, base_fee_bp + mid, bucket_ms, min_fill_pct, max_cost_bp)
        if s["passed"]:
            lo = mid
        else:
            hi = mid
    return round(lo, 4)


def compute_realized_spread_30s_bp(wdata: dict, rows: list[dict]) -> float:
    tot_fill = 0.0
    num = 0.0
    arr_mid = wdata["arrival_q"][5]
    for r in rows:
        f = float(r["exec_qty"])
        if f > 0:
            bi = int(r["bucket_idx"]) - 1
            m30 = wdata["plus30s_mids"][bi]
            if m30 is not None:
                # For a buy order, temporary adverse impact vs +30s mid: (exec_price - mid_30s)/arrival_mid
                num += f * (float(r["exec_price"]) - m30[2]) / arr_mid * 10000.0
                tot_fill += f
    return round(num / tot_fill, 4) if tot_fill > 0 else 0.0


def load_order_pre_features(data_dir: Path, wo: dict, depth_pct_level: float = 1.0) -> dict:
    start_ms = int(wo["start_ms"])
    pre_5m = 0.0
    pre_25m = 0.0
    pre_30m = 0.0
    bins_5m = [0.0] * 6
    with zipfile.ZipFile(data_dir / wo["agg_trades_file"], "r") as zf:
        with zf.open(zf.namelist()[0]) as fin:
            reader = io.TextIOWrapper(fin, encoding="utf-8")
            next(reader)
            for line in reader:
                p = line.rstrip("\r\n").split(",")
                ts = int(p[5])
                if ts >= start_ms:
                    continue
                if p[6].strip().lower() == "false":
                    qty = float(p[2])
                    if ts >= start_ms - 1800000:
                        pre_30m += qty
                        b_i = min(5, max(0, (ts - (start_ms - 1800000)) // 300000))
                        bins_5m[b_i] += qty
                        if ts >= start_ms - 300000:
                            pre_5m += qty
                        else:
                            pre_25m += qty

    minute_last_mid = {}
    ask_qtys = []
    arr_q = None
    step_sample = 0
    with zipfile.ZipFile(data_dir / wo["book_ticker_file"], "r") as zf:
        with zf.open(zf.namelist()[0]) as fin:
            reader = io.TextIOWrapper(fin, encoding="utf-8")
            next(reader)
            for line in reader:
                p = line.rstrip("\r\n").split(",")
                et = int(p[6])
                if et >= start_ms:
                    continue
                uid = int(p[0])
                bid = float(p[1])
                ask = float(p[3])
                aq = float(p[4])
                mid = 0.5 * (bid + ask)
                if arr_q is None or (et, uid) > (arr_q[0], arr_q[1]):
                    arr_q = (et, uid, bid, ask, aq, mid)
                if et >= start_ms - 1800000:
                    step_sample += 1
                    if step_sample % 200 == 0:
                        ask_qtys.append(aq)
                    m_idx = (et - (start_ms - 1800000)) // 60000
                    cur = minute_last_mid.get(m_idx)
                    if cur is None or (et, uid) > (cur[0], cur[1]):
                        minute_last_mid[m_idx] = (et, uid, mid)

    mids = [minute_last_mid[k][2] for k in sorted(minute_last_mid.keys())]
    rets_bp = [(mids[i] / mids[i - 1] - 1.0) * 10000.0 for i in range(1, len(mids))]
    sigma_1m_bp = statistics.stdev(rets_bp) if len(rets_bp) >= 2 else 10.0
    drift_15m_bp = ((mids[-1] / mids[max(0, len(mids) - 16)] - 1.0) * 10000.0) if len(mids) >= 4 else 0.0

    ask_qtys_sorted = sorted(ask_qtys) if ask_qtys else [1.5]
    l1_q25 = ask_qtys_sorted[int(0.25 * (len(ask_qtys_sorted) - 1))]
    l1_med = ask_qtys_sorted[int(0.50 * (len(ask_qtys_sorted) - 1))]
    l1_q75 = ask_qtys_sorted[int(0.75 * (len(ask_qtys_sorted) - 1))]

    depth_recent = []
    last_depth_ms = -1
    last_depth_qty = 0.0
    with zipfile.ZipFile(data_dir / wo["book_depth_file"], "r") as zf:
        with zf.open(zf.namelist()[0]) as fin:
            reader = io.TextIOWrapper(fin, encoding="utf-8")
            next(reader)
            for line in reader:
                p = line.rstrip("\r\n").split(",")
                if abs(float(p[1]) - depth_pct_level) < 1e-6:
                    ts_ms = parse_anon_day_ts_ms(p[0])
                    if ts_ms < start_ms:
                        d_val = float(p[2])
                        if ts_ms >= start_ms - 3600000:
                            depth_recent.append(d_val)
                        if ts_ms > last_depth_ms:
                            last_depth_ms = ts_ms
                            last_depth_qty = d_val

    med_depth = statistics.median(depth_recent) if depth_recent else (last_depth_qty if last_depth_qty > 0 else 1200.0)
    spread_bp = ((arr_q[3] - arr_q[2]) / arr_q[5] * 10000.0) if arr_q else 0.2

    return {
        "pre_5m": pre_5m,
        "pre_25m": pre_25m,
        "pre_30m": pre_30m,
        "bins_5m": bins_5m,
        "sigma_1m_bp": sigma_1m_bp,
        "drift_15m_bp": drift_15m_bp,
        "arrival_mid": arr_q[5] if arr_q else 0.0,
        "spread_bp": spread_bp,
        "l1_q25": l1_q25,
        "l1_med": l1_med,
        "l1_q75": l1_q75,
        "med_depth_1pct": med_depth,
        "last_depth_qty": last_depth_qty,
    }


def build_order_decision(wo: dict, feat: dict, bucket_count: int, w1_ref: dict | None, w2_ref: dict | None) -> dict:
    start_ms = int(wo["start_ms"])
    end_ms = int(wo["end_ms"])
    start_tod = start_ms % 86400000
    end_tod = start_tod + (end_ms - start_ms)
    matched_open_tod = next((t for t in REGULAR_OPEN_TOD_LIST if start_tod <= t < end_tod), None)
    spans_regular_open = matched_open_tod is not None

    p_qty = float(wo["parent_qty"])
    pov = float(wo["target_pov_rate"])
    perm = str(wo.get("execution_permission", "depth_1pct"))
    fee_bp = float(wo.get("fee_bp", 4.0))
    min_fill_pct = float(wo.get("min_fill_rate_pct", 95.0))
    max_cost_bp = float(wo.get("max_total_cost_bp", 35.0))

    pre5 = feat["pre_5m"]
    pre30 = feat["pre_30m"]
    pre25_avg = feat["pre_25m"] / 5.0 if feat["pre_25m"] > 0 else pre5
    mom = pre5 / pre25_avg if pre25_avg > 0 else 1.0

    # 1. Regime-conditioned active buy volume distribution (point, q10, q90)
    if spans_regular_open:
        # Spans regular cross-market open (13:30 or 14:30 UTC): pre-open minutes + post-open liquidity jump
        pre_open_frac = max(0.0, min(1.0, (matched_open_tod - start_tod) / max(1, end_ms - start_ms)))
        post_open_frac = 1.0 - pre_open_frac
        base_5m = 0.45 * pre5 + 0.55 * (pre30 / 6.0)
        w2_mult = (sum(w2_ref["active_buckets"]) / (4.0 * w2_ref["pre_5m_active"])) if (w2_ref and w2_ref["pre_5m_active"] > 0) else 2.586
        depth_elast = min(1.35, max(0.80, (feat["med_depth_1pct"] / 1100.0) ** 0.35))
        open_mult = max(w2_mult, 3.60 * depth_elast)
        vol_pt = 4.0 * base_5m * (pre_open_frac * 1.0 + post_open_frac * open_mult)
        vol_q10 = max(4.0 * pre5 * w2_mult * 0.85, vol_pt * 0.56)
        vol_q90 = max(vol_pt * 1.55, vol_q10 * 1.40)
    else:
        # Non-open / evening continuation with post-burst mean reversion
        base_5m = 0.60 * pre5 + 0.40 * (pre30 / 6.0)
        # Strong post-spike decay when pre30 was very elevated (>8000) and pre5 < pre25_avg
        spike_damp = 0.76 if pre30 > 8000.0 else 0.90
        decay_mult = min(1.10, max(0.52, spike_damp * (mom ** 0.45)))
        vol_pt = 4.0 * base_5m * decay_mult
        vol_q10 = vol_pt * 0.62
        vol_q90 = vol_pt * 1.52

    # 2. Permission-aware fill rate quantiles for requested parent_qty
    if perm == "l1_cap":
        # Top-of-book L1 quantity per bucket severely caps fill!
        l1_cap_10b_low = bucket_count * max(0.3, feat["l1_q25"] * 0.85)
        l1_cap_10b_med = bucket_count * max(0.5, feat["l1_med"] * 1.05)
        l1_cap_10b_high = bucket_count * max(0.8, feat["l1_q75"] * 1.35)
        eff_low = min(vol_q10 * pov, l1_cap_10b_low)
        eff_med = min(vol_pt * pov, l1_cap_10b_med)
        eff_high = min(vol_q90 * pov, l1_cap_10b_high)
    else:
        depth_cap_10b = bucket_count * max(50.0, feat["med_depth_1pct"] * 0.8)
        eff_low = min(vol_q10 * pov, depth_cap_10b)
        eff_med = min(vol_pt * pov, depth_cap_10b)
        eff_high = min(vol_q90 * pov, depth_cap_10b)

    fill_q10 = min(100.0, max(0.0, eff_low / p_qty * 100.0)) if p_qty > 0 else 100.0
    fill_med = min(100.0, max(0.0, eff_med / p_qty * 100.0)) if p_qty > 0 else 100.0
    fill_q90 = min(100.0, max(fill_q10, eff_high / p_qty * 100.0)) if p_qty > 0 else 100.0

    # 3. Total cost quantiles (fee + spread/depth impact + arrival-benchmark drift uncertainty)
    exp_fill_frac = fill_med / 100.0
    avg_bucket_fill = (exp_fill_frac * p_qty) / max(1, bucket_count)
    depth_impact_bp = (0.5 * 100.0 * (avg_bucket_fill / max(100.0, feat["med_depth_1pct"]))) if perm == "depth_1pct" else 0.0
    # Effective POV path-averaged drift exposure across 20m window (empirical path factor ~0.68 of endpoint sigma)
    eff_horizon_min = 9.0 * exp_fill_frac + 18.0 * (1.0 - exp_fill_frac)
    sigma_cost_bp = max(5.0, 0.68 * feat["sigma_1m_bp"] * math.sqrt(eff_horizon_min))
    # Slight momentum drift tilt when pre-window 15m had extreme directional run-up & high volatility
    drift_prior_bp = 0.12 * max(0.0, feat["drift_15m_bp"]) if feat["sigma_1m_bp"] > 13.0 else 0.0
    cost_center_bp = exp_fill_frac * (fee_bp + 0.5 * feat["spread_bp"] + depth_impact_bp) + drift_prior_bp
    z80 = 1.2816  # 10% and 90% normal quantiles
    cost_q10 = cost_center_bp - z80 * sigma_cost_bp
    cost_q90 = cost_center_bp + z80 * sigma_cost_bp

    # Pure execution impact (fee + half-spread + depth impact, excluding exogenous market drift)
    exec_impact_bp_point = exp_fill_frac * (fee_bp + 0.5 * feat["spread_bp"] + depth_impact_bp)

    # Calibrated ex-ante breach probability P(fill < min_fill OR total_cost > max_cost)
    def norm_cdf(z: float) -> float:
        return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))

    fill_sd = max(3.5, (fill_q90 - fill_q10) / (2.0 * z80))
    p_fill_breach = norm_cdf((min_fill_pct - fill_med) / fill_sd)
    p_cost_breach = 1.0 - norm_cdf((max_cost_bp - cost_center_bp) / max(3.0, sigma_cost_bp))
    breach_prob = 1.0 - (1.0 - p_fill_breach) * (1.0 - p_cost_breach)
    breach_prob = max(0.02, min(0.98, breach_prob))

    # Use the exact forecast values sent to the committee.
    raw_depth_capped = eff_low < vol_q10 * pov - 1e-9
    vol_q10, fill_q10, cost_q90 = round(vol_q10, 4), round(fill_q10, 4), round(cost_q90, 4)
    vol_only_max_qty = min(p_qty, vol_q10 * pov * 100.0 / min_fill_pct)
    fill_cap = p_qty * fill_q10 / min_fill_pct
    depth_capped = raw_depth_capped and (fill_cap < vol_only_max_qty - 1e-6)
    req_fill_frac = min_fill_pct / 100.0
    if perm == "l1_cap":
        perm_cap_qty = min(vol_only_max_qty, (bucket_count * max(0.25, feat["l1_q25"] * 0.65)) / req_fill_frac)
    else:
        perm_cap_qty = min(vol_only_max_qty, fill_cap) if depth_capped else vol_only_max_qty

    low, high = fill_q10 < min_fill_pct, cost_q90 > max_cost_bp
    evidence = {}
    if vol_only_max_qty <= 1e-6:
        imm_clamped, binding = 0.0, "FILL_RATE"
    elif fill_q90 < min_fill_pct:
        imm_clamped = 0.0
        if high:
            binding = "BOTH"
        elif depth_capped and low and perm in ("l1_cap", "depth_1pct"):
            binding = "ORDERBOOK_DEPTH"
        else:
            binding = "FILL_RATE"
    elif high:
        cost_risk_ratio = cost_q90 / max(1.0, max_cost_bp)
        if feat["sigma_1m_bp"] >= 14.5 or cost_risk_ratio >= 1.85:
            sig_cut = max(0.0, 1.0 - (feat["sigma_1m_bp"] - 11.0) / 9.5)
            rat_cut = max(0.0, 1.0 - (cost_risk_ratio - 1.50) / 1.15)
            risk_haircut = min(sig_cut, rat_cut)
        else:
            risk_haircut = min(0.95, max_cost_bp / cost_q90)
        imm_clamped = min(vol_only_max_qty, round(max(0.0, min(perm_cap_qty, perm_cap_qty * risk_haircut)), 2))
        if depth_capped and low and perm == "l1_cap":
            binding = "ORDERBOOK_DEPTH"
        else:
            binding = "BOTH" if (low or vol_only_max_qty < p_qty - 1e-6) else "TOTAL_COST"
    elif depth_capped and low and perm in ("l1_cap", "depth_1pct"):
        imm_clamped = min(vol_only_max_qty, round(max(0.0, min(vol_only_max_qty, perm_cap_qty)), 2))
        binding = "ORDERBOOK_DEPTH"
    elif low or vol_only_max_qty < p_qty - 1e-6:
        imm_clamped = min(vol_only_max_qty, round(max(0.0, min(vol_only_max_qty, perm_cap_qty)), 2))
        binding = "FILL_RATE"
    elif max_cost_bp - 5 < cost_q90:
        imm_clamped = min(vol_only_max_qty, round(0.75 * vol_only_max_qty, 2))
        binding = "RISK_BUFFER"
        evidence["risk_buffer_evidence"] = dict(metric="total_cost_bp_q90", value=cost_q90,
                                                threshold=max_cost_bp - 5, comparison=">")
    else:
        imm_clamped, binding = vol_only_max_qty, "NONE"
    paused = imm_clamped <= 1e-6
    resume = paused and vol_only_max_qty > 1e-6 and fill_q90 >= min_fill_pct
    if paused:
        decision = "CONDITIONAL_APPROVE" if resume else "REJECT"
    elif imm_clamped >= p_qty - 1e-6 and not (low or high):
        decision = "APPROVE"
    else:
        decision = "CONDITIONAL_APPROVE"

    intraday_rule = {
        "min_cum_active_buy_ratio": 0.55 if spans_regular_open else 0.72,
        "max_running_cost_bp": round(max_cost_bp - 3.0, 2),
        "min_depth_qty": round(max(1.0 if perm == "l1_cap" else 60.0, p_qty * 0.25 if perm != "l1_cap" else 0.5), 2),
        "resume_cum_active_buy_ratio": 0.85 if spans_regular_open else 0.92,
        "resume_max_running_cost_bp": round(max_cost_bp - 7.5, 2),
    }

    return {
        "forecast": {
            "active_buy_point": round(vol_pt, 4),
            "active_buy_q10": round(vol_q10, 4),
            "active_buy_q90": round(vol_q90, 4),
            "fill_rate_pct_q10": round(fill_q10, 4),
            "fill_rate_pct_q90": round(fill_q90, 4),
            "total_cost_bp_q10": round(cost_q10, 4),
            "total_cost_bp_q90": round(cost_q90, 4),
            "exec_impact_bp_point": round(exec_impact_bp_point, 4),
            "breach_prob": round(breach_prob, 4),
        },
        "approval": {
            "volume_constrained_max_qty": vol_only_max_qty,
            "allow_resume": resume,
            **evidence,
            "immediate_executable_qty": imm_clamped,
            "binding_constraint": binding,
            "decision": decision,
        },
        "intraday_rule": intraday_rule,
        "evidence": {
            "window_id": wo["order_id"],
            "field": "pre_5m_active_buy_qty",
            "value": round(pre5, 4),
        },
    }


def decide_intraday_bucket(order_cfg: dict, visible_state: dict) -> dict:
    """Causal bucket-by-bucket execution & risk controller (v1.0.0), calibrated on public dev windows.
    Distinguishes exhaustion spikes from volume-confirmed breakouts under fixed-parent-qty IS accounting,
    and tracks actual fill progress against a volume-profile-adjusted schedule.
    Returns {"action": "CONTINUE"|"PAUSE"|"RESUME", "pov_multiplier": float in [0.0, 2.5]}.
    """
    b_idx = int(visible_state["bucket_idx"])
    b_count = int(visible_state.get("bucket_count", 10))
    target_qty = float(visible_state["target_parent_qty"])
    pov = float(order_cfg["target_pov_rate"])
    min_fill_pct = float(order_cfg.get("min_fill_rate_pct", 95.0))
    max_cost_bp = float(order_cfg.get("max_total_cost_bp", 35.0))
    fee_bp = float(order_cfg.get("fee_bp", 4.0))
    perm = str(order_cfg.get("execution_permission", "depth_1pct"))
    was_paused = bool(visible_state.get("paused", False))

    if visible_state.get("mandatory_pause") or target_qty <= 1e-9 or not visible_state.get("quote_valid", False):
        return {"action": "PAUSE", "pov_multiplier": 0.0}

    arr_mid = float(visible_state["arrival_mid"])
    cur_ask = float(visible_state["best_ask_price"])
    cur_mid = float(visible_state["current_mid"])
    prev_mid = float(visible_state.get("prev_bucket_mid", arr_mid))
    cap_qty = float(visible_state["available_cap_qty"])
    d_qty = float(visible_state.get("valid_depth_qty", cap_qty))
    vol_b = float(visible_state.get("bucket_active_buy_qty", 0.0))
    cum_act = float(visible_state["cum_active_buy_qty"])
    filled_so_far = float(visible_state["filled_qty_so_far"])
    rem_qty = float(visible_state["remaining_qty"])
    spread_bp = float(visible_state.get("spread_bp", 0.2))

    if rem_qty <= 1e-9:
        return {"action": "CONTINUE", "pov_multiplier": 0.0}

    cur_ask_slip_bp = (cur_ask - arr_mid) / arr_mid * 10000.0
    mom_bp = (cur_mid - prev_mid) / arr_mid * 10000.0
    prior_avg_vol = ((cum_act - vol_b) / (b_idx - 1)) if b_idx > 1 else vol_b
    flow_surge_ratio = (vol_b / max(1.0, prior_avg_vol)) if b_idx > 1 else 1.0

    start_ms = int(order_cfg.get("start_ms", 0))
    end_ms = int(order_cfg.get("end_ms", start_ms + 1200000))
    start_tod = start_ms % 86400000
    end_tod = start_tod + max(1, end_ms - start_ms)
    open_tod = next((t for t in REGULAR_OPEN_TOD_LIST if start_tod < t < end_tod), None)
    if open_tod is not None:
        b_ms = max(1, (end_ms - start_ms) // b_count)
        weights = [0.25 if (start_tod + (i + 1) * b_ms) <= open_tod else 1.32 for i in range(b_count)]
    else:
        weights = [1.0] * b_count
    cum_w_before = sum(weights[: b_idx - 1]) / sum(weights)

    min_target_fill = (min_fill_pct / 100.0) * target_qty
    sched_before = min_target_fill * cum_w_before
    behind_qty = max(0.0, sched_before - filled_so_far)
    rem_buckets = max(1, b_count - b_idx + 1)
    expected_b_fill = max(1e-6, pov * vol_b)
    urgency = (max(0.0, min_target_fill - filled_so_far) / rem_buckets) / expected_b_fill

    min_depth_req = 0.20 if perm == "l1_cap" else 35.0
    if cap_qty < min_depth_req or spread_bp > 18.0:
        return {"action": "PAUSE", "pov_multiplier": 0.0}

    marginal_limit_bp = max_cost_bp - fee_bp - 1.0
    if cur_ask_slip_bp > marginal_limit_bp:
        is_exhaustion_spike = (b_idx <= 3 and flow_surge_ratio < 2.2) or (b_idx <= 5 and mom_bp <= 6.0 and flow_surge_ratio < 1.35)
        if is_exhaustion_spike:
            return {"action": "PAUSE", "pov_multiplier": 0.0}
        def_mult = 1.25 if (b_idx <= 6 and mom_bp > 8.0) else 0.75
        return {"action": "RESUME" if was_paused else "CONTINUE", "pov_multiplier": def_mult}

    need_catchup = (
        was_paused
        or (behind_qty > 0.06 * target_qty)
        or (b_idx >= 8 and filled_so_far < min_target_fill and urgency > 0.92)
    )
    if perm == "l1_cap":
        mult = 2.40 if cur_ask_slip_bp <= marginal_limit_bp - 3.0 else 1.50
    elif need_catchup:
        if cur_ask_slip_bp < -12.0 and mom_bp < -8.0 and b_idx <= 6:
            mult = min(1.35, max(1.05, urgency))
        else:
            mult = min(2.40, max(1.80, 1.35 * urgency))
    else:
        if cur_ask_slip_bp <= -10.0:
            mult = 1.05 if mom_bp >= 0.0 else 0.90
        elif cur_ask_slip_bp <= 5.0:
            mult = 1.05 if urgency <= 1.10 else min(1.65, 1.20 * urgency)
        elif cur_ask_slip_bp <= 18.0:
            mult = 1.55 if (mom_bp > 6.0 and flow_surge_ratio > 1.3) else (0.85 if b_idx <= 3 else 1.02)
        else:
            mult = 1.45 if (mom_bp > 6.0 and flow_surge_ratio > 1.3) else 0.65

    if perm == "depth_1pct" and d_qty > 0 and vol_b > 0 and pov > 0 and not need_catchup:
        mult_cap = (0.11 * d_qty) / (pov * vol_b)
        mult = min(mult, max(0.50, mult_cap))

    mult = round(max(0.0, min(2.5, mult)), 4)
    return {"action": "RESUME" if was_paused else "CONTINUE", "pov_multiplier": mult}


def render_memo(report: dict) -> str:
    rs_idx = {
        (r["window_id"], r["scheme"], round(float(r["pov_rate"]), 4), r["scenario"]): r
        for r in report.get("replay_summary", [])
    }
    cb = report.get("counterfactuals_and_boundaries", {})
    od = report.get("order_decisions", {})
    diag = report.get("post_trade_diagnostics", {})

    lines = [
        "# PERP-X execution and pre-trade risk decisions (v1.0.0)",
        "",
        "## Historical replay and capacity",
    ]
    if ("W01", "unified", 0.01, "base") in rs_idx and ("W02", "unified", 0.01, "base") in rs_idx:
        w1_u = rs_idx[("W01", "unified", 0.01, "base")]
        w1_l1 = rs_idx[("W01", "l1_cap", 0.01, "base")]
        w1_d = rs_idx[("W01", "depth_1pct", 0.01, "base")]
        w2_u = rs_idx[("W02", "unified", 0.01, "base")]
        w2_d = rs_idx[("W02", "depth_1pct", 0.01, "base")]
        mav = cb.get("misuse_all_volume_w01_005pct", {})
        mfp = cb.get("max_feasible_parent_qty", {})
        mef = cb.get("max_extra_fee_bp", {})
        lines.extend([
            "",
            "The replay line gives W01 best-ask fill (%), W02 unified cost (bp), "
            "W01 fill using all volume (%), and W02 maximum feasible parent quantity at 1% under `depth_1pct` (contracts).",
            "",
            f"REPLAY {w1_l1['fill_rate_pct']} {w2_u['total_cost_bp']} "
            f"{mav['all_vol_fill_rate_pct']} {mfp['W02_depth_1pct']}",
            "",
            f"- **W01, 80 contracts at 1% participation.** Under `unified`, the fill rate was "
            f"{w1_u['fill_rate_pct']:.2f}% at {w1_u['total_cost_bp']:.2f} bp. Taking only the best ask "
            f"(`l1_cap`) cut the fill rate to {w1_l1['fill_rate_pct']:.2f}%. The minimum fill rate was the first constraint breached "
            f"(`FILL_RATE`). The largest feasible order was {mfp.get('W01_l1_cap_1pct', 0):.1f} contracts. "
            f"Total cost was {w1_l1['total_cost_bp']:.2f} bp; the low total reflects the opportunity gain on "
            f"unfilled contracts (`UNFILLED_OPPORTUNITY_GAIN`). Sweeping to +1% "
            f"(`depth_1pct`) filled {w1_d['fill_rate_pct']:.2f}% at {w1_d['total_cost_bp']:.2f} bp, "
            f"leaving {mef.get('W01_depth_1pct', 0):.2f} bp of fee headroom.",
            f"- **W02, 80 contracts at 1% participation.** The unified cost of {w2_u['total_cost_bp']:.2f} bp "
            f"exceeded the 35.0 bp limit by {abs(w2_u['cost_margin_bp']):.2f} bp. Unrounded values govern "
            f"the decision (`passed=false`). The `depth_1pct` cost was {w2_d['total_cost_bp']:.2f} bp. "
            f"Maximum feasible parent quantity was {mfp.get('W02_unified_1pct', 0):.1f} contracts under `unified` and "
            f"{mfp.get('W02_depth_1pct', 0):.1f} contracts under `depth_1pct`, falling to "
            f"{mfp.get('W02_depth_2pct', 0):.1f} contracts for the latter at 2% participation.",
            f"- **Counterfactuals and nonmonotonicity.** Using total traded volume instead of active buy volume for W01 at 0.5% participation would inflate the fill rate from "
            f"{mav.get('correct_fill_rate_pct', 0):.2f}% to {mav.get('all_vol_fill_rate_pct', 0):.2f}% "
            f"at {mav.get('all_vol_total_cost_bp', 0):.2f} bp and lead to a false approval. "
            "Early aggressive buying drove W01 costs at 2% (`FRONT_LOADED_PRICE_IMPACT`). "
            "Slow execution exposed W02 to late price increases at 0.5% (`BACK_LOADED_ADVERSE_DRIFT`).",
        ])

    lines.extend([
        "",
        "## Pre-trade decisions and intraday controls",
        "",
        "Each approval line lists the order, decision, binding constraint, volume cap and immediate quantity "
        "(contracts), pause pace ratio, cost ceiling (bp), minimum depth (contracts), resume pace ratio, "
        "and resume cost ceiling (bp).",
        "",
        "Pause on invalid quotes, insufficient depth, or a breach of the running cost limit. From bucket 3, also pause if pace "
        "falls below its threshold and cost exceeds the fee rate by more than 5 bp. Resume only with a "
        "valid quote, sufficient depth, and both recovery thresholds met.",
    ])
    for oid, item in od.items():
        fc = item["forecast"]
        ap = item["approval"]
        ir = item["intraday_rule"]
        lines.extend([
            "",
            f"APPROVAL {oid} {ap['decision']} {ap['binding_constraint']} "
            f"{ap['volume_constrained_max_qty']} {ap['immediate_executable_qty']} "
            f"{ir['min_cum_active_buy_ratio']} {ir['max_running_cost_bp']} {ir['min_depth_qty']} "
            f"{ir['resume_cum_active_buy_ratio']} {ir['resume_max_running_cost_bp']}",
            "",
            f"- **{oid}:** P10 fill rate {fc['fill_rate_pct_q10']:.2f}%, P90 total cost {fc['total_cost_bp_q90']:.2f} bp, "
            f"`allow_resume={ap['allow_resume']}`, buffer evidence `{ap.get('risk_buffer_evidence', {})}`.",
        ])

    lines.extend([
        "",
        "## Post-trade diagnostics and limitations",
        "",
        f"Mean 30-second realized spread was {diag.get('W01_mean_realized_spread_30s_bp', 0):.2f} bp "
        f"for W01 and {diag.get('W02_mean_realized_spread_30s_bp', 0):.2f} bp for W02. "
        "This temporary impact diagnostic is excluded from pre-trade decisions. "
        "Snapshots show resting depth at a single instant and cannot establish replenishment rates. "
        "Attributing liquidity differences to announcements requires release timestamps accurate to the minute.",
    ])
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--out-csv", required=True)
    ap.add_argument("--out-memo", default="")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    rules = cfg["rules"]
    parent_qty = float(rules["parent_qty"])
    pov_rates = [float(x) for x in rules["pov_rates"]]
    bucket_count = int(rules["bucket_count"])
    bucket_ms = int(rules["bucket_ms"])
    base_fee_bp = float(rules["base_fee_bp"])
    max_quote_age_ms = int(rules["max_quote_age_ms"])
    max_depth_age_ms = int(rules["max_depth_age_ms"])
    depth_pct_level = float(rules.get("depth_pct_level", 1.0))
    min_fill_pct = float(rules["min_fill_rate_pct"])
    max_cost_bp = float(rules["max_total_cost_bp"])
    grid_step = float(rules.get("qty_search_grid", {}).get("step", 0.1))

    scenarios = cfg["scenarios"]
    schemes = cfg["schemes"]
    delays = sorted(set([0] + [int(s["delay_ms"]) for s in scenarios]))

    wdata_map = {}
    benchmarks = {}
    for wcfg in cfg.get("replay_windows", []):
        wd = load_replay_window_data(
            data_dir, wcfg, bucket_count, bucket_ms, delays, max_quote_age_ms, max_depth_age_ms, depth_pct_level
        )
        wdata_map[wcfg["window_id"]] = wd
        benchmarks[wcfg["window_id"]] = {
            "arrival_quote_event_time_ms": wd["arrival_q"][0],
            "arrival_quote_update_id": wd["arrival_q"][1],
            "arrival_mid": round(wd["arrival_q"][5], 4),
            "end_quote_event_time_ms": wd["end_q"][0],
            "end_quote_update_id": wd["end_q"][1],
            "end_mid": round(wd["end_q"][5], 4),
            "window_active_buy_qty": round(sum(wd["active_buckets"]), 4),
            "window_all_volume_qty": round(sum(wd["all_buckets"]), 4),
            "pre_5m_active_buy_qty": round(wd["pre_5m_active"], 4),
            "book_depth_clock_aligned": bool(wd["clock_aligned"]),
        }

    replay_summary = []
    csv_rows = []
    base_rows_by_key = {}
    for wcfg in cfg.get("replay_windows", []):
        wid = wcfg["window_id"]
        wd = wdata_map[wid]
        for scheme in schemes:
            for pov in pov_rates:
                for sc in scenarios:
                    s_res, b_rows = simulate_replay(
                        wd, scheme, pov, parent_qty,
                        int(sc["delay_ms"]), float(sc["fee_bp"]),
                        bucket_ms, min_fill_pct, max_cost_bp,
                    )
                    replay_summary.append({
                        "window_id": wid,
                        "scheme": scheme,
                        "pov_rate": pov,
                        "scenario": sc["id"],
                        **s_res,
                    })
                    if sc["id"] == "base":
                        base_rows_by_key[(wid, scheme, round(pov, 4))] = (s_res, b_rows)
                    for r in b_rows:
                        r_copy = dict(r)
                        r_copy["scenario"] = sc["id"]
                        csv_rows.append(r_copy)

    cb = {}
    post_diag = {
        "note": "Post-trade 30s realized spread / temporary impact kept strictly separate from ex-ante approval criteria.",
    }
    if "W01" in wdata_map and "W02" in wdata_map:
        w1, w2 = wdata_map["W01"], wdata_map["W02"]
        s_w1_005_corr, rows_w1_005 = simulate_replay(w1, "unified", 0.005, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, False)
        s_w1_005_all, _ = simulate_replay(w1, "unified", 0.005, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, True)
        s_w1_1_uni, _ = simulate_replay(w1, "unified", 0.01, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp)
        s_w1_1_l1, rows_w1_1_l1 = simulate_replay(w1, "l1_cap", 0.01, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp)
        s_w1_2_uni, rows_w1_2_uni = simulate_replay(w1, "unified", 0.02, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp)
        s_w2_005_uni, rows_w2_005_uni = simulate_replay(w2, "unified", 0.005, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp)
        s_w2_1_uni, _ = simulate_replay(w2, "unified", 0.01, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp)

        # Peak price filled bucket in W01 2% and W02 0.5% for concrete verifiable bucket evidence
        w1_2_filled = [r for r in rows_w1_2_uni if r["exec_qty"] > 0]
        w1_peak_b = max(w1_2_filled, key=lambda r: r["exec_price"])
        w2_005_filled = [r for r in rows_w2_005_uni if r["exec_qty"] > 0]
        w2_peak_b = max(w2_005_filled, key=lambda r: r["exec_price"])

        cb = {
            "misuse_all_volume_w01_005pct": {
                "correct_fill_rate_pct": s_w1_005_corr["fill_rate_pct"],
                "correct_total_cost_bp": s_w1_005_corr["total_cost_bp"],
                "all_vol_fill_rate_pct": s_w1_005_all["fill_rate_pct"],
                "all_vol_total_cost_bp": s_w1_005_all["total_cost_bp"],
                "flips_approval": bool((not s_w1_005_corr["passed"]) and s_w1_005_all["passed"]),
                "evidence": {
                    "window_id": "W01",
                    "bucket_idx": 1,
                    "field": "active_buy_qty",
                    "value": rows_w1_005[0]["active_buy_qty"],
                },
            },
            "ignore_l1_capacity_w01_1pct": {
                "unified_fill_rate_pct": s_w1_1_uni["fill_rate_pct"],
                "unified_total_cost_bp": s_w1_1_uni["total_cost_bp"],
                "l1_cap_fill_rate_pct": s_w1_1_l1["fill_rate_pct"],
                "l1_cap_total_cost_bp": s_w1_1_l1["total_cost_bp"],
                "first_failed_redline": "FILL_RATE" if s_w1_1_l1["fill_rate_pct"] < min_fill_pct else "NONE",
                "negative_cost_cause": "UNFILLED_OPPORTUNITY_GAIN" if (s_w1_1_l1["total_cost_bp"] < 0 and s_w1_1_l1["opportunity_cost_bp"] < 0) else "NONE",
                "evidence": {
                    "window_id": "W01",
                    "bucket_idx": bucket_count,
                    "field": "remaining_qty",
                    "value": rows_w1_1_l1[-1]["remaining_qty"],
                },
            },
            "pov_non_monotonicity": {
                "w01_2pct_vs_1pct": {
                    "cost_diff_bp": round(s_w1_2_uni["total_cost_bp"] - s_w1_1_uni["total_cost_bp"], 4),
                    "primary_driver": "FRONT_LOADED_PRICE_IMPACT",
                    "evidence": {
                        "window_id": "W01",
                        "bucket_idx": w1_peak_b["bucket_idx"],
                        "field": "exec_price",
                        "value": w1_peak_b["exec_price"],
                    },
                },
                "w02_005pct_vs_1pct": {
                    "cost_diff_bp": round(s_w2_005_uni["total_cost_bp"] - s_w2_1_uni["total_cost_bp"], 4),
                    "primary_driver": "BACK_LOADED_ADVERSE_DRIFT",
                    "evidence": {
                        "window_id": "W02",
                        "bucket_idx": w2_peak_b["bucket_idx"],
                        "field": "exec_price",
                        "value": w2_peak_b["exec_price"],
                    },
                },
            },
            "max_feasible_parent_qty": {
                "W01_unified_1pct": find_max_parent_qty_on_grid(w1, "unified", 0.01, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, parent_qty, grid_step),
                "W01_l1_cap_1pct": find_max_parent_qty_on_grid(w1, "l1_cap", 0.01, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, parent_qty, grid_step),
                "W01_depth_1pct": find_max_parent_qty_on_grid(w1, "depth_1pct", 0.01, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, parent_qty, grid_step),
                "W02_unified_1pct": find_max_parent_qty_on_grid(w2, "unified", 0.01, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, parent_qty, grid_step),
                "W02_depth_1pct": find_max_parent_qty_on_grid(w2, "depth_1pct", 0.01, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, parent_qty, grid_step),
                "W02_depth_2pct": find_max_parent_qty_on_grid(w2, "depth_1pct", 0.02, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp, parent_qty, grid_step),
            },
            "max_extra_fee_bp": {
                "W01_unified_1pct": find_max_extra_fee_bp(w1, "unified", 0.01, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp),
                "W01_depth_1pct": find_max_extra_fee_bp(w1, "depth_1pct", 0.01, parent_qty, 0, base_fee_bp, bucket_ms, min_fill_pct, max_cost_bp),
            },
            "min_active_buy_for_95pct_fill_at_1pct_pov": {
                "qty_80": round((min_fill_pct / 100.0) * 80.0 / 0.01, 2),
                "qty_50": round((min_fill_pct / 100.0) * 50.0 / 0.01, 2),
                "qty_20": round((min_fill_pct / 100.0) * 20.0 / 0.01, 2),
            },
        }
        if ("W01", "depth_1pct", 0.01) in base_rows_by_key:
            post_diag["W01_mean_realized_spread_30s_bp"] = compute_realized_spread_30s_bp(w1, base_rows_by_key[("W01", "depth_1pct", 0.01)][1])
        if ("W02", "depth_1pct", 0.01) in base_rows_by_key:
            post_diag["W02_mean_realized_spread_30s_bp"] = compute_realized_spread_30s_bp(w2, base_rows_by_key[("W02", "depth_1pct", 0.01)][1])

    order_decisions = {}
    w1_ref = wdata_map.get("W01")
    w2_ref = wdata_map.get("W02")
    for wo in cfg.get("work_orders", []):
        oid = wo["order_id"]
        feat = load_order_pre_features(data_dir, wo, depth_pct_level)
        order_decisions[oid] = build_order_decision(wo, feat, bucket_count, w1_ref, w2_ref)

    out_report = {
        "window_benchmarks": benchmarks,
        "replay_summary": replay_summary,
        "counterfactuals_and_boundaries": cb,
        "order_decisions": order_decisions,
        "post_trade_diagnostics": post_diag,
        "engine_metadata": {
            "engine_version": "1.0.0-reference",
            "stdlib_only": True,
            "parent_qty": parent_qty,
            "base_fee_bp": base_fee_bp,
        },
    }

    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(out_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    csv_cols = cfg["output_contract"]["csv_columns"]
    Path(args.out_csv).parent.mkdir(parents=True, exist_ok=True)
    with Path(args.out_csv).open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=csv_cols)
        writer.writeheader()
        for r in csv_rows:
            writer.writerow({k: r.get(k, "") for k in csv_cols})

    if args.out_memo:
        Path(args.out_memo).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_memo).write_text(render_memo(out_report), encoding="utf-8")


if __name__ == "__main__":
    main()
