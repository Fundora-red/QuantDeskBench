#!/bin/bash
set -euo pipefail
mkdir -p /app/submission
cp /solution/ref_lib.py /solution/model.py /solution/train.py /app/submission/
python /app/submission/train.py --input /data/input_files/train --out /app/submission/weights.json
cat <<'EOF' > /app/submission/research.md
# Causal Orderflow & Shadow-Queue Microprice Prediction (6s Horizon)

## 1. Microstructure Hypothesis
6-second SZSE Level-1 queue-weighted microprice returns (`10000 * (microprice(t+6s) / microprice(t) - 1)`, aligned to two 3-second L2 snapshot intervals) are modeled via:
1. **Post-snapshot shadow queue projection**: because Level-2 `book` snapshots arrive every 3 seconds (`quote_age_ms` in `[0, 3000]`), tick-by-tick `order`, `cancel`, and `trade` events arriving strictly after `ts_ms - quote_age_ms` modify the live best-bid and best-ask queues before the next snapshot prints. Projecting the shadow top-of-book microprice shift captures immediate sub-snapshot price discovery.
2. **Tick-size physical normalization (`0.01 RMB`) & approximate day-variance WLS Ridge**: normalizing returns by `tick_bps = 100 / mid` unifies cross-sectional price scales across 40x stock price differences, while day-level inverse-variance weighting aligns fitting with equal-weighted per-security-day relative MSE improvement.
3. **Queue-depletion ratios & multi-horizon millisecond decay (`tau = 2s, 6s, 20s`)**: distinguishes active queue exhaustion, inside-spread price improvement, and aggressive trade dislocation relative to current microprice across exact millisecond lags.
4. **Continuous causal activity interactions**: interacts book imbalance and trade dislocation with realized microprice volatility and time-since-last-mid-change without hard outer truncation.

## 2. Causal Protocol & Validation
- Strictly causal `CausalFeatureState` updates across all observations (including null-label boundary observations) and resets cleanly per security-day and across the morning/afternoon session break.
- Regularization (`alpha`) is selected strictly via inner chronological day holdout inside `public/train` evaluated on the exact online prediction path; `public/validation` is used for development comparisons only. No validation labels enter the fit.
- After each snapshot, in-spread orders improve shadow prices until canceled or executed. Executions consume passive depth once. Interactions condition the response on depth, spread and realized quote movement.
- Public validation mean gain on identical file ordering was 5.8983% for the previous model, 7.0389% after the queue changes and 7.6069% with activity interactions and a wider regularization grid. These are development diagnostics.
EOF
