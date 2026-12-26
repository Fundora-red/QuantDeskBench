"""Reference Policy for Task 3: Symmetric Microstructure-Drift, Spread & Impact-Aware Execution.

Pure Python standard library implementation for strict chroot+seccomp sandbox execution:
  1. Aligns baseline schedule center to 60s TWAP (+20s lead) with a disciplined symmetric progress
     corridor (+/-7.5%) to curb tail risk on strongly directional stocks while keeping buy/sell
     improvements balanced.
  2. Drives execution timing purely from causal, symmetric signals:
       - Exchange-specific 6-feature ridge drift forecast (20s-80s horizon) trained on public data
       - Relative bid-ask spread tightening vs. rolling spread EMA
       - Internal transient impact pool decay (45s tau)
  3. Batches sub-economic slices around the 1.50 CNY minimum commission break-even (~9,500 CNY)
     and sizes IOC orders against top-of-book & 10-level depth to curb convex slippage, using
     properly rounded executable limit collars to guarantee high completion and 0 rejections.
"""
import json
import math
from pathlib import Path


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _round_exec_tick(px, side, lo_lim, hi_lim):
    """Round outward to ensure the executable limit price crosses the intended book level."""
    px = _clamp(px, lo_lim, hi_lim)
    if side == "buy":
        px = math.ceil(px * 100.0 - 1e-9) / 100.0
    else:
        px = math.floor(px * 100.0 + 1e-9) / 100.0
    return round(_clamp(px, lo_lim, hi_lim), 2)


def _round_legal_qty(want, rem_uncommitted, side, min_q, step_q, allow_odd_sell, avail_cash, px):
    if side == "buy" and px > 0.0:
        max_buy = int(max(0.0, avail_cash - 1.55) / (px * 1.00025))
        want = min(int(want), max_buy)
    qty = min(int(want), int(rem_uncommitted))
    if qty <= 0:
        return 0
    if side == "sell" and allow_odd_sell and rem_uncommitted < min_q:
        return rem_uncommitted if qty == rem_uncommitted else 0
    if side == "sell" and allow_odd_sell and qty == rem_uncommitted:
        return rem_uncommitted
    if qty < min_q:
        return 0
    if step_q > 1:
        qty = min_q + ((qty - min_q) // step_q) * step_q
    return qty if qty >= min_q else 0


class Policy:
    def initialize(self, config):
        self.config = dict(config or {})
        art_dir = Path(self.config.get("artifact_dir") or Path(__file__).resolve().parent)
        w_path = art_dir / "weights.json"
        if not w_path.is_file():
            w_path = Path(__file__).resolve().parent / "weights.json"
        self.spec = json.loads(w_path.read_text(encoding="utf-8"))
        self.state = {}

    def on_step(self, observation):
        now = int(observation["ts_ms"])
        actions = []
        econ_cap_cny = 9500.0
        lead_ms = 20000
        band = 0.075
        endgame_ms = int(self.spec.get("endgame_ms", 90000))
        betas_map = self.spec.get("betas_bps", {})

        for p in observation["parents"]:
            start, end = int(p["start_ms"]), int(p["end_ms"])
            if not (start <= now < end):
                continue
            pid = p["parent_id"]
            side = p["side"]
            sign = 1.0 if side == "buy" else -1.0
            ex = p["exchange"]
            target = int(p["target_qty"])
            filled = int(p["filled_qty"])
            live = int(p["open_qty"])
            if filled >= target:
                continue

            min_q = int(p["min_order_qty"])
            step_q = int(p["quantity_step"])
            allow_odd = bool(p.get("allow_odd_lot_sell_clear", True))
            lo_lim, hi_lim = float(p["lower_price_limit"]), float(p["upper_price_limit"])
            avail_cash = float(p.get("available_cash", p.get("cash", 1e18)))
            avail_sell = int(p.get("available_sellable_qty", p.get("sellable_qty", target)))
            cap = int(p["available_participation_qty"])

            q = p.get("quotes") or {}
            bp = q.get("bid_prices") or []
            ap = q.get("ask_prices") or []
            bs = q.get("bid_sizes") or []
            as_ = q.get("ask_sizes") or []
            b1 = float(bp[0]) if (bp and bs and bs[0] > 0) else 0.0
            a1 = float(ap[0]) if (ap and as_ and as_[0] > 0) else 0.0
            if b1 <= 0.0 or a1 <= b1:
                continue
            mid = 0.5 * (b1 + a1)
            spread_bps = 10000.0 * (a1 - b1) / mid

            opp_sizes = as_ if side == "buy" else bs
            opp_tot = max(100.0, float(sum(opp_sizes)))
            opp_d1 = int(opp_sizes[0]) if opp_sizes else 0

            st = self.state.get(pid)
            if st is None or now == start:
                st = {
                    "drift_ema": 0.0,
                    "spread_ema": spread_bps,
                    "depth_ema": opp_tot,
                    "last_filled": filled,
                    "est_temp": 0.0,
                    "est_perm": 0.0,
                    "last_ts": now,
                }
                self.state[pid] = st
            else:
                dt_s = max(0.0, (now - st["last_ts"]) / 1000.0)
                dfill = max(0, filled - st["last_filled"])
                st["est_temp"] *= math.exp(-dt_s / 45.0)
                if dfill > 0:
                    st["est_temp"] += 14.0 * (dfill / max(100.0, st["depth_ema"]))
                    prior_v = max(1000.0, float(p.get("prior_daily_volume", 1e6)))
                    st["est_perm"] += 18.0 * (dfill / prior_v)
                st["last_filled"] = filled
                st["last_ts"] = now
                st["spread_ema"] = 0.15 * spread_bps + 0.85 * st["spread_ema"]
                st["depth_ema"] = 0.15 * opp_tot + 0.85 * st["depth_ema"]

            # 6-feature symmetric microstructure drift prediction (in bps)
            micro_bps = _clamp(10000.0 * ((b1 * as_[0] + a1 * bs[0]) / max(1.0, bs[0] + as_[0]) - mid) / mid, -15.0, 15.0)
            obi1 = (bs[0] - as_[0]) / max(1.0, bs[0] + as_[0])
            b3, a3 = sum(bs[:3]), sum(as_[:3])
            obi3 = (b3 - a3) / max(1.0, b3 + a3)
            b25, a25 = sum(bs[1:5]), sum(as_[1:5])
            obi_deep = (b25 - a25) / max(1.0, b25 + a25)
            mf = p.get("market_flow_10s") or {}
            tb, ts_v = float(mf.get("trade_buy_volume", 0)), float(mf.get("trade_sell_volume", 0))
            tfi = (tb - ts_v) / max(200.0, tb + ts_v)
            ob, os_v = float(mf.get("order_buy_volume", 0)), float(mf.get("order_sell_volume", 0))
            cb, cs_v = float(mf.get("cancel_buy_volume", 0)), float(mf.get("cancel_sell_volume", 0))
            ofi = ((ob - cb) - (os_v - cs_v)) / max(500.0, ob + cb + os_v + cs_v)

            w = betas_map.get(ex) or betas_map.get("SZ") or [0.2, 0.3, 0.2, 0.1, 0.8, 0.6]
            raw_drift = sum(wi * fi for wi, fi in zip(w, (micro_bps, obi1, obi3, obi_deep, tfi, ofi)))
            st["drift_ema"] = 0.75 * raw_drift + 0.25 * st["drift_ema"]

            adverse = _clamp(sign * st["drift_ema"], -15.0, 15.0)
            spread_adv = _clamp(st["spread_ema"] - spread_bps, -10.0, 10.0)
            score = 2.0 * adverse + 0.7 * spread_adv - 0.65 * st["est_temp"]

            window_ms = max(10000, end - start)
            time_left = end - now
            anchor = _clamp((now - start + lead_ms) / float(window_ms), 0.0, 1.0)
            progress = filled / float(max(1, target))

            uncommitted = min(max(0, target - filled - live), avail_sell if side == "sell" else target)
            if uncommitted <= 0 or cap <= 0:
                continue

            opp_px = a1 if side == "buy" else b1
            rem_total = target - filled

            # Endgame completion sweep
            if time_left <= endgame_ms:
                steps_left = max(1, (time_left + 9999) // 10000)
                if time_left <= 20000:
                    want = min(uncommitted, cap)
                    collar = 80.0
                else:
                    base_s = int(math.ceil(uncommitted / float(steps_left)))
                    mult = 1.35 if score > 0.5 else (0.65 if (score < -0.7 and time_left > 40000) else 1.0)
                    want = min(uncommitted, cap, max(min_q, int(round(base_s * mult))))
                    if time_left > 30000:
                        want = min(want, max(min_q * 2, int(0.28 * opp_tot)))
                    collar = 45.0 if time_left <= 40000 else 28.0
                lpx = _round_exec_tick(opp_px * (1.0 + sign * collar / 10000.0), side, lo_lim, hi_lim)
                qty = _round_legal_qty(want, uncommitted, side, min_q, step_q, allow_odd, avail_cash, lpx)
                if qty > 0:
                    actions.append({
                        "action": "place",
                        "parent_id": pid,
                        "side": side,
                        "qty": qty,
                        "limit_price": lpx,
                        "time_in_force": "IOC",
                    })
                continue

            # Regular window: symmetric corridor + economic batching + top-of-book depth cap
            lo_f = max(0.0, anchor - band)
            hi_f = min(0.98, anchor + band)
            des_f = _clamp(anchor + 0.05 * score, lo_f, hi_f)
            behind_lo = progress < lo_f
            def_des = int(round(des_f * target)) - filled
            def_lo = int(round(lo_f * target)) - filled

            econ_sh = max(min_q, int(round(min(econ_cap_cny, 0.09 * target * mid) / max(mid, 0.5))))
            if score > 1.5:
                econ_sh = max(min_q, int(round(econ_sh * 0.5)))

            if behind_lo and def_lo > 0:
                raw_want = max(def_lo, econ_sh if rem_total > econ_sh else rem_total)
            elif score >= 0.35 and def_des >= max(min_q, int(0.5 * econ_sh)):
                raw_want = def_des
            elif score >= 0.0 and def_des >= econ_sh:
                raw_want = def_des
            else:
                continue

            depth_cap = max(min_q, int((0.20 if score > 1.5 else 0.13) * opp_tot))
            if not behind_lo and opp_d1 >= min_q:
                depth_cap = min(depth_cap, opp_d1)
            want = min(uncommitted, cap, raw_want, depth_cap)
            if rem_total <= min(uncommitted, cap, depth_cap) and rem_total <= int(1.3 * econ_sh):
                want = rem_total

            pad = max(12.0, st["est_temp"] + st["est_perm"] + (10.0 if behind_lo else 6.0))
            lpx = _round_exec_tick(opp_px * (1.0 + sign * pad / 10000.0), side, lo_lim, hi_lim)
            qty = _round_legal_qty(want, uncommitted, side, min_q, step_q, allow_odd, avail_cash, lpx)
            if qty > 0:
                actions.append({
                    "action": "place",
                    "parent_id": pid,
                    "side": side,
                    "qty": qty,
                    "limit_price": lpx,
                    "time_in_force": "IOC",
                })

        return actions[:8]
