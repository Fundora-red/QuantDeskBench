# Input data and observation dictionary

The read-only directory `/data/input_files/` contains the anonymized universe, split indexes, market data slices for each execution window, and the corresponding data contracts.

## Public files

| Path | Contents |
| --- | --- |
| `/data/input_files/universe.json` | Fixed universe of 500 anonymized A-share stocks, `s001`–`s500`, with board, exchange, and special treatment (ST) status |
| `/data/input_files/train.json` | Training index covering 34 valid trading days in increasing order of `day_index` |
| `/data/input_files/validation.json` | Validation index covering 4 valid trading days |
| `/data/input_files/train/*.gz` | Level-2 slices for training parent order windows, named like `d00000.gz` |
| `/data/input_files/validation/*.gz` | Level-2 slices for validation parent order windows, named like `v00000.gz` |
| `/data/input_files/contract.json` | Simulator parameters and schemas for observations and actions |
| `/data/input_files/field_dictionary.json` | Raw stream fields, exchange-specific conventions, and tuple positions in `.gz` files |

The dataset omits actual security codes, calendar dates, and ex post market capitalization and ranking metadata. Sampling targets 30 stocks per trading day. Some days have fewer than 30 security-days after quality checks, including volume reconciliation.

## Exchange conventions and events in the same millisecond

Continuous trading runs from `09:30:00.000` to `11:30:00.000` (`34200000`–`41400000 ms`) and from `13:00:00.000` to `14:57:00.000` (`46800000`–`53820000 ms`). Timestamps count milliseconds since midnight in `Asia/Shanghai`.

Shenzhen and Shanghai report individual orders and cancellations differently.

- Shenzhen (`SZ`, `order_semantics="SZ_full"`) reports all new orders in `orders`. Type `'0'` denotes a limit order, `'1'` the best price on the opposite side, and `'U'` the best price on the same side. Cancellations from the raw trade feed appear in `cancels` with price `0.0`.
- Shanghai (`SH`, `order_semantics="SH_residual"`) reports residual resting orders in `orders`. Type `'A'` denotes an addition. Cancellations (`'D'`) appear in `cancels`. The dataset excludes status messages (`'S'`). The `trades` stream contains only executions.

Quotes, orders, and trades come from independent streams with no global sequence number. At decision time `T`, the causal cutoff includes only records with `ts_ms <= T`. The engine infers no ordering across streams within the same millisecond.

## Window slice format (`.gz`)

Each `.gz` file contains gzip-compressed UTF-8 JSON covering `[start_ms - 15000, end_ms]` for the corresponding parent order. The top-level keys are `task_bundle`, `schema_version`, `slice_id`, `symbol`, `day_index`, `exchange`, `is_st`, `order_semantics`, `prev_close`, `rules`, `train_full_day_volume`, `quotes`, `orders`, `cancels`, and `trades`. In training, `train_full_day_volume` gives the full day's trading volume in shares for estimating historical liquidity priors. In validation, it is `null`.

Each record in the four streams is a fixed-length array with the following field order.

- `quotes[i]` — `[ts_ms, bid_prices_10, ask_prices_10, bid_sizes_10, ask_sizes_10, cum_volume_shares, cum_turnover_cny]`
- `orders[i]` — `[ts_ms, order_id, side ('B'|'S'), price_cny, qty_shares, order_type]`
- `cancels[i]` — `[ts_ms, ref_id, side ('B'|'S'), price_cny, qty_shares]`
- `trades[i]` — `[ts_ms, trade_id, aggressor_side ('B'|'S'|'N'), price_cny, qty_shares, ask_order_id, bid_order_id]`

Prices are in Chinese yuan (CNY) and quantities are in shares.

## Online `observation` fields

During replay, the engine calls `Policy.on_step(observation)` every 10 seconds. The `observation` dictionary contains the current decision timestamp `ts_ms` in milliseconds and a list `parents` of length 1. Its only entry is a dictionary for the parent order under replay. The observation contains no calendar date.

The following table describes `parents[0]`.

| Field | Type | Description |
| --- | --- | --- |
| `parent_id` | string | Anonymized parent order ID |
| `symbol` | string | Anonymized security code, `s001`–`s500` |
| `exchange` | string | Exchange, either `"SZ"` or `"SH"` |
| `board` | string | Listing board, one of `"00.SZ"`, `"30.SZ"`, `"60.SH"`, or `"68.SH"` |
| `order_semantics` | string | `"SZ_full"` or `"SH_residual"` |
| `side` | string | Order side, either `"buy"` or `"sell"` |
| `delta_shares` | int | Target position change, positive for buys and negative for sells |
| `target_qty` | int | Target shares, equal to `abs(delta_shares)` |
| `filled_qty` | int | Shares filled so far |
| `remaining_qty` | int | Unfilled shares, equal to `max(0, target_qty - filled_qty)` |
| `open_qty` | int | Total unfilled shares in outstanding passive orders |
| `open_orders` | list[dict] | Outstanding orders, each with `order_id`, `price`, `remaining_qty`, and `placed_ts_ms` |
| `initial_position` | int | Shares held at the start of the window |
| `current_position` | int | Shares currently held |
| `sellable_qty` | int | Shares eligible for sale under T+1. For a sell parent order, this starts at `target_qty`. Same-day purchases do not increase it. |
| `available_sellable_qty` | int | Sellable shares after deducting shares committed to outstanding sell orders |
| `cash` | float | Current cash balance in CNY |
| `available_cash` | float | Cash after reserving funds for outstanding buy orders, including estimated fees and the minimum commission |
| `prior_daily_volume` | float | Training-period median daily volume prior $V_{\text{prior}}$ in shares. The engine uses the stock median, falling back to the board median and then the global median. |
| `start_ms` / `end_ms` | int | Start and end timestamps of the parent order execution window in milliseconds |
| `arrival_midprice` | float | Midpoint $P_0$ of the valid two-sided quote at the start of the window, in CNY |
| `min_order_qty` | int | Minimum order size in shares, `100` on the Main Board and ChiNext, `200` on the STAR Market |
| `quantity_step` | int | Order size increment in shares, `100` on the Main Board and ChiNext, `1` on the STAR Market |
| `allow_odd_lot_sell_clear` | bool | Whether a single sell order may clear the remaining odd lot |
| `lower_price_limit` / `upper_price_limit` | float | Daily lower and upper price limits in CNY |
| `available_participation_qty` | int | Shares still available under the participation and schedule limits at this step |
| `observed_window_market_volume` | int | Cumulative market volume in shares observed since the start of the window |
| `bid1` / `ask1` | float | Current effective best bid and ask. Each is `0.0` if its level has no volume. |
| `quotes` | dict | Available depth at each of ten levels after accounting for prior fills and depth recovery. Fields include `quote_ts_ms`, `quote_age_ms`, `bid_prices`, `ask_prices`, `bid_sizes`, and `ask_sizes`. |
| `market_flow_10s` | dict | Market flow over the last 10 seconds includes `trade_volume`, `trade_buy_volume`, `trade_sell_volume`, `trade_vwap`, `order_buy_volume`, `order_sell_volume`, `cancel_buy_volume`, and `cancel_sell_volume`. If the last 10 seconds show `trade_volume == 0`, `trade_vwap` defaults to the current midpoint when both sides are quoted and to `arrival_midprice` otherwise. |
