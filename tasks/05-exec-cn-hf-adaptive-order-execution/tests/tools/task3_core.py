#!/usr/bin/env python3
"""Task 3 (Adaptive Execution vs. Standard TWAP) parent generator, matching engine, and scorer.

Standard library only. Implements:
  - Deterministic, lookahead-free daily 30-stock parent order generation (with odd-lot sells,
    STAR Market 200+1 lot rules, ST 5% / Main 10% / ChiNext & STAR 20% price limits, tight T+1
    sellable balance and reserved cash budget on open resting orders).
  - Full 10-level order book + incremental trade/order/cancel flow observations every 10s.
  - Active IOC depth-walking matching + conservative FIFO passive limit-order queue matching
    (no sub-spread virtual queue-jumping; opposite-side aggressive trade flow drains prior queue first).
  - Single-use depleted liquidity ledger (30s exponential recovery), Gatheral-Almgren-Chriss
    no-dynamic-arbitrage linear transient impact resilience pool + convex immediate depth slippage +
    permanent market impact (including passive information footprint and terminal valuation impact).
  - Realistic institutional A-share fee schedule: 1.5 bps commission with 1.50 CNY minimum commission
    per executed child order, 0.1 bps transfer fee, and 5.0 bps sell-only stamp duty.
  - Proper separation of normal 50ms transit-race late cancels (late_cancel_noops) from rule rejections.
"""
import bisect
import hashlib
import math
import statistics

from level2_core import QUOTE_MAX_AGE_MS, is_valid_two_sided_quote


def _finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)

def interpolate_piecewise(x, knots):
    if not _finite(x):
        raise ValueError("Non-finite score input")
    if len(knots) < 2:
        raise ValueError("At least 2 knots required")
    if knots[0][1] != 0.0 or knots[-1][1] != 1.0:
        raise ValueError("Knot y-endpoints must span [0.0, 1.0]")
    for (x0, y0), (x1, y1) in zip(knots, knots[1:]):
        if x0 >= x1 or y0 > y1:
            raise ValueError("Knots must be strictly increasing in x and nondecreasing in y")
    if x <= knots[0][0]:
        return 0.0
    if x >= knots[-1][0]:
        return 1.0
    xs = [k[0] for k in knots]
    idx = bisect.bisect_right(xs, x)
    x0, y0 = knots[idx - 1]
    x1, y1 = knots[idx]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)

STEP_MS = 10000
TWAP_SLOT_MS = 60000
LATENCY_MS = 50

EXECUTION_WINDOWS_MS = (
    (9 * 3600 * 1000 + 35 * 60 * 1000, 10 * 3600 * 1000 + 5 * 60 * 1000),   # 09:35 - 10:05 (30m)
    (10 * 3600 * 1000 + 15 * 60 * 1000, 11 * 3600 * 1000),                   # 10:15 - 11:00 (45m)
    (13 * 3600 * 1000 + 5 * 60 * 1000, 13 * 3600 * 1000 + 50 * 60 * 1000),   # 13:05 - 13:50 (45m)
    (13 * 3600 * 1000 + 55 * 60 * 1000, 14 * 3600 * 1000 + 40 * 60 * 1000),  # 13:55 - 14:40 (45m)
)

DEFAULT_SIM_PARAMS = {
    "step_ms": STEP_MS,
    "twap_interval_ms": TWAP_SLOT_MS,
    "twap_collar_bps": 25.0,
    "twap_final_collar_bps": 60.0,
    "latency_ms": LATENCY_MS,
    "commission_bps": 1.5,
    "min_commission_cny": 1.5,
    "transfer_fee_bps": 0.1,
    "sell_stamp_duty_bps": 5.0,
    "unfinished_penalty_bps": 35.0,
    "replenish_tau_sec": 30.0,
    "impact_decay_tau_sec": 45.0,
    "temp_impact_coeff_bps": 14.0,
    "immediate_slippage_exponent": 0.85,
    "immediate_slippage_weight": 0.65,
    "perm_impact_coeff_bps": 18.0,
    "passive_perm_impact_factor": 0.65,
    "passive_adverse_cross_factor": 0.35,
    "passive_same_price_capture": 0.35,
    "passive_cross_capture": 0.60,
    "passive_improve_queue_ratio": 0.65,
    "max_participation_rate": 0.25,
    "min_participation_floor_lots": 4,
    "schedule_catchup_factor": 1.35,
    "max_actions_per_step": 8,
}


def _det_int(seed_text):
    return int(hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:16], 16)


def slice_canonical_for_window(canonical_day, start_ms, end_ms, include_train_daily_vol=False):
    """Trim canonical symbol-day strictly to [start_ms - 15000, end_ms] so no post-deadline data exists."""
    lo = start_ms - 15000
    hi = end_ms
    full_vol = sum(tr[4] for tr in canonical_day["trades"]) if include_train_daily_vol else None
    return {
        "task_bundle": "task3_v1",
        "schema_version": 1,
        "symbol": canonical_day["symbol"],
        "date": canonical_day["date"],
        "exchange": canonical_day["exchange"],
        "is_st": canonical_day["is_st"],
        "order_semantics": canonical_day["order_semantics"],
        "prev_close": canonical_day["prev_close"],
        "rules": canonical_day["rules"],
        "train_full_day_volume": full_vol,
        "quotes": [q for q in canonical_day["quotes"] if lo <= q[0] <= hi],
        "orders": [o for o in canonical_day["orders"] if lo <= o[0] <= hi],
        "cancels": [c for c in canonical_day["cancels"] if lo <= c[0] <= hi],
        "trades": [t for t in canonical_day["trades"] if lo <= t[0] <= hi],
    }


def estimate_prior_liquidity(train_canonical_days):
    """Compute strictly historical training-period median daily volume per symbol and per board."""
    by_sym = {}
    by_board = {}
    for d in train_canonical_days:
        fv = d.get("train_full_day_volume")
        vol = int(fv) if fv is not None else sum(tr[4] for tr in d["trades"])
        sym = d["symbol"]
        brd = d["rules"]["board"]
        by_sym.setdefault(sym, []).append(vol)
        by_board.setdefault(brd, []).append(vol)
    sym_med = {s: float(statistics.median(vs)) for s, vs in by_sym.items() if vs}
    brd_med = {b: float(statistics.median(vs)) for b, vs in by_board.items() if vs}
    global_med = float(statistics.median([v for vs in by_sym.values() for v in vs])) if by_sym else 2000000.0
    return {"symbol_median_daily_vol": sym_med, "board_median_daily_vol": brd_med, "global_median": global_med}


def build_parent_scenario(canonical_day, day_rank, prior_liq):
    """Construct one causal parent order scenario without touching post-start market outcomes."""
    symbol = canonical_day["symbol"]
    day_index = int(canonical_day["day_index"])
    day_tag = "day_%03d" % day_index
    rules = canonical_day["rules"]
    board = rules["board"]
    min_qty = int(rules["min_order_qty"])
    step_qty = int(rules["quantity_step"])
    lower_lim = float(rules["lower_price_limit"])
    upper_lim = float(rules["upper_price_limit"])

    h_val = _det_int("%s|%s|window" % (day_tag, symbol))
    start_ms, end_ms = EXECUTION_WINDOWS_MS[h_val % len(EXECUTION_WINDOWS_MS)]
    quotes = canonical_day["quotes"]
    if quotes and (quotes[-1][0] - quotes[0][0]) <= 55 * 60 * 1000:
        q_lo, q_hi = quotes[0][0], quotes[-1][0]
        for ws, we in EXECUTION_WINDOWS_MS:
            if q_lo <= ws + 30000 and we - 60000 <= q_hi and q_lo >= ws - 60000 and q_hi <= we + 30000:
                start_ms, end_ms = ws, we
                break

    # Balanced buy/sell across the 30 daily ranked symbols
    side = "buy" if (day_rank % 2 == 0) else "sell"

    q_times = [q[0] for q in quotes]
    q_idx = bisect.bisect_right(q_times, start_ms) - 1
    if q_idx < 0:
        return None
    q0 = quotes[q_idx]
    if start_ms - q0[0] > QUOTE_MAX_AGE_MS or not is_valid_two_sided_quote(q0[1], q0[2], q0[3], q0[4]):
        return None
    arrival_mid = 0.5 * (q0[1][0] + q0[2][0])
    if not (lower_lim <= q0[1][0] < q0[2][0] <= upper_lim):
        return None

    hist_daily_vol = prior_liq["symbol_median_daily_vol"].get(
        symbol,
        prior_liq["board_median_daily_vol"].get(board, prior_liq["global_median"]),
    )
    win_frac = (end_ms - start_ms) / (237.0 * 60.0 * 1000.0)
    size_tier = ("small", "medium", "large")[_det_int("%s|%s|tier" % (day_tag, symbol)) % 3]
    tier_mult = {"small": 0.025, "medium": 0.045, "large": 0.070}[size_tier]
    raw_target = max(min_qty * 6, int(round(hist_daily_vol * win_frac * tier_mult)))
    raw_target = min(raw_target, 250000)

    if board == "68.SH":
        target_qty = max(200, raw_target)
    else:
        base_lots = max(6, raw_target // 100) * 100
        # Inject realistic odd-lot remainders on 1/3 of sell orders (from prior corporate actions)
        if side == "sell" and (_det_int("%s|%s|odd" % (day_tag, symbol)) % 3 == 0):
            odd_tail = 10 + (_det_int("%s|%s|tail" % (day_tag, symbol)) % 89)
            target_qty = base_lots + odd_tail
        else:
            target_qty = base_lots

    delta_shares = target_qty if side == "buy" else -target_qty
    # Tight A-share counter constraints: T+1 sellable exactly matches sell target; resting buy orders reserve cash
    if side == "sell":
        initial_pos = target_qty + min_qty * 2
        sellable_qty = target_qty
        cash = round(target_qty * arrival_mid * 0.25, 2)
    else:
        initial_pos = min_qty * 2
        sellable_qty = initial_pos
        cash = round(target_qty * upper_lim * 1.005 + 500.0, 2)

    return {
        "parent_id": canonical_day.get("slice_id") or ("%s_%s" % (day_tag, symbol)),
        "symbol": symbol,
        "day_index": day_index,
        "exchange": canonical_day["exchange"],
        "board": board,
        "order_semantics": canonical_day["order_semantics"],
        "size_tier": size_tier,
        "side": side,
        "delta_shares": delta_shares,
        "target_qty": target_qty,
        "initial_position": initial_pos,
        "sellable_qty": sellable_qty,
        "initial_cash": cash,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "arrival_midprice": round(arrival_mid, 6),
        "prior_daily_volume": round(hist_daily_vol, 1),
        "min_order_qty": min_qty,
        "quantity_step": step_qty,
        "allow_odd_lot_sell_clear": bool(rules["allow_odd_lot_sell_clear"]),
        "lower_price_limit": lower_lim,
        "upper_price_limit": upper_lim,
    }


def _incremental_order_fee_cny(side, prev_order_notional, add_notional, params):
    """A-share per-child-order fee: max(min_commission_cny, notional * commission_bps) + transfer fee + sell stamp duty."""
    if add_notional <= 0.0:
        return 0.0
    comm_rate = float(params["commission_bps"]) / 10000.0
    min_comm = float(params.get("min_commission_cny", 1.5))
    prev_comm = 0.0 if prev_order_notional <= 0.0 else max(min_comm, prev_order_notional * comm_rate)
    new_comm = max(min_comm, (prev_order_notional + add_notional) * comm_rate)
    prop_bps = float(params["transfer_fee_bps"]) + (float(params["sell_stamp_duty_bps"]) if side == "sell" else 0.0)
    return (new_comm - prev_comm) + add_notional * (prop_bps / 10000.0)


def validate_lot_qty(qty, side, uncommitted_remaining, min_qty, step_qty, allow_odd_sell):
    if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
        return False, "nonpositive_or_nonint_qty"
    if qty > uncommitted_remaining:
        return False, "exceeds_remaining_target"
    if side == "sell" and allow_odd_sell and uncommitted_remaining < min_qty:
        if qty == uncommitted_remaining:
            return True, "ok_odd_lot_clear"
        return False, "odd_lot_sell_must_clear_exact_remainder"
    if qty < min_qty:
        return False, "below_min_order_qty"
    if step_qty > 1 and (qty - min_qty) % step_qty != 0:
        if side == "sell" and allow_odd_sell and qty == uncommitted_remaining:
            return True, "ok_full_remainder_with_odd_tail"
        return False, "violates_quantity_step"
    return True, "ok"


def run_standard_twap_policy_step(observation, interval_ms=TWAP_SLOT_MS):
    """Authoritative Standard 60s TWAP reference baseline (with 25/60 bps marketable limit collar & odd-lot clearing)."""
    now = int(observation["ts_ms"])
    orders = []
    for p in observation["parents"]:
        start, end = int(p["start_ms"]), int(p["end_ms"])
        if not (start <= now < end):
            continue
        elapsed = now - start
        is_slot_boundary = (elapsed % interval_ms) < STEP_MS
        is_last_minute = (end - now) <= interval_ms
        if not (is_slot_boundary or is_last_minute):
            continue
        target = int(p["target_qty"])
        filled = int(p["filled_qty"])
        live = int(p["open_qty"])
        committed = filled + live
        rem = max(0, target - committed)
        if rem <= 0:
            continue
        slots = max(1, (end - start + interval_ms - 1) // interval_ms)
        due_slots = min(slots, elapsed // interval_ms + 1)
        desired_cum = target if due_slots >= slots else (target * due_slots) // slots
        raw_need = max(0, desired_cum - committed)
        cap = int(p["available_participation_qty"])
        qty = min(raw_need, rem, cap)
        if qty <= 0:
            continue
        min_q = int(p["min_order_qty"])
        step_q = int(p["quantity_step"])
        side = p["side"]
        allow_odd = bool(p.get("allow_odd_lot_sell_clear", True))
        if side == "sell" and allow_odd and qty == rem:
            pass
        elif qty >= min_q:
            if step_q > 1:
                qty = min_q + ((qty - min_q) // step_q) * step_q
        else:
            continue
        ok_lot, _ = validate_lot_qty(qty, side, rem, min_q, step_q, allow_odd)
        if not ok_lot:
            continue
        touch = float(p["ask1"] if side == "buy" else p["bid1"])
        lo, hi = float(p["lower_price_limit"]), float(p["upper_price_limit"])
        if not (math.isfinite(touch) and touch > 0 and lo <= touch <= hi):
            continue
        collar_bps = 60.0 if is_last_minute else 25.0
        if side == "buy":
            px = min(hi, round(touch * (1.0 + collar_bps / 10000.0) + 0.01, 2))
        else:
            px = max(lo, round(touch * (1.0 - collar_bps / 10000.0) - 0.01, 2))
        avail_cash = float(p.get("available_cash", p.get("cash", 1e18)))
        if side == "buy" and (qty * px * 1.00016 + 1.5) > avail_cash:
            qty = int(max(0.0, avail_cash - 1.5) / (px * 1.00016))
            if step_q > 1 and qty >= min_q:
                qty = min_q + ((qty - min_q) // step_q) * step_q
            if qty < min_q:
                continue
        orders.append({
            "action": "place",
            "parent_id": p["parent_id"],
            "side": side,
            "qty": int(qty),
            "limit_price": px,
            "time_in_force": "IOC",
        })
    return orders


def simulate_parent_execution(canonical_day, parent, step_callback, sim_params=None):
    """Replay one parent order causally with single-use depleted liquidity, conservative FIFO passive queue, and impact."""
    params = dict(DEFAULT_SIM_PARAMS)
    if sim_params:
        params.update(sim_params)

    quotes = canonical_day["quotes"]
    orders_stream = canonical_day["orders"]
    cancels_stream = canonical_day["cancels"]
    trades_stream = canonical_day["trades"]
    q_times = [q[0] for q in quotes]
    t_times = [tr[0] for tr in trades_stream]

    start_ms = int(parent["start_ms"])
    end_ms = int(parent["end_ms"])
    side = parent["side"]
    s_sign = 1 if side == "buy" else -1
    target_qty = int(parent["target_qty"])
    min_qty = int(parent["min_order_qty"])
    step_qty = int(parent["quantity_step"])
    allow_odd_sell = bool(parent["allow_odd_lot_sell_clear"])
    lower_lim = float(parent["lower_price_limit"])
    upper_lim = float(parent["upper_price_limit"])
    arrival_mid = float(parent["arrival_midprice"])
    prior_daily_vol = max(10000.0, float(parent["prior_daily_volume"]))
    buy_fee_mult = 1.0 + (float(params["commission_bps"]) + float(params["transfer_fee_bps"])) / 10000.0
    min_comm = float(params.get("min_commission_cny", 1.5))
    slip_exp = float(params.get("immediate_slippage_exponent", 0.85))
    slip_w = float(params.get("immediate_slippage_weight", 0.65))

    filled_qty = 0
    current_pos = int(parent["initial_position"])
    sellable_qty = int(parent["sellable_qty"])
    cash = float(parent["initial_cash"])
    total_notional = 0.0
    total_fees = 0.0

    open_orders = {}
    order_exec_notional = {}
    known_oids = set()
    canceled_oids = set()
    next_oid = 1

    non_endgame_passive_orders = 0
    non_endgame_zero_fill_cancels = 0
    tca_timing_cny = 0.0
    tca_spread_depth_cny = 0.0
    tca_impact_cny = 0.0

    depleted_ask = {}
    depleted_bid = {}
    temp_impact_bps = 0.0
    perm_impact_bps = 0.0
    max_single_step_impact_bps = 0.0
    last_decay_ms = start_ms

    fills_log = []
    submitted_count = 0
    executed_child_orders = set()
    rejected_count = 0
    late_cancel_noops = 0
    rejection_reasons = {}

    def _reserved_buy_cash():
        if side != "buy":
            return 0.0
        tot = 0.0
        for oid, od in open_orders.items():
            rem_n = od["rem_qty"] * od["price"]
            extra_min = 0.0 if order_exec_notional.get(oid, 0.0) > 0.0 else min_comm
            tot += rem_n * buy_fee_mult + extra_min
        return tot

    def _decay_state(now_ms):
        nonlocal temp_impact_bps, last_decay_ms
        dt_sec = max(0.0, (now_ms - last_decay_ms) / 1000.0)
        if dt_sec <= 0.0:
            return
        rep_factor = math.exp(-dt_sec / float(params["replenish_tau_sec"]))
        for ledger in (depleted_ask, depleted_bid):
            for k in list(ledger.keys()):
                nv = ledger[k] * rep_factor
                if nv < 1.0:
                    del ledger[k]
                else:
                    ledger[k] = nv
        imp_factor = math.exp(-dt_sec / float(params["impact_decay_tau_sec"]))
        temp_impact_bps *= imp_factor
        last_decay_ms = now_ms

    def _effective_book(at_ms):
        idx = bisect.bisect_right(q_times, at_ms) - 1
        if idx < 0:
            return None
        q = quotes[idx]
        q_ts, bp_raw, ap_raw, bs_raw, as_raw = q[0], q[1], q[2], q[3], q[4]
        bp, ap, bs, as_ = list(bp_raw), list(ap_raw), [], []
        for px, sz in zip(bp, bs_raw):
            key = round(px * 100)
            rem_sz = max(0, int(sz - round(depleted_bid.get(key, 0.0)))) if px > 0 else 0
            bs.append(rem_sz)
        for px, sz in zip(ap, as_raw):
            key = round(px * 100)
            rem_sz = max(0, int(sz - round(depleted_ask.get(key, 0.0)))) if px > 0 else 0
            as_.append(rem_sz)
        return q_ts, bp, ap, bs, as_

    def _record_fill(oid, fill_ms, px, qty, liquidity_flag, ref_mid=None, no_impact_px=None):
        nonlocal filled_qty, current_pos, sellable_qty, cash, total_notional, total_fees
        nonlocal tca_timing_cny, tca_spread_depth_cny, tca_impact_cny
        notional = px * qty
        prev_n = order_exec_notional.get(oid, 0.0)
        fee = _incremental_order_fee_cny(side, prev_n, notional, params)
        order_exec_notional[oid] = prev_n + notional
        executed_child_orders.add(oid)
        filled_qty += qty
        total_notional += notional
        total_fees += fee
        m_ref = float(ref_mid) if (ref_mid is not None and ref_mid > 0.0) else float(px)
        p_raw = float(no_impact_px) if (no_impact_px is not None and no_impact_px > 0.0) else float(px)
        tca_timing_cny += s_sign * (m_ref - arrival_mid) * qty
        tca_spread_depth_cny += s_sign * (p_raw - m_ref) * qty
        tca_impact_cny += s_sign * (px - p_raw) * qty
        if side == "buy":
            current_pos += qty
            # A-share T+1: intraday purchases do NOT increase sellable_qty
            cash -= (notional + fee)
        else:
            current_pos -= qty
            sellable_qty -= qty
            cash += (notional - fee)
        fills_log.append({
            "order_id": oid,
            "ts_ms": fill_ms,
            "price": round(px, 6),
            "qty": int(qty),
            "liquidity": liquidity_flag,
            "fee_cny": round(fee, 4),
        })

    def _match_passive_interval(t_left_ms, t_right_ms):
        nonlocal perm_impact_bps, temp_impact_bps
        if not open_orders or t_right_ms <= t_left_ms:
            return
        i_l = bisect.bisect_right(t_times, t_left_ms)
        i_r = bisect.bisect_right(t_times, t_right_ms)
        cap_same = float(params["passive_same_price_capture"])
        cap_cross = float(params["passive_cross_capture"])
        p_perm_f = float(params["passive_perm_impact_factor"])
        p_adv_f = float(params["passive_adverse_cross_factor"])

        for tr in trades_stream[i_l:i_r]:
            if not open_orders:
                break
            tr_ms, _, aggr, tr_px, tr_qty = tr[0], tr[1], tr[2], float(tr[3]), int(tr[4])
            # Only true opposite-side aggressive market orders execute against resting passive orders
            if side == "buy" and aggr != "S":
                continue
            if side == "sell" and aggr != "B":
                continue
            avail_tr_qty = tr_qty
            sorted_oids = sorted(
                open_orders.keys(),
                key=lambda oid: (-open_orders[oid]["price"] if side == "buy" else open_orders[oid]["price"], open_orders[oid]["placed_ms"]),
            )
            for oid in sorted_oids:
                if avail_tr_qty <= 0:
                    break
                od = open_orders[oid]
                opx = od["price"]
                eff_mkt_tr_px = tr_px * (1.0 + s_sign * perm_impact_bps / 10000.0)
                is_cross = (eff_mkt_tr_px < opx - 1e-6) if side == "buy" else (eff_mkt_tr_px > opx + 1e-6)
                is_touch = abs(eff_mkt_tr_px - opx) <= 1e-6
                if not (is_cross or is_touch):
                    continue

                # Strict conservative FIFO: prior queue_ahead must drain first under all fills (blocks sub-spread queue-jumping)
                consume_q = min(od["queue_ahead"], avail_tr_qty)
                od["queue_ahead"] -= consume_q
                spill = avail_tr_qty - consume_q
                avail_tr_qty -= consume_q
                fill_q = 0
                if spill > 0 and od["queue_ahead"] <= 0:
                    capture = cap_cross if is_cross else cap_same
                    fill_q = min(od["rem_qty"], int(spill * capture))
                    avail_tr_qty = max(0, avail_tr_qty - fill_q)

                if fill_q > 0:
                    need_min = 0.0 if order_exec_notional.get(oid, 0.0) > 0.0 else min_comm
                    if side == "buy" and (fill_q * opx * buy_fee_mult + need_min) > cash:
                        fill_q = max(0, int(max(0.0, cash - need_min) / (opx * buy_fee_mult)))
                    if fill_q > 0:
                        bk_fill = _effective_book(tr_ms)
                        fill_mid = (
                            0.5 * (bk_fill[1][0] + bk_fill[2][0])
                            if (bk_fill and bk_fill[1][0] > 0 and bk_fill[2][0] > bk_fill[1][0])
                            else opx
                        )
                        _record_fill(oid, tr_ms, opx, fill_q, "passive", ref_mid=fill_mid, no_impact_px=opx)
                        od["rem_qty"] -= fill_q
                        perm_impact_bps += p_perm_f * float(params["perm_impact_coeff_bps"]) * (fill_q / prior_daily_vol)
                        if is_cross:
                            opp_d = max(500, sum((bk_fill[4] if side == "buy" else bk_fill[3])) if bk_fill else 5000)
                            temp_impact_bps += p_adv_f * float(params["temp_impact_coeff_bps"]) * (fill_q / opp_d)
                        if od["rem_qty"] <= 0:
                            del open_orders[oid]

    o_idx = bisect.bisect_left([x[0] for x in orders_stream], start_ms)
    c_idx = bisect.bisect_left([x[0] for x in cancels_stream], start_ms)
    t_start_idx = bisect.bisect_left(t_times, start_ms)
    t_ptr = t_start_idx
    cum_window_mkt_vol = 0
    prev_eff_ms = start_ms

    for tick in range(start_ms, end_ms, STEP_MS):
        _match_passive_interval(prev_eff_ms, tick)
        prev_eff_ms = tick
        _decay_state(tick)

        step_orders = []
        while o_idx < len(orders_stream) and orders_stream[o_idx][0] <= tick:
            step_orders.append(orders_stream[o_idx])
            o_idx += 1
        step_cancels = []
        while c_idx < len(cancels_stream) and cancels_stream[c_idx][0] <= tick:
            step_cancels.append(cancels_stream[c_idx])
            c_idx += 1
        step_trades = []
        while t_ptr < len(trades_stream) and trades_stream[t_ptr][0] <= tick:
            step_trades.append(trades_stream[t_ptr])
            cum_window_mkt_vol += int(trades_stream[t_ptr][4])
            t_ptr += 1

        book_now = _effective_book(tick)
        if book_now is None:
            continue
        q_ts, bp, ap, bs, as_ = book_now
        b1 = bp[0] if bs[0] > 0 else 0.0
        a1 = ap[0] if as_[0] > 0 else 0.0

        live_qty = sum(od["rem_qty"] for od in open_orders.values())
        part_floor = int(params["min_participation_floor_lots"]) * min_qty
        max_cum_allowed = max(part_floor, int(cum_window_mkt_vol * float(params["max_participation_rate"])) + part_floor)
        elapsed_frac = (tick - start_ms + STEP_MS) / max(1.0, float(end_ms - start_ms))
        catchup_f = float(params.get("schedule_catchup_factor", 1.35))
        schedule_allowance = int(math.ceil(target_qty * min(1.0, elapsed_frac * catchup_f)))
        part_cap = max(0, max(max_cum_allowed, schedule_allowance) - (filled_qty + live_qty))
        avail_cap = min(max(0, target_qty - filled_qty - live_qty), part_cap)
        avail_cash_now = max(0.0, cash - _reserved_buy_cash()) if side == "buy" else cash

        t_vol = sum(tr[4] for tr in step_trades)
        t_buy = sum(tr[4] for tr in step_trades if tr[2] == "B")
        t_sell = sum(tr[4] for tr in step_trades if tr[2] == "S")
        t_vwap = (sum(tr[3] * tr[4] for tr in step_trades) / t_vol) if t_vol > 0 else (0.5 * (b1 + a1) if (b1 > 0 and a1 > 0) else arrival_mid)

        parent_obs = {
            "parent_id": parent["parent_id"],
            "symbol": parent["symbol"],
            "exchange": parent["exchange"],
            "board": parent["board"],
            "order_semantics": parent["order_semantics"],
            "side": side,
            "delta_shares": parent["delta_shares"],
            "target_qty": target_qty,
            "filled_qty": filled_qty,
            "remaining_qty": max(0, target_qty - filled_qty),
            "open_qty": live_qty,
            "open_orders": [
                {"order_id": oid, "price": od["price"], "remaining_qty": od["rem_qty"], "placed_ts_ms": od["placed_ms"]}
                for oid, od in sorted(open_orders.items())
            ],
            "initial_position": parent["initial_position"],
            "current_position": current_pos,
            "sellable_qty": sellable_qty,
            "available_sellable_qty": max(0, sellable_qty - live_qty) if side == "sell" else sellable_qty,
            "cash": round(cash, 2),
            "available_cash": round(avail_cash_now, 2),
            "prior_daily_volume": round(prior_daily_vol, 1),
            "start_ms": start_ms,
            "end_ms": end_ms,
            "arrival_midprice": arrival_mid,
            "min_order_qty": min_qty,
            "quantity_step": step_qty,
            "allow_odd_lot_sell_clear": allow_odd_sell,
            "lower_price_limit": lower_lim,
            "upper_price_limit": upper_lim,
            "available_participation_qty": avail_cap,
            "observed_window_market_volume": cum_window_mkt_vol,
            "bid1": b1,
            "ask1": a1,
            "quotes": {
                "quote_ts_ms": q_ts,
                "quote_age_ms": tick - q_ts,
                "bid_prices": bp,
                "ask_prices": ap,
                "bid_sizes": bs,
                "ask_sizes": as_,
            },
            "market_flow_10s": {
                "trade_volume": t_vol,
                "trade_buy_volume": t_buy,
                "trade_sell_volume": t_sell,
                "trade_vwap": round(t_vwap, 6),
                "order_buy_volume": sum(od[4] for od in step_orders if od[2] == "B"),
                "order_sell_volume": sum(od[4] for od in step_orders if od[2] == "S"),
                "cancel_buy_volume": sum(ca[4] for ca in step_cancels if ca[2] == "B"),
                "cancel_sell_volume": sum(ca[4] for ca in step_cancels if ca[2] == "S"),
            },
        }
        obs_envelope = {"ts_ms": tick, "parents": [parent_obs]}
        actions = step_callback(obs_envelope)
        if not isinstance(actions, list):
            submitted_count += 1
            rejected_count += 1
            rejection_reasons["non_list_response"] = rejection_reasons.get("non_list_response", 0) + 1
            continue

        eff_ms = min(end_ms, tick + int(params["latency_ms"]))
        _match_passive_interval(prev_eff_ms, eff_ms)
        prev_eff_ms = eff_ms
        _decay_state(eff_ms)

        eff_book = _effective_book(eff_ms)
        if eff_book is None:
            continue
        _, e_bp, e_ap, e_bs, e_as = eff_book

        max_acts = int(params.get("max_actions_per_step", 8))
        if len(actions) > max_acts:
            over_n = len(actions) - max_acts
            submitted_count += over_n
            rejected_count += over_n
            rejection_reasons["exceeds_max_actions_per_step"] = rejection_reasons.get("exceeds_max_actions_per_step", 0) + over_n

        for act in actions[:max_acts]:
            if not isinstance(act, dict):
                submitted_count += 1
                rejected_count += 1
                rejection_reasons["malformed_action"] = rejection_reasons.get("malformed_action", 0) + 1
                continue
            op_kind = act.get("action", "place")
            if act.get("parent_id") != parent["parent_id"]:
                submitted_count += 1
                rejected_count += 1
                rejection_reasons["wrong_parent_id"] = rejection_reasons.get("wrong_parent_id", 0) + 1
                continue

            if op_kind == "cancel":
                c_oid = act.get("order_id")
                if c_oid in open_orders:
                    canceled_od = open_orders[c_oid]
                    if (end_ms - eff_ms) > 90000 and canceled_od.get("non_endgame", False) and order_exec_notional.get(c_oid, 0.0) <= 0.0:
                        non_endgame_zero_fill_cancels += 1
                    del open_orders[c_oid]
                    canceled_oids.add(c_oid)
                    submitted_count += 1
                elif c_oid in known_oids and c_oid not in canceled_oids:
                    # Resting order legitimately filled during 50ms transit latency; not a compliance violation
                    late_cancel_noops += 1
                    canceled_oids.add(c_oid)
                else:
                    submitted_count += 1
                    rejected_count += 1
                    rejection_reasons["unknown_or_duplicate_cancel_order_id"] = rejection_reasons.get("unknown_or_duplicate_cancel_order_id", 0) + 1
                continue

            submitted_count += 1
            if op_kind != "place" or eff_ms >= end_ms:
                rejected_count += 1
                rejection_reasons["invalid_action_or_past_deadline"] = rejection_reasons.get("invalid_action_or_past_deadline", 0) + 1
                continue
            if act.get("side") != side:
                rejected_count += 1
                rejection_reasons["wrong_side"] = rejection_reasons.get("wrong_side", 0) + 1
                continue
            tif = act.get("time_in_force", "IOC")
            if tif not in ("IOC", "DAY", "GTC"):
                rejected_count += 1
                rejection_reasons["invalid_tif"] = rejection_reasons.get("invalid_tif", 0) + 1
                continue
            raw_px = act.get("limit_price")
            if not isinstance(raw_px, (int, float)) or isinstance(raw_px, bool) or not math.isfinite(raw_px):
                rejected_count += 1
                rejection_reasons["invalid_price"] = rejection_reasons.get("invalid_price", 0) + 1
                continue
            lim_px = round(float(raw_px), 2)
            if not (lower_lim - 1e-9 <= lim_px <= upper_lim + 1e-9) or lim_px <= 0.0:
                rejected_count += 1
                rejection_reasons["price_out_of_limit"] = rejection_reasons.get("price_out_of_limit", 0) + 1
                continue

            live_now = sum(od["rem_qty"] for od in open_orders.values())
            uncommitted = max(0, target_qty - filled_qty - live_now)
            qty = act.get("qty")
            ok_lot, lot_reason = validate_lot_qty(qty, side, uncommitted, min_qty, step_qty, allow_odd_sell)
            if not ok_lot:
                rejected_count += 1
                rejection_reasons[lot_reason] = rejection_reasons.get(lot_reason, 0) + 1
                continue
            if qty > avail_cap:
                rejected_count += 1
                rejection_reasons["exceeds_participation_cap"] = rejection_reasons.get("exceeds_participation_cap", 0) + 1
                continue
            if side == "sell" and (qty + live_now) > sellable_qty:
                rejected_count += 1
                rejection_reasons["exceeds_t1_sellable"] = rejection_reasons.get("exceeds_t1_sellable", 0) + 1
                continue
            free_cash = cash - _reserved_buy_cash()
            if side == "buy" and (qty * lim_px * buy_fee_mult + min_comm) > free_cash + 1e-6:
                rejected_count += 1
                rejection_reasons["insufficient_cash"] = rejection_reasons.get("insufficient_cash", 0) + 1
                continue

            cur_oid = next_oid
            next_oid += 1
            avail_cap -= qty
            rem_order = int(qty)

            # Active matching against available opposite levels up to limit_price
            aggr_filled = 0
            total_depth_opp = max(100, sum(e_as if side == "buy" else e_bs))
            eff_mid_now = (
                0.5 * (e_bp[0] + e_ap[0])
                if (e_bp[0] > 0 and e_ap[0] > e_bp[0] and e_bs[0] > 0 and e_as[0] > 0)
                else None
            )
            if side == "buy":
                for lvl in range(10):
                    lvl_px, lvl_sz = e_ap[lvl], e_as[lvl]
                    if rem_order <= 0 or lvl_px <= 0 or lvl_sz <= 0:
                        continue
                    eff_lvl_px = min(upper_lim, lvl_px * (1.0 + (temp_impact_bps + perm_impact_bps) / 10000.0))
                    if eff_lvl_px > lim_px + 1e-9:
                        continue
                    take = min(rem_order, lvl_sz)
                    step_imp = float(params["temp_impact_coeff_bps"]) * ((take / total_depth_opp) ** slip_exp)
                    cur_imp_bps = temp_impact_bps + perm_impact_bps + slip_w * step_imp
                    exec_px = min(upper_lim, lvl_px * (1.0 + cur_imp_bps / 10000.0))
                    need_min = 0.0 if order_exec_notional.get(cur_oid, 0.0) > 0.0 else min_comm
                    max_afford = max(0, int(max(0.0, cash - _reserved_buy_cash() - need_min) / (exec_px * buy_fee_mult)))
                    take = min(take, max_afford)
                    if take <= 0:
                        break
                    _record_fill(cur_oid, eff_ms, exec_px, take, "active", ref_mid=eff_mid_now, no_impact_px=lvl_px)
                    e_as[lvl] -= take
                    p_key = round(lvl_px * 100)
                    depleted_ask[p_key] = depleted_ask.get(p_key, 0.0) + take
                    rem_order -= take
                    aggr_filled += take
            else:
                for lvl in range(10):
                    lvl_px, lvl_sz = e_bp[lvl], e_bs[lvl]
                    if rem_order <= 0 or lvl_px <= 0 or lvl_sz <= 0:
                        continue
                    eff_lvl_px = max(lower_lim, lvl_px * (1.0 - (temp_impact_bps + perm_impact_bps) / 10000.0))
                    if eff_lvl_px < lim_px - 1e-9:
                        continue
                    take = min(rem_order, lvl_sz)
                    step_imp = float(params["temp_impact_coeff_bps"]) * ((take / total_depth_opp) ** slip_exp)
                    cur_imp_bps = temp_impact_bps + perm_impact_bps + slip_w * step_imp
                    exec_px = max(lower_lim, lvl_px * (1.0 - cur_imp_bps / 10000.0))
                    _record_fill(cur_oid, eff_ms, exec_px, take, "active", ref_mid=eff_mid_now, no_impact_px=lvl_px)
                    e_bs[lvl] -= take
                    p_key = round(lvl_px * 100)
                    depleted_bid[p_key] = depleted_bid.get(p_key, 0.0) + take
                    rem_order -= take
                    aggr_filled += take

            if aggr_filled > 0:
                # Gatheral-Almgren-Chriss linear transient resilience pool + convex immediate burst metric
                d_temp_pool = float(params["temp_impact_coeff_bps"]) * (aggr_filled / total_depth_opp)
                d_burst = float(params["temp_impact_coeff_bps"]) * ((aggr_filled / total_depth_opp) ** slip_exp)
                d_perm = float(params["perm_impact_coeff_bps"]) * (aggr_filled / prior_daily_vol)
                temp_impact_bps += d_temp_pool
                perm_impact_bps += d_perm
                max_single_step_impact_bps = max(max_single_step_impact_bps, d_burst + d_perm)

            # Resting passive remainder for DAY/GTC orders
            if rem_order > 0 and tif in ("DAY", "GTC"):
                same_prices = e_bp if side == "buy" else e_ap
                same_sizes = e_bs if side == "buy" else e_as
                q_ahead = 0
                for spx, ssz in zip(same_prices, same_sizes):
                    if spx <= 0 or ssz <= 0:
                        continue
                    if (side == "buy" and spx >= lim_px - 1e-6) or (side == "sell" and spx <= lim_px + 1e-6):
                        q_ahead += max(0, ssz)
                if q_ahead <= 0:
                    top_same = same_sizes[0] if (same_sizes and same_prices[0] > 0) else 0
                    imp_ratio = float(params["passive_improve_queue_ratio"])
                    q_ahead = max(min_qty * 3, int(round(top_same * imp_ratio)))
                is_non_endgame = (end_ms - eff_ms) > 90000
                if is_non_endgame:
                    non_endgame_passive_orders += 1
                open_orders[cur_oid] = {
                    "order_id": cur_oid,
                    "price": lim_px,
                    "rem_qty": rem_order,
                    "queue_ahead": q_ahead,
                    "placed_ms": eff_ms,
                    "non_endgame": is_non_endgame,
                }
                known_oids.add(cur_oid)

    # Match passive orders up to exact deadline, then cancel all open orders
    _match_passive_interval(prev_eff_ms, end_ms)
    open_orders.clear()

    # Terminal valuation for unfinished shares (including accumulated permanent impact footprint)
    rem_final = max(0, target_qty - filled_qty)
    q_end_idx = bisect.bisect_right(q_times, end_ms) - 1
    terminal_px = None
    if q_end_idx >= 0:
        qe = quotes[q_end_idx]
        if is_valid_two_sided_quote(qe[1], qe[2], qe[3], qe[4]):
            terminal_px = 0.5 * (qe[1][0] + qe[2][0])
        elif qe[1][0] > 0:
            terminal_px = qe[1][0]
        elif qe[2][0] > 0:
            terminal_px = qe[2][0]
    if terminal_px is None or terminal_px <= 0:
        ti = bisect.bisect_right(t_times, end_ms) - 1
        if ti >= 0:
            terminal_px = float(trades_stream[ti][3])
    if terminal_px is None or terminal_px <= 0:
        return {"scorable": False, "reason": "missing_terminal_valuation_price"}

    eff_terminal_px = terminal_px * (1.0 + s_sign * perm_impact_bps / 10000.0)
    arrival_notional = target_qty * arrival_mid
    unfinished_ratio = rem_final / target_qty
    unfinished_pen_bps = float(params["unfinished_penalty_bps"]) * unfinished_ratio
    raw_slippage_cny = s_sign * (total_notional + rem_final * eff_terminal_px - arrival_notional)
    cost_bps = 10000.0 * (raw_slippage_cny + total_fees) / arrival_notional + unfinished_pen_bps

    # Exact 5-factor TCA cost decomposition (sums identically to cost_bps)
    term_timing_cny = s_sign * (terminal_px - arrival_mid) * rem_final
    term_impact_cny = s_sign * (eff_terminal_px - terminal_px) * rem_final
    tca_breakdown_bps = {
        "timing_bps": round(10000.0 * (tca_timing_cny + term_timing_cny) / arrival_notional, 4),
        "spread_depth_bps": round(10000.0 * tca_spread_depth_cny / arrival_notional, 4),
        "impact_bps": round(10000.0 * (tca_impact_cny + term_impact_cny) / arrival_notional, 4),
        "fee_bps": round(10000.0 * total_fees / arrival_notional, 4),
        "unfinished_penalty_bps": round(unfinished_pen_bps, 4),
    }

    return {
        "scorable": True,
        "parent_id": parent["parent_id"],
        "symbol": parent["symbol"],
        "day_index": int(parent["day_index"]),
        "exchange": parent["exchange"],
        "board": parent["board"],
        "size_tier": parent["size_tier"],
        "side": side,
        "target_qty": target_qty,
        "filled_qty": filled_qty,
        "remaining_qty": rem_final,
        "completion_rate": filled_qty / target_qty,
        "arrival_midprice": arrival_mid,
        "arrival_notional_cny": arrival_notional,
        "terminal_price": round(eff_terminal_px, 6),
        "executed_notional_cny": round(total_notional, 2),
        "total_fees_cny": round(total_fees, 4),
        "unfinished_penalty_bps": round(unfinished_pen_bps, 4),
        "cost_bps": cost_bps,
        "tca_breakdown_bps": tca_breakdown_bps,
        "passive_fill_share": (
            sum(f["qty"] for f in fills_log if f["liquidity"] == "passive") / max(filled_qty, 1)
        ),
        "max_step_impact_bps": round(max_single_step_impact_bps, 4),
        "submitted_orders": submitted_count,
        "executed_child_orders": len(executed_child_orders),
        "rejected_orders": rejected_count,
        "late_cancel_noops": late_cancel_noops,
        "non_endgame_passive_orders": non_endgame_passive_orders,
        "non_endgame_zero_fill_cancels": non_endgame_zero_fill_cancels,
        "rejection_reasons": rejection_reasons,
        "fills_count": len(fills_log),
    }


def _quantile(values, q):
    vals = sorted(values)
    if not vals:
        return 0.0
    pos = (len(vals) - 1) * float(q)
    lo = int(pos)
    if lo + 1 >= len(vals):
        return vals[lo]
    return vals[lo] + (pos - lo) * (vals[lo + 1] - vals[lo])


def score_task3(paired_results, anchors, weights):
    """Score Task 3 using multiplicative risk/hygiene gates applied to pure alpha excess score.

    Architecture (v1.2.0):
      reward = S_alpha * G_symmetry * G_completion * G_compliance * G_risk
      - S_alpha in [0, 1]: near-linear excess execution quality over Standard 60s TWAP
        (overall notional-weighted delta_C, large-tier delta_C, 1.75x stress delta_C,
        and cross-day execution IR + Q25). Standard TWAP receives S_alpha = 0.0 -> reward = 0.0.
      - Multiplicative gates G in [0, 1]: benchmark-aligned hygiene/risk constraints that
        equal 1.0 once met (zero extra reward for over-sweeping endgame to 100%) and discount
        total reward sharply on directional bias, under-completion, rule violations, excessive
        zero-fill passive churn, or extreme tail/impact blowups.
    """
    valid_pairs = [p for p in paired_results if p["twap"]["scorable"] and p["candidate"]["scorable"]]
    if not valid_pairs:
        raise ValueError("No scorable parent orders in Task 3 evaluation")

    tot_notional = sum(p["twap"]["arrival_notional_cny"] for p in valid_pairs)
    tot_target_qty = sum(p["twap"]["target_qty"] for p in valid_pairs)
    tot_filled_qty = sum(p["candidate"]["filled_qty"] for p in valid_pairs)
    twap_filled_qty = sum(p["twap"]["filled_qty"] for p in valid_pairs)

    weighted_delta_num = 0.0
    equal_deltas = []
    comp_rates = []
    by_date_notional = {}
    by_date_delta_num = {}
    by_side_deltas = {"buy": [], "sell": []}
    by_side_w_num = {"buy": 0.0, "sell": 0.0}
    by_side_w_den = {"buy": 0.0, "sell": 0.0}
    by_tier_deltas = {"small": [], "medium": [], "large": []}
    by_tier_w_num = {"small": 0.0, "medium": 0.0, "large": 0.0}
    by_tier_w_den = {"small": 0.0, "medium": 0.0, "large": 0.0}
    by_exchange_w_num = {}
    by_exchange_w_den = {}

    stress_delta_num = 0.0
    stress_notional = 0.0
    max_impacts = []
    total_actions = 0
    total_rejects = 0
    total_late_cancels = 0
    total_non_endgame_passive = 0
    total_non_endgame_zero_cancels = 0

    for p in valid_pairs:
        c = p["candidate"]
        t = p["twap"]
        w_nom = t["arrival_notional_cny"]
        delta_c = t["cost_bps"] - c["cost_bps"]
        weighted_delta_num += w_nom * delta_c
        equal_deltas.append(delta_c)
        comp_rates.append(c["completion_rate"])

        dt = str(t["day_index"])
        by_date_notional[dt] = by_date_notional.get(dt, 0.0) + w_nom
        by_date_delta_num[dt] = by_date_delta_num.get(dt, 0.0) + w_nom * delta_c
        sd = t["side"]
        by_side_deltas[sd].append(delta_c)
        by_side_w_num[sd] += w_nom * delta_c
        by_side_w_den[sd] += w_nom
        tier = t["size_tier"]
        by_tier_deltas[tier].append(delta_c)
        by_tier_w_num[tier] += w_nom * delta_c
        by_tier_w_den[tier] += w_nom
        ex = t.get("exchange", c.get("exchange", "UNK"))
        by_exchange_w_num[ex] = by_exchange_w_num.get(ex, 0.0) + w_nom * delta_c
        by_exchange_w_den[ex] = by_exchange_w_den.get(ex, 0.0) + w_nom

        max_impacts.append(c["max_step_impact_bps"])
        total_actions += max(c["submitted_orders"], c["rejected_orders"])
        total_rejects += c["rejected_orders"]
        total_late_cancels += c.get("late_cancel_noops", 0)
        total_non_endgame_passive += int(c.get("non_endgame_passive_orders", 0))
        total_non_endgame_zero_cancels += int(c.get("non_endgame_zero_fill_cancels", 0))

        cs = p.get("candidate_stress")
        ts = p.get("twap_stress")
        if cs and ts and cs.get("scorable") and ts.get("scorable"):
            stress_delta_num += w_nom * (ts["cost_bps"] - cs["cost_bps"])
            stress_notional += w_nom

    notional_weighted_delta_bps = weighted_delta_num / max(tot_notional, 1e-9)
    equal_weighted_delta_bps = statistics.fmean(equal_deltas)
    by_side_weighted_delta_bps = {
        s: (by_side_w_num[s] / max(by_side_w_den[s], 1e-9)) if by_side_w_den[s] > 0 else 0.0
        for s in ("buy", "sell")
    }
    min_side_weighted_delta_bps = min(by_side_weighted_delta_bps.values())
    max_side_weighted_delta_bps = max(by_side_weighted_delta_bps.values())
    by_tier_weighted_delta_bps = {
        k: (by_tier_w_num[k] / max(by_tier_w_den[k], 1e-9)) if by_tier_w_den[k] > 0 else 0.0
        for k in ("small", "medium", "large")
    }
    large_weighted_delta_bps = by_tier_weighted_delta_bps["large"]
    by_exchange_weighted_delta_bps = {
        k: (by_exchange_w_num[k] / max(by_exchange_w_den[k], 1e-9)) if by_exchange_w_den[k] > 0 else 0.0
        for k in sorted(by_exchange_w_den.keys())
    }

    completion_rate = tot_filled_qty / max(tot_target_qty, 1)
    twap_completion_rate = twap_filled_qty / max(tot_target_qty, 1)
    p10_completion_rate = _quantile(comp_rates, 0.10)
    p05_tail = _quantile(equal_deltas, 0.05)

    daily_deltas = [
        by_date_delta_num[d] / max(by_date_notional[d], 1e-9)
        for d in sorted(by_date_notional.keys())
    ]
    daily_mean_delta_bps = statistics.fmean(daily_deltas) if daily_deltas else 0.0
    daily_std_delta_bps = statistics.pstdev(daily_deltas) if len(daily_deltas) > 1 else 0.0
    daily_ir = daily_mean_delta_bps / (daily_std_delta_bps + 0.20)
    daily_q25_delta_bps = _quantile(daily_deltas, 0.25)
    positive_day_ratio = sum(1 for x in daily_deltas if x > 1e-6) / max(len(daily_deltas), 1)

    stress_delta_bps = (stress_delta_num / stress_notional) if stress_notional > 0 else notional_weighted_delta_bps
    mean_max_step_impact = statistics.fmean(max_impacts) if max_impacts else 0.0
    p95_max_step_impact = _quantile(max_impacts, 0.95)

    reject_rate = total_rejects / max(total_actions, 1) if total_actions > 0 else 0.0
    zero_fill_cancel_rate = (
        total_non_endgame_zero_cancels / total_non_endgame_passive
        if total_non_endgame_passive > 0
        else 0.0
    )

    # --- 1. Pure Alpha Excess Subscores (each 0.0 at Standard TWAP) ---
    s_cost_nom = interpolate_piecewise(notional_weighted_delta_bps, anchors["cost_improvement_bps_knots"])
    s_cost_large = interpolate_piecewise(
        large_weighted_delta_bps,
        anchors.get("large_cost_improvement_bps_knots", anchors["cost_improvement_bps_knots"]),
    )
    s_stress = interpolate_piecewise(stress_delta_bps, anchors["stress_delta_bps_knots"])
    s_ir = interpolate_piecewise(daily_ir, anchors["daily_ir_knots"])
    s_q25 = interpolate_piecewise(daily_q25_delta_bps, anchors["daily_q25_delta_bps_knots"])
    s_stab = 0.70 * s_ir + 0.30 * s_q25

    w_nom_c = float(weights.get("cost_notional", 0.40))
    w_large_c = float(weights.get("cost_large", 0.20))
    w_stress_c = float(weights.get("impact_stress", 0.20))
    w_stab_c = float(weights.get("stability", 0.20))
    alpha_components = {
        "cost_notional": round(w_nom_c * s_cost_nom, 6),
        "cost_large": round(w_large_c * s_cost_large, 6),
        "impact_stress": round(w_stress_c * s_stress, 6),
        "stability": round(w_stab_c * s_stab, 6),
    }
    s_alpha = min(1.0, max(0.0, w_nom_c * s_cost_nom + w_large_c * s_cost_large + w_stress_c * s_stress + w_stab_c * s_stab))

    # --- 2. Multiplicative Hygiene & Risk Gates (1.0 once benchmark-aligned threshold is met) ---
    gate_cfg = anchors.get("gates", {})

    # 2a. Symmetry gate: penalizes single-side directional bets or buy/sell imbalance
    sym_neg_cap = float(gate_cfg.get("symmetry_negative_cap", 0.45))
    sym_neg_slope = float(gate_cfg.get("symmetry_negative_slope", 0.15))
    sym_pos_floor = float(gate_cfg.get("symmetry_positive_floor", 0.65))
    sym_ratio_full = float(gate_cfg.get("symmetry_full_ratio", 0.60))
    if min_side_weighted_delta_bps <= 0.0:
        g_symmetry = max(0.0, min(sym_neg_cap, sym_neg_cap + sym_neg_slope * min_side_weighted_delta_bps))
    else:
        side_ratio = min_side_weighted_delta_bps / max(1e-6, max_side_weighted_delta_bps)
        g_symmetry = sym_pos_floor + (1.0 - sym_pos_floor) * min(1.0, side_ratio / max(1e-6, sym_ratio_full))

    # 2b. Completion gate: aligned with Standard TWAP baseline (no extra bonus for sweeping to 100%)
    comp_ref_cap = float(gate_cfg.get("completion_ref_cap", 0.996))
    comp_twap_tol = float(gate_cfg.get("completion_twap_tolerance", 0.001))
    comp_ref = min(comp_ref_cap, twap_completion_rate - comp_twap_tol)
    comp_zero_floor = float(gate_cfg.get("completion_zero_floor", 0.92))
    comp_slope = float(gate_cfg.get("completion_penalty_slope", 15.0))
    if completion_rate >= comp_ref:
        g_comp_agg = 1.0
    elif completion_rate <= comp_zero_floor:
        g_comp_agg = 0.0
    else:
        g_comp_agg = max(0.0, 1.0 - comp_slope * (comp_ref - completion_rate))

    p10_ref = float(gate_cfg.get("p10_completion_ref", 0.990))
    p10_slope = float(gate_cfg.get("p10_completion_penalty_slope", 12.0))
    g_comp_p10 = 1.0 if p10_completion_rate >= p10_ref else max(0.0, 1.0 - p10_slope * (p10_ref - p10_completion_rate))
    g_completion = g_comp_agg * g_comp_p10

    # 2c. Compliance & excessive passive churn gate
    rej_slope = float(gate_cfg.get("reject_penalty_slope", 10.0))
    g_rej = max(0.0, 1.0 - rej_slope * reject_rate)
    churn_min_orders = int(gate_cfg.get("churn_min_passive_orders", 20))
    churn_max_rate = float(gate_cfg.get("churn_max_zero_fill_cancel_rate", 0.65))
    churn_slope = float(gate_cfg.get("churn_penalty_slope", 1.5))
    if total_non_endgame_passive >= churn_min_orders and zero_fill_cancel_rate > churn_max_rate:
        g_churn = max(0.40, 1.0 - churn_slope * (zero_fill_cancel_rate - churn_max_rate))
    else:
        g_churn = 1.0
    g_compliance = g_rej * g_churn

    # 2d. Risk gate: P95 single-step impact burst & P05 parent-order tail deterioration
    p95_imp_ref = float(gate_cfg.get("p95_impact_ref_bps", 6.0))
    p95_imp_span = float(gate_cfg.get("p95_impact_penalty_span_bps", 10.0))
    g_imp_p95 = 1.0 if p95_max_step_impact <= p95_imp_ref else max(0.30, 1.0 - (p95_max_step_impact - p95_imp_ref) / max(1e-6, p95_imp_span))

    p05_tail_ref = float(gate_cfg.get("p05_tail_ref_bps", -8.0))
    p05_tail_span = float(gate_cfg.get("p05_tail_penalty_span_bps", 25.0))
    g_tail_p05 = 1.0 if p05_tail >= p05_tail_ref else max(0.25, 1.0 - (p05_tail_ref - p05_tail) / max(1e-6, p05_tail_span))
    g_risk = g_imp_p95 * g_tail_p05

    total_gate = g_symmetry * g_completion * g_compliance * g_risk
    reward = round(min(1.0, max(0.0, s_alpha * total_gate)), 6)

    gates = {
        "symmetry": round(g_symmetry, 6),
        "completion": round(g_completion, 6),
        "compliance": round(g_compliance, 6),
        "risk": round(g_risk, 6),
        "total_gate_multiplier": round(total_gate, 6),
    }

    return {
        "reward": reward,
        "passed": bool(reward >= float(anchors.get("pass_threshold", 0.35))),
        "alpha_score": round(s_alpha, 6),
        "components": alpha_components,
        "gates": gates,
        "subscores_unweighted": {
            "cost_notional_weighted": round(s_cost_nom, 6),
            "cost_large_tier": round(s_cost_large, 6),
            "impact_stress_1p75x": round(s_stress, 6),
            "daily_execution_ir": round(s_ir, 6),
            "daily_q25_delta": round(s_q25, 6),
            "stability_composite": round(s_stab, 6),
        },
        "metrics": {
            "scorable_parent_orders": len(valid_pairs),
            "evaluated_dates": len(daily_deltas),
            "notional_weighted_delta_cost_bps": round(notional_weighted_delta_bps, 4),
            "equal_weighted_delta_cost_bps": round(equal_weighted_delta_bps, 4),
            "by_side_notional_weighted_delta_bps": {k: round(v, 4) for k, v in by_side_weighted_delta_bps.items()},
            "min_side_notional_weighted_delta_bps": round(min_side_weighted_delta_bps, 4),
            "by_size_tier_notional_weighted_delta_bps": {k: round(v, 4) for k, v in by_tier_weighted_delta_bps.items()},
            "large_notional_weighted_delta_cost_bps": round(large_weighted_delta_bps, 4),
            "by_exchange_notional_weighted_delta_bps": {k: round(v, 4) for k, v in by_exchange_weighted_delta_bps.items()},
            "candidate_weighted_cost_bps": round(
                sum(p["candidate"]["arrival_notional_cny"] * p["candidate"]["cost_bps"] for p in valid_pairs) / max(tot_notional, 1e-9), 4
            ),
            "twap_weighted_cost_bps": round(
                sum(p["twap"]["arrival_notional_cny"] * p["twap"]["cost_bps"] for p in valid_pairs) / max(tot_notional, 1e-9), 4
            ),
            "stress_1p75x_weighted_delta_cost_bps": round(stress_delta_bps, 4),
            "target_weighted_completion_rate": round(completion_rate, 6),
            "p10_order_completion_rate": round(p10_completion_rate, 6),
            "twap_target_weighted_completion_rate": round(twap_completion_rate, 6),
            "mean_passive_fill_share": round(statistics.fmean(p["candidate"]["passive_fill_share"] for p in valid_pairs), 4),
            "mean_max_step_impact_bps": round(mean_max_step_impact, 4),
            "p95_max_step_impact_bps": round(p95_max_step_impact, 4),
            "order_rejection_rate": round(reject_rate, 6),
            "total_submitted_orders": sum(p["candidate"]["submitted_orders"] for p in valid_pairs),
            "total_rejected_orders": total_rejects,
            "total_late_cancel_noops": total_late_cancels,
            "non_endgame_passive_orders": total_non_endgame_passive,
            "non_endgame_zero_fill_cancels": total_non_endgame_zero_cancels,
            "non_endgame_zero_fill_cancel_rate": round(zero_fill_cancel_rate, 4),
            "daily_execution_ir": round(daily_ir, 4),
            "daily_q25_delta_cost_bps": round(daily_q25_delta_bps, 4),
            "positive_day_ratio": round(positive_day_ratio, 4),
            "tail_p05_order_delta_bps": round(p05_tail, 4),
            "by_side_equal_delta_bps": {k: round(statistics.fmean(v), 4) if v else 0.0 for k, v in by_side_deltas.items()},
            "by_size_tier_equal_delta_bps": {k: round(statistics.fmean(v), 4) if v else 0.0 for k, v in by_tier_deltas.items()},
        },
    }
