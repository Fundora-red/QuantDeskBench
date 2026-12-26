#!/usr/bin/env python3
"""Sandboxed causal intraday pipe worker (v1.0.0).
Runs inside chroot + UID 10001 + seccomp with zero access to future truth files.
Reads JSON-line bucket queries from stdin and emits JSON-line
{"action": "CONTINUE"|"PAUSE"|"RESUME", "pov_multiplier": float, "hook_error": str|null} to stdout.
Never silently masks runtime exceptions in decide_intraday_bucket().
"""
from __future__ import annotations
import importlib.util
import json
import math
import sys


def clamp_mult(val, default: float = 1.0) -> float:
    try:
        x = float(val)
        if not math.isfinite(x):
            return default
        return max(0.0, min(2.5, x))
    except Exception:
        return default


def eval_declarative_rule(rule: dict, order_cfg: dict, st: dict) -> tuple[str, float]:
    b_idx = int(st["bucket_idx"])
    b_count = int(st.get("bucket_count", 10))
    target_qty = float(st["target_parent_qty"])
    pov = float(order_cfg["target_pov_rate"])
    min_fill_pct = float(order_cfg.get("min_fill_rate_pct", 95.0))
    fee_bp = float(order_cfg.get("fee_bp", 4.0))
    was_paused = bool(st.get("paused", False))

    if target_qty <= 1e-9 or not st.get("quote_valid", False):
        return "PAUSE", 0.0

    arr_mid = float(st["arrival_mid"])
    cur_mid = float(st["current_mid"])
    cap_qty = float(st["available_cap_qty"])
    cum_act = float(st["cum_active_buy_qty"])
    rem_qty = float(st["remaining_qty"])
    slip_so_far = float(st["running_slippage_usd"])
    fee_so_far = float(st["running_fee_usd"])

    denom = target_qty * arr_mid
    est_cost_bp = (slip_so_far + fee_so_far + rem_qty * (cur_mid - arr_mid)) / denom * 10000.0 + (rem_qty / target_qty) * fee_bp
    req_tot_act = (min_fill_pct / 100.0) * target_qty / max(1e-6, pov)
    pace_ratio = cum_act / max(1.0, req_tot_act * (b_idx / b_count))

    min_pace = float(rule.get("min_cum_active_buy_ratio", 0.0))
    max_cost = float(rule.get("max_running_cost_bp", 999.0))
    min_depth = float(rule.get("min_depth_qty", 0.0))
    res_pace = float(rule.get("resume_cum_active_buy_ratio", min_pace))
    res_cost = float(rule.get("resume_max_running_cost_bp", max_cost))

    if cap_qty < min_depth or est_cost_bp > max_cost:
        return "PAUSE", 0.0
    if b_idx >= 3 and pace_ratio < min_pace and est_cost_bp > fee_bp + 5.0:
        return "PAUSE", 0.0

    if was_paused:
        if pace_ratio >= res_pace and est_cost_bp <= res_cost and cap_qty >= min_depth:
            return "RESUME", 1.0
        return "PAUSE", 0.0
    return "CONTINUE", 1.0


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(2)
    engine_file = sys.argv[1]
    spec = importlib.util.spec_from_file_location("candidate_engine", engine_file)
    mod = importlib.util.module_from_spec(spec) if spec else None
    hook = None
    import_error = None
    if spec and spec.loader and mod:
        try:
            spec.loader.exec_module(mod)
            if callable(getattr(mod, "decide_intraday_bucket", None)):
                hook = mod.decide_intraday_bucket
        except Exception as e:
            import_error = f"import_error:{type(e).__name__}:{e}"
            hook = None

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        order_cfg = req["order_cfg"]
        st = req["visible_state"]
        decl_rule = req.get("intraday_rule") or {}
        action = "CONTINUE"
        pov_mult = 1.0
        hook_error = import_error
        used_hook = False

        if import_error is not None:
            action, pov_mult = "PAUSE", 0.0
        elif hook is not None:
            used_hook = True
            try:
                res = hook(order_cfg, st)
                if isinstance(res, dict) and res.get("action") in ("CONTINUE", "PAUSE", "RESUME"):
                    action = str(res["action"])
                    if action == "PAUSE":
                        pov_mult = 0.0
                    else:
                        raw_m = res.get("pov_multiplier", 1.0)
                        if isinstance(raw_m, bool) or not isinstance(raw_m, (int, float)) or not math.isfinite(float(raw_m)):
                            hook_error = f"invalid_pov_multiplier:{raw_m!r}"
                            action, pov_mult = "PAUSE", 0.0
                        else:
                            pov_mult = clamp_mult(raw_m, 1.0)
                elif isinstance(res, str) and res in ("CONTINUE", "PAUSE", "RESUME"):
                    action = res
                    pov_mult = 0.0 if action == "PAUSE" else 1.0
                else:
                    hook_error = f"invalid_hook_return:{type(res).__name__}"
                    action, pov_mult = "PAUSE", 0.0
            except Exception as e:
                hook_error = f"hook_exception:{type(e).__name__}:{e}"
                action, pov_mult = "PAUSE", 0.0
        else:
            action, pov_mult = eval_declarative_rule(decl_rule, order_cfg, st)

        out = {
            "action": action,
            "pov_multiplier": round(pov_mult, 6),
            "used_hook": used_hook,
            "hook_error": hook_error,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
