# Trading rules, order matching, market impact, and execution costs

The candidate policy and the standard 60-second TWAP benchmark run independently with identical replay parameters. The engine replays each parent order as a separate episode, exposing only information available at each step. Before each replay, it reloads the policy and calls `initialize(config)`. Parent order scenarios use only premarket priors and rules, with no future market data. Evaluation covers the full sample, large orders, and a stress scenario that scales up the impact coefficients together.

## Standard 60-second TWAP benchmark

See `/opt/level2-starter/model.py` for the benchmark implementation. Within `[start_ms, end_ms)`, the benchmark targets equal quantities in `60,000 ms` (60-second) slots. It checks whether an order is due at each slot start and every 10 seconds in the final minute, and may submit an aggressive `IOC` limit order subject to outstanding commitments and trading limits. It sets the limit above the best ask for buys or below the best bid for sells by `25 bps` in regular slots and `60 bps` in the final minute. It then adds `0.01 CNY` for buys or subtracts the same amount for sells, rounds to two decimal places, and clips the limit to the daily price band. The benchmark observes order size increments, odd-lot liquidation rules, cash limits, T+1 restrictions, and participation limits.

## A-share trading and action validation

During `[start_ms, end_ms)`, the engine calls `on_step` every `10,000 ms`. Orders and cancellations take effect after a `50 ms` transmission delay. At `end_ms`, the engine stops accepting new orders and automatically cancels all outstanding orders.

You may submit at most `8` actions per step. Each excess action counts as a rejection. Actions must meet all applicable conditions below. Each violation results in a rejection that counts against compliance.

1. **Side and identifiers.** `parent_id` must match the current parent order. For new orders, `side` must match the parent side and `time_in_force` must be `"IOC"`, `"DAY"`, or `"GTC"`.
2. **Daily price limits.** `limit_price` must be finite and positive. After rounding with Python's `round(price, 2)` to the nearest `0.01 CNY`, the price must lie within `[lower_price_limit, upper_price_limit]`. The daily limits are 10% for Main Board stocks, 5% for special treatment (ST) stocks, and 20% for ChiNext and STAR Market stocks.
3. **Order size and odd-lot liquidation.** `qty` must be a positive integer no greater than the uncommitted balance `target_qty - filled_qty - open_qty`. Regular orders must satisfy `qty >= min_order_qty` and `(qty - min_order_qty) % quantity_step == 0`. The Main Board and ChiNext require a minimum of `100` shares and increments of `100` shares. The STAR Market (`68.SH`) requires a minimum of `200` shares and increments of `1` share. If `allow_odd_lot_sell_clear` is true for a sell parent order, you may sell the exact uncommitted balance in one order when it falls below `min_order_qty` or includes an odd lot from a corporate action such as a stock dividend or rights issue.
4. **Participation and schedule limits.** The cumulative commitment limit at each step is `max(volume_allowance, schedule_allowance)`, where `volume_allowance = floor(0.25 * observed_window_market_volume) + 4 * min_order_qty` and `schedule_allowance = ceil(target_qty * min(1.0, 1.35 * elapsed_frac))`, with `elapsed_frac = (ts_ms - start_ms + 10000) / (end_ms - start_ms)`. Subtract `filled_qty + open_qty` from this cumulative limit, floor the result at `0`, and cap it at the uncommitted balance `max(0, target_qty - filled_qty - open_qty)` to obtain `available_participation_qty`. Each new order in the same step draws down this allowance.
5. **T+1 and cash reserves.** Sell orders must satisfy `qty + open_qty <= sellable_qty`. Same-day purchases do not increase the sellable quantity. Resting sell orders continue to reserve shares until filled or canceled. Buy orders must satisfy `qty * limit_price * (1 + (1.5 + 0.1) / 10000) + 1.50 <= available_cash`. The engine has already deducted reserves for outstanding buy orders, including fees and applicable minimum commissions, from `available_cash`. It processes buys within a step in submission order, deducting cash for fills and reserving funds for outstanding orders as it goes.
6. **Cancellations and latency.** A cancellation must specify the `order_id` of an outstanding order. If the order fills during the `50 ms` transmission delay, the engine records the cancellation under `late_cancel_noops` without a compliance penalty. Canceling an unknown or already canceled `order_id` counts as a compliance rejection.

## Order matching, depth depletion, and market impact

At the effective time `eff_ms = min(end_ms, ts_ms + 50)`, the engine first matches resting orders over the elapsed interval and applies state decay. It then processes the current step's actions.

### Aggressive orders and the single-use depth ledger

At the effective time, let $D_{\text{opp}} = \max(100, \sum_{k=1}^{10} d_k)$ be the available depth across the ten opposite-side levels, subject to the stated floor. Let $I_{\text{temp}}$ and $I_{\text{perm}}$ denote current temporary impact and cumulative permanent impact, both in bps. The engine adjusts each opposite-side price for accumulated impact and clips it to the daily price band. For buys it uses $\min(\text{upper\_price\_limit},\; p_k \cdot (1 + (I_{\text{temp}} + I_{\text{perm}})/10000))$, and for sells it uses $\max(\text{lower\_price\_limit},\; p_k \cdot (1 - (I_{\text{temp}} + I_{\text{perm}})/10000))$. It consumes available depth across the ten levels in price priority order wherever the buy `limit_price` is at least the adjusted price or the sell limit is at most that price. An aggressive order cannot fill at a daily price limit if the opposite side is empty.

For a fill of $q$ shares at one level, execution impact combines accumulated impact with immediate depth-dependent slippage.

$$I_{\text{exec}} = I_{\text{temp}} + I_{\text{perm}} + 0.65 \times 14.0 \times \left(\frac{q}{D_{\text{opp}}}\right)^{0.85}$$

The buy fill price is $p_k (1 + I_{\text{exec}}/10000)$ capped at `upper_price_limit`. The sell fill price is $p_k (1 - I_{\text{exec}}/10000)$ floored at `lower_price_limit`. The depth ledger records the shares consumed at each price. Depletion decays exponentially with a time constant of `30 s` and a decay factor of `exp(-dt / 30)`. This prevents repeated use of the same displayed liquidity across successive snapshots.

After an order fills aggressively for $q_{\text{aggr}} > 0$ shares, the engine updates impact as follows.

- Temporary impact increases by $\Delta I_{\text{temp}} = 14.0 \times (q_{\text{aggr}} / D_{\text{opp}})$ and decays exponentially with a time constant of `45 s` and a decay factor of `exp(-dt / 45)`.
- Permanent impact increases by $\Delta I_{\text{perm}} = 18.0 \times (q_{\text{aggr}} / V_{\text{prior}})$ and persists throughout the window.
- The engine records the impact spike for each aggressive order as $14.0 \times (q_{\text{aggr}} / D_{\text{opp}})^{0.85} + \Delta I_{\text{perm}}$ and takes the maximum across the parent order.

### Conservative FIFO model for resting orders

The engine immediately cancels the unfilled portion of an order with `time_in_force` set to `"IOC"`. For `"DAY"` and `"GTC"`, the remainder rests on the book. The same conservative first-in, first-out (FIFO) model applies in Shanghai and Shenzhen.

- Initial `queue_ahead` equals the total effective visible depth on the same side at prices equal to or better than `limit_price` when the order enters the book. Market cancellations do not reduce it. If the order improves the quote inside the spread and no visible same-side level matches or beats its price, the engine assigns `65%` of the depth at the best same-side quote, with a minimum of `3 * min_order_qty`. This prevents orders from jumping to the front of the queue.
- A resting order can fill only against an actual trade initiated by the opposite side, with aggressor `'S'` for a resting buy or `'B'` for a resting sell. The trade price adjusted for permanent impact, $p_{\text{tr}} (1 + s \cdot I_{\text{perm}} / 10000)$, must reach or cross `limit_price`.
- Trade volume must first exhaust `queue_ahead`. The order captures `0.35` of the excess volume if the trade touches the limit and `0.60` if it crosses the limit. Fills execute at the resting order's `limit_price`.
- Passive fills incur `0.65x` permanent impact, $\Delta I_{\text{perm}} = 0.65 \times 18.0 \times (q_{\text{pass}} / V_{\text{prior}})$. Trades that cross the limit also incur `0.35x` temporary impact from adverse selection, $\Delta I_{\text{temp}} = 0.35 \times 14.0 \times (q_{\text{pass}} / D_{\text{opp}})$. For this calculation, opposite-side depth has a floor of `500` and defaults to `5000` if no valid book is available.

## Fees and execution costs

The engine applies the following institutional A-share fees.

- **Commission.** Each child order with at least one fill incurs $\max(1.50\text{ CNY},\; 1.5\text{ bps} \times \text{notional})$ on its cumulative executed notional. All partial fills of the same resting order share one `1.50 CNY` minimum commission. Splitting an order into many small child orders can substantially increase total commissions.
- **Transfer fee.** Both buys and sells incur `0.1 bps` on executed notional.
- **Stamp duty.** Only sells incur `5.0 bps` on executed notional.

At `end_ms`, the engine determines the terminal valuation price $P_{\text{term}}$ for any unfilled shares $Q_r = Q - \sum_j q_j$ from the latest snapshot with timestamp `<= end_ms`, falling back in order: the midpoint if that snapshot has a valid two-sided quote, a positive best bid, a positive best ask, or the price of the last trade with timestamp `<= end_ms`. If none yields a positive price, the scenario is unscorable. The engine adjusts this terminal price for cumulative permanent impact to obtain $P_{\text{term}}^{\text{eff}} = P_{\text{term}} (1 + s \cdot I_{\text{perm}} / 10000)$. It also applies an incompletion penalty of `35.0 * (Q_r / Q)` bps. The parent order's implementation shortfall, including fees, is

$$C_{\text{bps}} = 10000 \times \frac{s \cdot \left(\sum_j q_j p_j + Q_r P_{\text{term}}^{\text{eff}} - Q P_0\right) + \text{fees}}{Q P_0} + 35.0 \times \frac{Q_r}{Q}$$

Here $s = +1$ for buys and $s = -1$ for sells. The candidate's cost improvement over the standard 60-second TWAP is $\Delta C = C_{\text{TWAP}} - C_{\text{candidate}}$. A positive value means the candidate costs less to execute.
