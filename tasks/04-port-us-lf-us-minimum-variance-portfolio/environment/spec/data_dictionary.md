# 输入数据与字段说明

公开开发数据位于作答容器只读目录 `/app/data/input_files/`，包含以下两份文件：

- `market_daily.parquet`：B2 级匿名化日频全收益行情面板，按 `(day_id, stock_id)` 构成稠密矩阵。
- `public_meta.json`：公开数据元信息，记录公开期的股票池规模、交易日序号范围、建议预热天数、公开评估起始日、价格缩放基准与状态枚举。

此外，`/app/framework/contract.json` 提供结构化的组合约束与提交契约参数，供参考和公开自检脚本读取。

## 匿名化口径

行情数据经过 B2 级匿名化处理：真实股票代码随机置换为跨日稳定编号，公开期为 `stock001` 至 `stock498`；自然交易日映射为连续递增整数 `day_id = 1, 2, 3, ...`；每只股票的 `open`、`high`、`low`、`close` 已按该股票首次有效全收益后复权收盘价等比缩放至 `100.0`。缩放后完整保留真实收益率、日内高低振幅比例及真实美元成交额。

## 行情面板字段

`market_daily.parquet` 包含以下列：

| 字段 | 类型 | 含义与缺失口径 |
| --- | --- | --- |
| `stock_id` | `string` | 跨日稳定的匿名股票编号 |
| `day_id` | `int32` | 连续递增的交易日序号 |
| `open`, `high`, `low`, `close` | `float64` | 严格因果全收益后复权、首日归 `100.0` 缩放后的日频价格；`DELISTED` 与 `NOT_LISTED` 为 `NaN` |
| `dollar_volume` | `float64` | 当日真实美元成交额；`SUSPENDED`、`DELISTED` 与 `NOT_LISTED` 日为 `0.0` |
| `total_return` | `float64` | 收盘到收盘全收益复权收益率，含拆股与现金分红；`SUSPENDED` 与 `DELISTED` 日为 `0.0`，复牌首日为跨停牌累积真实收益，`NOT_LISTED` 日及上市首日为 `NaN` |
| `status` | `string` | 交易状态字符串，见下表枚举 |

交易状态枚举及在 `HistoryView.status` 中的整数编码如下：

| 编码 | 状态值 | 含义 |
| --- | --- | --- |
| `0` | `ACTIVE` | 正常交易 |
| `1` | `SUSPENDED` | 停牌 |
| `2` | `DELISTING_LAST_DAY` | 退市最后交易日 |
| `3` | `DELISTED` | 已退市 |
| `4` | `NOT_LISTED` | 尚未上市 |

## HistoryView 只读对象

回测引擎在每个决策日 `t` 向 `CovarianceEstimator.fit_and_estimate` 传入只读对象 `history`，仅包含 `day_id <= t` 的历史数据。所有二维矩阵按 `(T, N)` 排列，行对应递增的 `day_ids`，列对应与 `stock_ids` 一致的股票顺序，且底层 numpy 数组均设为只读。

| 属性或方法 | 类型或返回值 | 说明 |
| --- | --- | --- |
| `day_ids` | `np.ndarray[int32]` | 截至 `t` 的连续交易日序号，形状 `(T,)` |
| `stock_ids` | `tuple[str, ...]` | 股票编号序列，长度 `N` |
| `current_day_id` | `int` | 当前决策日序号 `t` |
| `open`, `high`, `low`, `close` | `np.ndarray[float64]` | 截至 `t` 的缩放后 OHLC 矩阵，形状 `(T, N)` |
| `dollar_volume` | `np.ndarray[float64]` | 截至 `t` 的美元成交额矩阵，形状 `(T, N)` |
| `total_return` | `np.ndarray[float64]` | 截至 `t` 的全收益收益率矩阵，形状 `(T, N)` |
| `status` | `np.ndarray[int8]` | 截至 `t` 的交易状态整数编码矩阵，取值 `0` 至 `4`，形状 `(T, N)` |
| `tail_returns(window)` | `np.ndarray[float64]` | 返回最近 `window` 行的 `total_return` 副本 |
| `latest_status_str()` | `dict[str, str]` | 返回决策日 `t` 各股票的状态字符串字典 |
| `compute_adv(window=20)` | `np.ndarray[float64]` | 计算最近 `window` 个交易日中有效交易日的日均美元成交额，长度 `N` |

## 公开元信息与样本边界

`public_meta.json` 中的 `public_day_id_min` 与 `public_day_id_max` 标明公开数据的起止序号，`recommended_warmup_days` 和 `public_eval_start_day_id` 分别表示公开自检的预热长度与首个决策日。公开自检脚本从 `public_eval_start_day_id` 运行至 `public_day_id_max - 2`。
