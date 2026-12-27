# Design notes on adaptive order execution

[Task instructions](../instruction.md) · [Data guide](../environment/data/input_files/README.md) · [Matching rules](../environment/spec/rules.md)

## Task design

A trader can execute the same parent order at different speeds. Aggressive orders reduce the remaining quantity but can deplete book depth. Passive orders can save the spread but may miss the deadline. This task compares the candidate strategy with a standard 60-second time-weighted average price (TWAP) benchmark that targets equal quantities in 60-second slots, checking whether an order is due at each slot start and every 10 seconds in the final minute, subject to outstanding commitments and trading limits. Both trade the same parent order in the same market window. The evaluation compares execution costs including fees and checks fill progress and extreme losses.

## Data preparation

The original evaluation sampled from a universe of 500 anonymized A-share stocks. The training, validation, and test sets covered 34, 4, and 20 trading days and contained 1,020, 120, and 591 slices, respectively. Quality filters left 501 eligible parent order scenarios in the test set. Sample sizes can change with the market data snapshot.

The [data preparation tool](prepare_data.py) reads security-day slices formatted per the [data dictionary](../environment/spec/data_dictionary.md). It checks filenames, chronological order across splits, duplicate security-days, and event order. It estimates liquidity priors from the training set alone. With `--frozen-tests`, it verifies the original file digests, all slices, and the liquidity priors, then retains the original scenarios that passed quality filters. When generating new test scenarios, it groups slices by trading day and uses filename order within each day to assign the side of each parent order. Renaming files can therefore change the results. Each parent order has TWAP benchmarks under both standard and high market impact assumptions.

## Reference method

The [reference strategy](../solution/research.md) tracks a constant execution schedule and sends only immediate-or-cancel (IOC) orders across both the regular phase and the final 90 seconds, even though the original design also considered passive orders. Its timing score combines causal microstructure signals—a smoothed 6-feature midprice drift forecast (from order book imbalance, microprice deviation, and recent order and trade flow), spread narrowing relative to a rolling exponential moving average (EMA), and estimated temporary impact—together with time remaining. Separately, `model.py` uses a hard-coded CNY 9,500 notional reference constant (capped at 9% of target notional) when estimating an economic order size rather than using the minimum commission directly for timing. The [training script](../solution/train.py) fits the short-term midprice drift weights separately for Shanghai and Shenzhen and also writes `anchor_lead_ms`, `econ_break_even_cny`, and a validation-estimated `min_passive_spread_bps` to `weights.json`, none of which `model.py` uses in its order-placement logic.

The strategy starts fresh for each parent order. It receives an observation every 10 seconds. Instructions take effect after 50 milliseconds. If the submission includes trained weights, the verifier removes them, retrains in isolation, and compares filled quantities and costs on the validation set.

## Scoring

| Component | Weight | Purpose |
|---|---:|---|
| Notional-weighted cost improvement across all orders | 40% | Measure overall execution cost |
| Cost improvement on large orders | 20% | Assess performance when depth is limited |
| Cost improvement under 1.75× market impact | 20% | Test sensitivity to market impact assumptions |
| Stability across days | 20% | Combine the daily information ratio and the lower quartile of daily cost improvements |

The [grader](../tests/tools/task3_core.py) applies [piecewise linear mappings](../tests/scoring.json) to each metric. Stability weights the information ratio score at 70% and the lower-quartile score at 30%. The grader then multiplies the base score by four factors for buy/sell balance, completion, compliance, and risk. If costs fall but the score remains low, check `gates` first, then inspect the rejection rate, tail costs, or fill shortfall as appropriate.

## Common pitfalls

- Treating a cancellation as immediate understates the cash or sellable shares still committed to orders pending cancellation.
- Treating depth at the same price level as fresh liquidity at each decision overstates how much successive aggressive orders can fill.
- Filling fewer shares on difficult parent orders may improve the average execution price on filled shares but reduces the completion rate.

## Limitations and reproducibility

The repository excludes order book data, orders, trades, and the fixed test parent orders. Follow the [data preparation steps](../environment/data/input_files/README.md) to set up a data directory outside the repository. Keep the local inventory and scenario digests. When comparing strategies, hold the slices, filenames, fees, and market impact parameters fixed. The matching model simplifies queuing and market impact. The original scores apply only to the corresponding data snapshot.
