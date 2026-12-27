# Adaptive order execution

## Objective

Design a strategy to split each A-share parent order into child orders given the target position change `delta_shares`, account constraints, and execution window. At each decision, adjust order timing, size, and execution method using only information available then. Aim to reduce implementation shortfall, including fees, relative to the 60-second time-weighted average price (TWAP) benchmark on both buys and sells.

The base score combines cost improvements across all orders (40%), on large orders (20%), and in the high-impact stress scenario (20%) with day-to-day stability (20%). Cost improvements are weighted by order notional. Stability depends on the daily information ratio and the lower quartile of daily cost improvements.

The grader multiplies the base score by each of four factors. Each ranges from 0 to 1. If any factor is 0, the final score is 0.

- **Buy/sell balance** measures cost improvement over TWAP separately for buys and sells. You lose points if either side fails to improve or if the gap between the two improvements is too large.
- **Completion** measures the gap in overall completion rates between your strategy and TWAP. It also accounts for the 10th percentile of completion rates across parent orders.
- **Compliance** decreases as the rejection rate for rule violations rises. Frequently canceling passive orders with no fills when more than 90 seconds remain may also reduce your score.
- **Risk** measures extreme market impact from individual child orders and the extent to which execution costs worsen on individual parent orders.

## Inputs and specifications

The following paths are read-only in the container.

- `/data/input_files/` contains Level-2 data slices for 500 anonymized securities (`s001`–`s500`) across 34 training days (`train/*.gz`) and 4 validation days (`validation/*.gz`), plus `contract.json` and `field_dictionary.json`.
- `/app/spec/data_dictionary.md` describes the public files, differences between Shanghai and Shenzhen tick data, and the fields in `observation`.
- `/app/spec/rules.md` defines the TWAP benchmark, A-share risk checks, order matching, market impact, and cost formulas.
- `/app/spec/output_spec.md` covers submission requirements, the `Policy` interface, `train.py` verification, and sandbox restrictions.
- `/opt/level2-starter/` contains the benchmark strategy implementation.

The replay sandbox does not mount `/app/spec/`. Your code must not read from `/app/spec/` at runtime.

## Core rules and conventions

- Each parent order is replayed independently. Every 10 seconds during `[start_ms, end_ms)`, the strategy receives a ten-level order book, order flow from the last 10 seconds, outstanding orders, and account state. Order placements and cancellations returned at each step take effect after a `50 ms` delay.
- Estimate historical priors from training data only. Follow A-share rules for order lot sizes, odd-lot liquidation, daily price limits, T+1, and cash reservations. Respect participation and execution progress caps.
- The simulator tracks depth depletion to prevent double counting and models immediate depth-dependent slippage, temporary and permanent market impact, conservative first-in, first-out (FIFO) matching for passive orders, and institutional trading fees. See `/app/spec/rules.md` for formulas and parameters and `/data/input_files/contract.json` for the same parameters in machine-readable form.

## Submission and self-check

Place your files in `/app/submission`. See `/app/spec/output_spec.md` for directory and size limits.

- `model.py` must define a `Policy` class with `initialize(self, config)` and `on_step(self, observation) -> list[dict]`.
- `research.md` must briefly describe the trade-offs in child order sizing, market microstructure features, how you switch between passive and aggressive execution, and ablation results.
- `train.py` and `weights.json` must be submitted together if you use fitted parameters. Support `python3 train.py --train <train_dir> --validation <validation_dir> --out weights.json`. After retraining in isolation, the results must satisfy the validation replay consistency requirements.

You can check your submission on the validation set through an independent validation service, which maintains a persistent count of up to 20 requests per evaluation and rejects the 21st. The validation set is public, and local replays do not count against this quota.

```bash
python3 /opt/level2/public_check.py /app/submission
```

## Runtime environment

- The working directory is `/app`.
- Only the Python 3.12 standard library is available in the isolated sandbox.
- Network access is disabled. You must not spawn child processes using `subprocess`, `multiprocessing`, or any other mechanism. See `/app/spec/output_spec.md` for other limits.
