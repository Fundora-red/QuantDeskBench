# Adaptive order execution research notes for the official reference solution

## Current implementation

The supplied [model.py](model.py) differs from the original design documented below and submits immediate-or-cancel (`IOC`) orders only across both phases:

- **Regular phase:** Uses a `+20 s` schedule lead and a symmetric progress band of `±0.075` around the anchor, bounded by `0` and `0.98`. The regular phase estimates an economic order size using the smaller of CNY 9,500 and 9% of target shares times the current midprice. Actual child orders can exceed that amount. Its timing score combines the smoothed 6-feature drift forecast (signed by order side and clipped to `±15 bps`), spread narrowing relative to a rolling exponential moving average (EMA), and estimated temporary impact.
- **Final 90 seconds:** Handled separately (`endgame_ms = 90000`) by an `IOC`-only completion sweep that scales order sizes and limit collars as the deadline approaches.
- **Unused artifact fields:** Although `train.py` writes `anchor_lead_ms` (`30000`), `econ_break_even_cny` (`9200.0`), and `min_passive_spread_bps` to `weights.json`, `model.py` uses none of those three fields in its order-placement logic. Passive `DAY` orders in Section 3 belong to the original design only.

## Original design

### 1. Cost-efficient order sizing and execution schedule

The standard 60-second time-weighted average price (TWAP) benchmark targets equal quantities in 60-second slots. It checks whether an order is due at each slot start and every 10 seconds in the final minute, subject to outstanding commitments and trading limits. It ignores changes in order book depth and the A-share minimum commission of `1.50 CNY` per child order with any fill. At CNY 10,000 in executed notional, the 1.5 bps commission equals the CNY 1.50 minimum.

The proposed strategy used the same constant-rate schedule for buys and sells, shifting the target fill fraction (the anchor) forward by `+30 s` to align with TWAP slots. During the regular execution window, both sides used the same progress band, `[anchor - 0.15, anchor + 0.18]`. The proposed strategy batched small orders near the minimum-commission threshold and capped each step's aggressive order size using available depth across the ten opposite-side levels and the quantity at the best opposite quote, limiting immediate slippage and the buildup of temporary impact from sweeping deeper levels.

### 2. Causal microstructure model for midprice drift

Using only the Python standard library, `train.py` fits a separate ridge regression for each exchange (`SZ` and `SH`) using `6` features and L2 regularization. It trains only on valid days in the public training set. The training target is the mean change in midprice relative to the current midprice across the available valid quotes at 20, 40, 60, and 80 seconds ahead (requiring at least two horizons), expressed in basis points (bps) and clipped to `±60 bps`.

1. Microprice deviation from the midprice (bps)
2. Order book imbalance at the best bid and ask (`obi_l1`)
3. Order book imbalance across the top three levels (`obi_l1_3`)
4. Order book imbalance across levels L2–5 (`obi_l2_5`)
5. Aggressive trade flow imbalance over the past 10 seconds (`tfi_10s`)
6. Buy–sell order flow imbalance net of cancellations over the past 10 seconds (`ofi_10s`)

In the original design, inference multiplied the predicted drift by the sign of the parent order and formed the timing signal `alpha_bps` as a linear combination of this signed drift, spread narrowing relative to a rolling baseline, and the price deviation from a slow EMA. Buys and sells shared all parameters to balance execution gains across sides.

### 3. Conservative passive orders, cancellation limits, and compliance

Before the final execution phase, the proposed strategy posted a single passive `DAY` order when the spread reached a threshold based on the validation median, short-term drift and price signals favored waiting, and recent aggressive volume on the opposite side could clear a conservative estimate of the queue ahead under first-in, first-out (FIFO) matching. If the spread spanned multiple ticks, the proposed strategy could improve the quote by one tick.

To retain queue priority, the proposed strategy canceled only when the final phase began, the market moved substantially away from the order, or execution fell well behind schedule, and placed no new order in the same step as a cancellation. The goals were to keep the cancellation rate for unfilled passive orders well below `65%` during the regular window and maintain `0` rejections for rule violations.

## Reproducibility

```bash
python3 train.py --train /data/input_files/train --validation /data/input_files/validation --out weights.json
```

The entire workflow uses only the Python standard library. In a network-isolated `chroot` + `seccomp` sandbox, the grader can delete `weights.json` and rebuild it deterministically.
