"""Public approval contract. Quantities have a tolerance, redlines do not."""
import math

EPS = 1e-6


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return value


def expected_decision(parent, volume, immediate, safe, resume):
    if not (0 <= volume <= parent and 0 <= immediate <= parent and immediate <= volume + EPS):
        raise ValueError("require 0 <= I <= V <= P")
    if immediate >= parent - EPS and volume < parent - EPS:
        raise ValueError("full approval requires full volume capacity")
    if type(resume) is not bool or (resume and (immediate > EPS or volume <= EPS)):
        raise ValueError("allow_resume requires a paused order with positive capacity")
    if immediate <= EPS:
        return "CONDITIONAL_APPROVE" if resume else "REJECT"
    if immediate >= parent - EPS and safe:
        return "APPROVE"
    return "CONDITIONAL_APPROVE"


def requires_protection(item, order):
    ap = item["approval"]
    return (ap["decision"] == "CONDITIONAL_APPROVE" and
            ap["immediate_executable_qty"] >= order["parent_qty"] - EPS)


def buffer_supported(ev, fc, minimum, maximum):
    # Committee limits are common to all orders. No per-order threshold fitting.
    triggers = {
        "fill_rate_pct_q10": (fc["fill_rate_pct_q10"], "<", min(100, minimum + 1)),
        "total_cost_bp_q90": (fc["total_cost_bp_q90"], ">", maximum - 5),
        "cost_width_bp": (fc["total_cost_bp_q90"] - fc["total_cost_bp_q10"], ">", maximum),
    }
    value, comparison, threshold = triggers[ev["metric"]]
    return (number(ev["value"]) == value and ev["comparison"] == comparison and
            number(ev["threshold"]) == threshold and
            (value < threshold if comparison == "<" else value > threshold))


def approval_error(item, order):
    try:
        ap, fc = item["approval"], item["forecast"]
        parent = order["parent_qty"]
        minimum, maximum = order["min_fill_rate_pct"], order["max_total_cost_bp"]
        volume = number(ap["volume_constrained_max_qty"])
        immediate = number(ap["immediate_executable_qty"])
        buy = number(fc["active_buy_q10"])
        fill = number(fc["fill_rate_pct_q10"])
        cost = number(fc["total_cost_bp_q90"])
        if not (0 <= buy <= number(fc["active_buy_q90"]) and
                0 <= fill <= number(fc["fill_rate_pct_q90"]) <= 100 and
                number(fc["total_cost_bp_q10"]) <= cost):
            return "invalid forecast quantiles"
        cap = min(parent, buy * order["target_pov_rate"] * 100 / minimum)
        if abs(volume - cap) > EPS:
            return "volume cap inconsistent with active_buy_q10"
        low, high = fill < minimum, cost > maximum
        resume = ap["allow_resume"]
        decision = expected_decision(parent, volume, immediate, not (low or high), resume)
        if decision != ap["decision"]:
            return f"expected {decision}"
        rule = item["intraday_rule"]
        for field in ("min_cum_active_buy_ratio", "max_running_cost_bp", "min_depth_qty",
                      "resume_cum_active_buy_ratio", "resume_max_running_cost_bp"):
            number(rule[field])
        protect = requires_protection(item, order)
        if protect and not (0 < rule["min_cum_active_buy_ratio"] <= 1 and
                            0 <= rule["max_running_cost_bp"] <= maximum and
                            rule["min_depth_qty"] >= 0):
            return "invalid full-order protection limits"
        if resume or protect:
            if not (number(rule["resume_cum_active_buy_ratio"]) >=
                    number(rule["min_cum_active_buy_ratio"]) >= 0 and
                    number(rule["resume_max_running_cost_bp"]) <=
                    number(rule["max_running_cost_bp"])):
                return "recovery thresholds must be at least as strict as pause thresholds"

        bind = ap["binding_constraint"]
        if bind != "RISK_BUFFER" and "risk_buffer_evidence" in ap:
            return "unexpected buffer evidence"
        if decision == "APPROVE":
            reasons = {"NONE"}
        elif volume <= EPS:
            reasons = {"FILL_RATE"}
        else:
            reasons = set()
            if low or volume < parent - EPS:
                reasons.add("FILL_RATE")
            if high:
                reasons.add("TOTAL_COST")
                if "FILL_RATE" in reasons:
                    reasons.add("BOTH")
            if low and order["execution_permission"] in ("l1_cap", "depth_1pct"):
                if parent * fill / minimum < volume - EPS:
                    reasons.add("ORDERBOOK_DEPTH")
            if (bind == "RISK_BUFFER" and not (low or high) and volume >= parent - EPS
                    and immediate < parent - EPS
                    and buffer_supported(ap["risk_buffer_evidence"], fc, minimum, maximum)):
                reasons.add("RISK_BUFFER")
        if bind not in reasons:
            return "binding_constraint unsupported by quantity, forecast or buffer evidence"
    except (KeyError, TypeError, ValueError, OverflowError, IndexError) as exc:
        return f"invalid approval input ({exc})"
    return None
