"""One cost and scoring policy for development and formal replay."""

import math
import statistics

from portfolio import EvaluationInvalid

VERSION = "2.0.1-pilot"
COMMISSION = 0.00025
SLIPPAGE = 0.00020
PERFORMANCE_WEIGHT = 0.8
RISK_WEIGHT = 0.2
ANNUALIZATION = 242
VOL_FLOOR = 0.0001
IR_LIMIT = 20.0
# Frozen pilot calibration under disclosed opening_limits_daily_trade_proxy execution:
# H(S) = 1 / (1 + 4^(1.9 - S)) => S = 0.9 -> 0.20, S = 1.9 -> 0.50, S = 2.9 -> 0.80.
SLOPE = math.log(4)
CENTER = 1.9
DRAW_DOWN_REF = 0.10


STAMP_TAX = 0.0005


def fee_rates(date):
    return COMMISSION + SLIPPAGE, COMMISSION + SLIPPAGE + STAMP_TAX


def summarize(days):
    active = [day["excess_return"] for day in days]
    if len(active) < 2 or not all(map(math.isfinite, active)):
        raise EvaluationInvalid("information ratio needs at least two finite daily returns")
    mean = statistics.mean(active)
    volatility = statistics.stdev(active)
    ir = math.sqrt(ANNUALIZATION) * mean / max(volatility, VOL_FLOOR)
    ir = min(IR_LIMIT, max(-IR_LIMIT, ir))
    nav = peak = 1.0
    drawdown = 0.0
    for day in days:
        nav *= (1 + day["portfolio_return"]) / (1 + day["benchmark_return"])
        peak = max(peak, nav)
        drawdown = max(drawdown, 1 - nav / peak)
    performance = 1 / (1 + math.exp(-SLOPE * (ir - CENTER)))
    risk = max(0.0, 1 - drawdown / DRAW_DOWN_REF)
    components = {
        "performance": PERFORMANCE_WEIGHT * performance,
        "risk_adjustment": RISK_WEIGHT * performance * risk,
    }
    metrics = {
        "annualization_days": ANNUALIZATION,
        "relative_sharpe": ir,
        "net_information_ratio": ir,
        "active_volatility": volatility,
        "mean_daily_excess_return": mean,
        "mean_daily_gross_excess_return": statistics.mean(day["gross_excess_return"] for day in days),
        "relative_nav": nav,
        "relative_max_drawdown": drawdown,
        "H": performance,
        "D": risk,
        "d_ref": DRAW_DOWN_REF,
        "average_turnover": statistics.mean(day["turnover"] for day in days),
        "total_cost": sum(day["cost"] for day in days),
        "total_buy": sum(day["buy_amount"] for day in days),
        "total_sell": sum(day["sell_amount"] for day in days),
        "days_above_base_turnover_limit": sum(day["limit"] not in (None, 0.15) for day in days),
    }
    return {"score": sum(components.values()), "metrics": metrics, "components": components}
