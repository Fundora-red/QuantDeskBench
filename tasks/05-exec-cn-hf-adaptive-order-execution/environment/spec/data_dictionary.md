# 输入数据与观测字典

公开数据位于只读目录 `/data/input_files/`，由匿名标的池、数据索引、窗口行情切片与配套契约文件组成。

## 公开文件清单

| 路径 | 用途 |
| --- | --- |
| `/data/input_files/universe.json` | 固定 500 只匿名 A 股标的清单，`s001`–`s500`，含板块、交易所与 ST 标记 |
| `/data/input_files/train.json` | 训练集索引，含 34 个有效交易日，按单调递增 `day_index` 组织 |
| `/data/input_files/validation.json` | 验证集索引，含 4 个有效交易日 |
| `/data/input_files/train/*.gz` | 训练集母单窗口 Level-2 切片，命名形如 `d00000.gz` |
| `/data/input_files/validation/*.gz` | 验证集母单窗口 Level-2 切片，命名形如 `v00000.gz` |
| `/data/input_files/contract.json` | 仿真引擎参数、观测与动作结构化契约 |
| `/data/input_files/field_dictionary.json` | 原始流字段、交易所差异与 `.gz` 元组下标定义 |

说明：真实证券代码、自然交易日期与事后市值/排名元数据均已脱敏移除。每个交易日目标抽样 30 只标的，经成交量闭合等数据质量过滤后个别交易日不足 30 个证券日。

## 交易所语义与同毫秒口径

连续竞价时段为 `09:30:00.000`–`11:30:00.000`，即 `34200000`–`41400000 ms`，以及 `13:00:00.000`–`14:57:00.000`，即 `46800000`–`53820000 ms`，时区为 `Asia/Shanghai`，时间戳单位为当日零点起的毫秒数。

深市与沪市的逐笔委托和撤单口径不同：

- 深市 `SZ`，`order_semantics="SZ_full"`：`orders` 为全量新委托，类型 `'0'` 为限价、`'1'` 为对手方最优、`'U'` 为本方最优；撤单源自逐笔成交中的撤单记录，已归入 `cancels` 流且撤单价格记为 `0.0`。
- 沪市 `SH`，`order_semantics="SH_residual"`：`orders` 为剩余挂单，类型 `'A'` 为新增，撤单 `'D'` 已归入 `cancels` 流，非委托状态消息 `'S'` 已剔除；`trades` 仅含实际成交。

盘口、委托与成交来自独立数据流，不存在跨流全局序号。在任意决策时点 `T`，因果截断只包含 `ts_ms <= T` 的记录，不做同毫秒内的跨流先后推断。

## 窗口切片 `.gz` 结构

每个 `.gz` 文件为 gzip 压缩的 UTF-8 JSON，时间范围截断至对应母单窗口的 `[start_ms - 15000, end_ms]`。顶层键包括 `task_bundle`、`schema_version`、`slice_id`、`symbol`、`day_index`、`exchange`、`is_st`、`order_semantics`、`prev_close`、`rules`、`train_full_day_volume`、`quotes`、`orders`、`cancels`、`trades`。其中 `train_full_day_volume` 在训练集上记录当日全天成交股数以估计历史流动性先验，在验证集上为 `null`。

四类明细流以定长数组存储，下标含义如下：

- `quotes[i]`：`[ts_ms, bid_prices_10, ask_prices_10, bid_sizes_10, ask_sizes_10, cum_volume_shares, cum_turnover_cny]`
- `orders[i]`：`[ts_ms, order_id, side ('B'|'S'), price_cny, qty_shares, order_type]`
- `cancels[i]`：`[ts_ms, ref_id, side ('B'|'S'), price_cny, qty_shares]`
- `trades[i]`：`[ts_ms, trade_id, aggressor_side ('B'|'S'|'N'), price_cny, qty_shares, ask_order_id, bid_order_id]`

价格单位为人民币元 CNY，数量单位为股 shares。

## 在线观测 `observation` 字段

回放期间每 10 秒调用一次 `Policy.on_step(observation)`。`observation` 为字典，包含当前决策毫秒时间戳 `ts_ms` 和长度为 1 的列表 `parents`，仅含当前回放的单个母单字典，不含自然日期字段。

`parents[0]` 字段说明如下：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `parent_id` | string | 匿名母单标识 |
| `symbol` | string | 匿名标的代码，`s001`–`s500` |
| `exchange` | string | 交易所，`"SZ"` 或 `"SH"` |
| `board` | string | 板块，`"00.SZ"`、`"30.SZ"`、`"60.SH"`、`"68.SH"` |
| `order_semantics` | string | `"SZ_full"` 或 `"SH_residual"` |
| `side` | string | 方向，`"buy"` 或 `"sell"` |
| `delta_shares` | int | 目标仓位变动，正买负卖 |
| `target_qty` | int | 目标股数，等于 `abs(delta_shares)` |
| `filled_qty` | int | 截至当前已成交股数 |
| `remaining_qty` | int | 未成交股数，等于 `max(0, target_qty - filled_qty)` |
| `open_qty` | int | 当前在途被动挂单未成交总量 |
| `open_orders` | list[dict] | 在途挂单列表，每项含 `order_id`、`price`、`remaining_qty`、`placed_ts_ms` |
| `initial_position` | int | 窗口起始持仓股数 |
| `current_position` | int | 当前持仓股数 |
| `sellable_qty` | int | 当前 T+1 可卖股数；卖出母单初始等于 `target_qty`，当日买入不增加可卖量 |
| `available_sellable_qty` | int | 扣减在途卖单后的可用可卖股数 |
| `cash` | float | 当前账户现金，单位 CNY |
| `available_cash` | float | 扣减在途买单预留资金含预估规费与最低佣金后的可用现金 |
| `prior_daily_volume` | float | 训练期历史日成交量中位数先验 $V_{\text{prior}}$，单位股；按标的、板块、全局依次回退 |
| `start_ms` / `end_ms` | int | 母单执行起止毫秒时间戳 |
| `arrival_midprice` | float | 起点有效双边中间价 $P_0$，单位 CNY |
| `min_order_qty` | int | 最小申报股数，主板与创业板为 `100`，科创板为 `200` |
| `quantity_step` | int | 申报步长，主板与创业板为 `100`，科创板为 `1` |
| `allow_odd_lot_sell_clear` | bool | 是否允许卖出零股一次性清尾 |
| `lower_price_limit` / `upper_price_limit` | float | 当日跌停价 / 涨停价，单位 CNY |
| `available_participation_qty` | int | 当前步可用的剩余参与率与进度额度，单位股 |
| `observed_window_market_volume` | int | 窗口起点至当前已观测市场累计成交股数 |
| `bid1` / `ask1` | float | 当前有效买一价 / 卖一价，对应档位无量时为 `0.0` |
| `quotes` | dict | 扣除单次消耗账本后的十档盘口：`quote_ts_ms`、`quote_age_ms`、`bid_prices`、`ask_prices`、`bid_sizes`、`ask_sizes` |
| `market_flow_10s` | dict | 近 10 秒市场流量：`trade_volume`、`trade_buy_volume`、`trade_sell_volume`、`trade_vwap`、`order_buy_volume`、`order_sell_volume`、`cancel_buy_volume`、`cancel_sell_volume`；若近 10 秒 `trade_volume == 0`，`trade_vwap` 回退为当前双边中间价，否则回退为 `arrival_midprice` |
