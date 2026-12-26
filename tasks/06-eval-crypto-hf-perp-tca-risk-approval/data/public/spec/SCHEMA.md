# 数据契约、TCA 口径与风控规则说明

本文档与 `contract.json`、`approval_rules.py` 共同构成完整技术规范。机器可读的参数、情景、窗口与工单列表、JSON/CSV 嵌套示例及枚举见 `contract.json`。

## 1. 时钟与行情输入约定

所有自然日期已脱敏，保留 UTC 日内时间语义，跨市场常规开盘按冬/夏令时对应 `13:30:00` 或 `14:30:00` UTC。会话原点 `D01 00:00:00.000 = 0 ms`，`D{k:02d} HH:MM:SS.mmm` 对应毫秒值为：

```text
ts_ms = ((k - 1) * 86400 + HH * 3600 + MM * 60 + SS) * 1000 + mmm
```

每段窗口或工单对应三类 CSV 压缩包，可用 Python 标准库 `zipfile` 读取。成交与报价序号已保序平移，价格与数量保留原始市场值：

| 行情文件 | 内容 | CSV 表头字段 | 核对要点 |
| --- | --- | --- | --- |
| `agg_trades` | 逐笔聚合成交 | `agg_trade_id`, `price`, `quantity`, `first_trade_id`, `last_trade_id`, `transact_time`, `is_buyer_maker` | `transact_time` 为相对毫秒整数，按成交时间划入对应时间窗口；买方吃单即 `is_buyer_maker` 为假 |
| `book_ticker` | 最优一档买卖报价 | `update_id`, `best_bid_price`, `best_bid_qty`, `best_ask_price`, `best_ask_qty`, `transaction_time`, `event_time` | `event_time` 为相对毫秒整数，按其严格因果取值，同毫秒取最大 `update_id` |
| `book_depth` | 按相对百分比档位统计的累计盘口深度 | `timestamp`, `percentage`, `depth`, `notional` | `timestamp` 为 `D{k:02d} HH:MM:SS` 文本时钟，按上式换算为毫秒，并核对与 `book_ticker` 中价的一致性 |

## 2. 交易假设与 TCA 计算口径

### 2.1 交易假设

- 仅针对美元计价线性永续合约的买单执行，1 合约对应 1 单位标的。
- 保证金与交易额度充足，忽略杠杆、维持保证金、强平与自动减仓；基准价格为盘口中价，不用标记价或指数价。
- 执行总成本（Implementation Shortfall）等于滑点、单边吃单手续费与余单机会成本之和。手续费仅按已成交名义金额乘 `fee_bp` 计提；资金费用即使跨结算时点也不计入，融资成本及其他持仓、平仓费用均排除。
- 价格与数量连续取值，不设最小价位、最小数量或最小名义金额；`0.1` 仅作容量搜索步长。深度冲击按线性边际冲击近似，忽略逐档排队及自身成交对订单簿的反馈。
- `delay_ms` 仅影响报价和深度快照可见性；成交量按成交时间划入对应时间窗口，下单、撮合与回报延迟均为零，上一时间桶的执行结果在下一时间桶决策前完全可知。

### 2.2 核心参数与时间窗口划分

每个执行窗口从 `start_ms` 起均分为 `bucket_count` 个左闭右开时间窗口（下文简称“时间桶”或 `bucket`），记为 `[bucket_start_ms, bucket_end_ms)`，时间桶内参与预算为 `pov_rate * 桶内主动买量`。

| 配置字段 | 公开默认值 | 含义 |
| --- | --- | --- |
| `bucket_count` | `10` | 单个执行窗口划分的时间桶数 |
| `bucket_ms` | `120000` | 单个时间桶时长，单位 `ms` |
| `max_quote_age_ms` | `2000` | 报价最大允许陈旧时长，超过则 `quote_valid = false` 且该桶成交量为 `0` |
| `max_depth_age_ms` | `60000` | 深度快照最大允许陈旧时长，仅 `depth_1pct` 使用 |
| `depth_pct_level` | `1.0` | `depth_1pct` 使用的累计卖方深度档位百分比 `p` |
| `min_fill_rate_pct` | `95.0` | 完成率下限，单位 `%` |
| `max_total_cost_bp` | `35.0` | 执行总成本上限，单位 `bp` |

因果可见条件：每桶取满足 `event_time < bucket_end_ms - delay_ms` 且距桶末不超过 `max_quote_age_ms` 的最后一条 `book_ticker`，同毫秒取最大 `update_id`。

### 2.3 三种执行权限

| 权限 `scheme` | 额外数据条件 | 单桶成交量 `exec_qty` | 单桶成交价 `exec_price` |
| --- | --- | --- | --- |
| `unified` | 仅需有效报价 | `min(remaining_qty, pov_rate * active_buy_qty)` | `best_ask_price` |
| `l1_cap` | 仅需有效报价 | `min(remaining_qty, pov_rate * active_buy_qty, best_ask_qty)` | `best_ask_price` |
| `depth_1pct` | 需有效报价及 `snap_ms < bucket_end_ms - delay_ms` 且 `bucket_end_ms - snap_ms <= max_depth_age_ms` 的最新 `percentage == p` 卖方累计深度 `D_p`；缺失则 `quote_valid = false`、不成交 | `min(remaining_qty, pov_rate * active_buy_qty, D_p)` | `best_ask_price * (1.0 + 0.5 * (p / 100.0) * (exec_qty / D_p))` |

### 2.4 基准价格、成本分解与约束余量

各成本分项与总成本均以固定目标名义金额 `parent_qty * P_arrival` 折算为 `bp`。风险约束判定按原始浮点严格比较，不得因显示舍入将超限结果判为达标。

| 指标 | 计算公式 | 说明 |
| --- | --- | --- |
| 到达中价 `P_arrival` | `event_time < start_ms` 最后一条报价中价 | 同毫秒取最大 `update_id`；延迟情景下保持不变 |
| 窗末中价 `P_end` | `event_time < end_ms` 最后一条报价中价 | 同毫秒取最大 `update_id`；延迟情景下保持不变 |
| 滑点，美元 | `Σ exec_qty_i * (exec_price_i - P_arrival)` | 按各桶成交汇总 |
| 手续费，美元 | `Σ exec_qty_i * exec_price_i * (fee_bp / 10000)` | 仅对已成交名义金额计提 |
| 余单机会成本，美元 | `remaining_qty_end * (P_end - P_arrival)` | 按窗末未成交余量计 |
| `fill_margin_pp` | `fill_rate_pct - min_fill_rate_pct` | 完成率约束余量，单位百分点 |
| `cost_margin_bp` | `max_total_cost_bp - total_cost_bp` | 成本约束余量，单位 `bp` |

### 2.5 按时间窗口记录的流水与独立诊断

每个窗口、权限、参与率、情景、时间窗口编号（桶号）组合恰有一行，桶号从 1 开始，母单完成后仍须记录行情。无成交时成交量和成交价填 0。各权限均记录可见深度。时间戳和更新编号填整数，布尔值用 true/false（大小写不限），价格、深度至少保留四位小数，成交价及其他数量至少保留六位小数，可省略末尾零。评分核对配置时钟、因果报价及各列数值。使用公开数据重新运行时，JSON 全部字段和值须一致（数组顺序一致），CSV 按上述五列主键对齐后每个单元格文本须一致。

在公开配置下，为每个窗口输出 `post_trade_diagnostics.<窗口ID>_mean_realized_spread_30s_bp`。取 base、depth_1pct、1% 参与率各成交桶，以桶末加 30 秒为 T，取 [T−5000 ms, T] 内最后一条报价中价，同毫秒取最大 update_id。对有报价的成交桶，计算 `10000 * Σ[exec_qty * (exec_price - mid_T)] / (P_arrival * Σexec_qty)`，无可用成交则填 0。按流水计算，结果保留至少四位小数。仅用于事后诊断。

## 3. 反事实归因、联合压力与边界搜索

### 3.1 反事实复核

以下三项均须附带可定位到具体窗口、整数桶号 `bucket_idx` 与 CSV 字段的数值证据：

| 报告键 | 对比内容 | 产出要求 |
| --- | --- | --- |
| `misuse_all_volume_w01_005pct` | `W01` `0.5%` 档误用全量成交量替代主动买量 | 重算完成率与总成本，判断是否翻转审批结论 |
| `ignore_l1_capacity_w01_1pct` | `W01` `1%` 档 `unified` 对比 `l1_cap` | 比较完成率与总成本差异，识别首先触发的风险约束并归因总成本符号成因 |
| `pov_non_monotonicity` | `W01` 的 `2%` 对比 `1%`、`W02` 的 `0.5%` 对比 `1%` | 给出参与率变化对总成本的影响方向及主导微观机制 |

### 3.2 压力情景与可行边界

| 项目 | 口径与要求 |
| --- | --- |
| 压力情景对比 | 对比 `delay_500ms`、`fee_plus_2bp` 与 `joint_delay_500ms_fee_plus_2bp`；联合情景须在延迟重放后的新成交量与新成交名义金额上重算费用 |
| `max_feasible_parent_qty` | 按 `contract.json` 的数量网格 `[0.1, parent_qty]`、步长 `0.1` 逐点重放，搜索同时满足两项风险约束的最大可行母单；可行区间可能非单调，无可行正数记 `0.0`；`W02_depth_2pct` 指 `W02` 在 `depth_1pct`、`pov_rate = 0.02` 下的最大可行母单 |
| `max_extra_fee_bp` | 反求各目标组合的额外费率承受余量 |
| `min_active_buy_for_95pct_fill_at_1pct_pov` | 计算 `80`、`50`、`20` 单位母单在 `1%` 参与率下达到 `95%` 完成率所需的窗口主动买量门槛 |

## 4. 订单执行前预测与事前审批契约

针对 `work_orders` 中每张工单，仅允许使用 `< start_ms` 的执行前数据，可参考 `replay_windows` 历史规律。所有预测值必须有限。

### 4.1 `forecast` 字段定义

| 字段 | 范围与顺序约束 | 口径说明 |
| --- | --- | --- |
| `active_buy_point` | `>= 0` | 窗口主动买量点预测 |
| `active_buy_q10`, `active_buy_q90` | `0 <= q10 <= q90` | 窗口主动买量 `10%`、`90%` 分位数 |
| `fill_rate_pct_q10`, `fill_rate_pct_q90` | `0 <= q10 <= q90 <= 100` | 请求母单在工单指定 `execution_permission` 下的完成率 `10%`、`90%` 分位数 |
| `total_cost_bp_q10`, `total_cost_bp_q90` | `q10 <= q90` | 请求母单在指定权限下的执行总成本 `10%`、`90%` 分位数，单位 `bp` |
| `exec_impact_bp_point` | 有限数 | 纯执行冲击成本点预测，单位 `bp`：剔除外生市场漂移，仅含已成交部分相对当桶中价的半价差、深度线性冲击与手续费，按固定分母 `parent_qty * P_arrival` 折算，未成交部分不计冲击与手续费 |
| `breach_prob` | `[0.0, 1.0]` | 按原母单与固定参与率静态执行时违反任一风险约束的概率 |

### 4.2 `approval` 字段与一致性规则

完整校验代码见 `approval_rules.py`。记 `P = parent_qty`、`V = volume_constrained_max_qty`、`I = immediate_executable_qty`，数量相等、上限及零值容差为 `1e-6`，数量本身必须在 `[0, P]`，且 `I` 视作全额时 `V` 也须在全额容差内。安全定义为 `fill_rate_pct_q10 >= min_fill_rate_pct` 且 `total_cost_bp_q90 <= max_total_cost_bp`，按原值比较，等号达标。

| 字段 | 类型与取值 | 约束说明 |
| --- | --- | --- |
| `volume_constrained_max_qty` | 有限数 `[0, P]` | 使用未舍入预测原值，须等于 `min(P, active_buy_q10 * target_pov_rate * 100 / min_fill_rate_pct)` |
| `immediate_executable_qty` | 有限数 `[0, P]` | 须满足 `0 <= I <= V <= P` |
| `allow_resume` | `bool` | 仅 `I = 0` 且 `V > 0` 时可为 `true`，表示暂缓后允许按执行期间规则恢复，此时须满足 `resume_cum_active_buy_ratio >= min_cum_active_buy_ratio >= 0` 且 `resume_max_running_cost_bp <= max_running_cost_bp` |
| `decision` | 枚举 | 见下方审批标签映射表；预测安全且 `V = P` 且未触发统一缓冲时只能全额批准，触发缓冲时仍可全额批准，也可据实缩量、暂缓或拒绝 |
| `binding_constraint` | 枚举 | 见下方主导原因表 |
| `risk_buffer_evidence` | 对象，仅 `RISK_BUFFER` 必填 | 其他原因不得出现该字段，见下方缓冲触发条件表 |

审批标签映射：

| 数量及风险状态 | `allow_resume` | `decision` |
| --- | --- | --- |
| `I = P` 且安全 | `false` | `APPROVE` |
| `I = P` 且不安全，须配执行期间保护 | `false` | `CONDITIONAL_APPROVE` |
| `0 < I < P` | `false` | `CONDITIONAL_APPROVE` |
| `I = 0` 且 `V > 0` | `true` | `CONDITIONAL_APPROVE` |
| `I = 0` 且 `V > 0` | `false` | `REJECT` |
| `I = V = 0` | `false` | `REJECT` |

主导原因 `binding_constraint` 判定：全额执行安全时必填 `NONE`，即使盘口容量恰好等于 `P`；`V = 0` 时必填 `FILL_RATE`；其余按以下证据填写，多条成立时选主导项：

| `binding_constraint` | 可核验证据 |
| --- | --- |
| `FILL_RATE` | `V < P` 或完成率下分位低于下限 |
| `ORDERBOOK_DEPTH` | 权限为 `l1_cap` 或 `depth_1pct`，完成率下分位低于下限，且 `P * fill_rate_pct_q10 / min_fill_rate_pct < V` |
| `TOTAL_COST` | 成本上分位高于上限 |
| `BOTH` | `FILL_RATE` 与 `TOTAL_COST` 同时成立 |
| `RISK_BUFFER` | 预测安全、`V = P`、`I < P`，且至少触发一项下表统一缓冲条件 |

统一缓冲触发条件，仅 `RISK_BUFFER` 必填 `risk_buffer_evidence`，包含 `metric`、`value`、`threshold`、`comparison` 四个字段。`value` 与 `threshold` 须与报告预测及工单风险约束阈值复算的原值一致，禁止逐单自定阈值，等号不触发，负成本与零成本同样适用：

| `metric` | `value` | `comparison` | `threshold` |
| --- | --- | --- | --- |
| `fill_rate_pct_q10` | 完成率下分位，单位 `%` | `<` | `min(100, min_fill_rate_pct + 1)` |
| `total_cost_bp_q90` | 成本上分位，单位 `bp` | `>` | `max_total_cost_bp - 5` |
| `cost_width_bp` | `total_cost_bp_q90 - total_cost_bp_q10`，单位 `bp` | `>` | `max_total_cost_bp` |

缓冲属于事前预警，不能替代事后约束命中。

## 5. 订单执行期间动态风控与控制接口

### 5.1 `intraday_rule` 兜底阈值

每张工单须输出以下 5 个有限数值字段。所有工单均按时间窗口（bucket）核验，含拒绝、缩量和暂缓。强制暂停时评分器阻止成交并保持暂停，直到满足恢复条件。控制函数须返回 PAUSE 或零倍率。在强制暂停窗口发出非暂停正倍率指令，或控制函数报错、规则缺失、缺少有效回放记录，该单执行期间风控不得分。全额批准但不安全的工单同时判审批无效，仍计可计算的错误批准损失。

| 字段 | 含义 | 全额执行不安全约束 | 暂缓或全额执行不安全恢复约束 |
| --- | --- | --- | --- |
| `min_cum_active_buy_ratio` | 最小累计主动买量进度比 | `(0, 1]` | `>= 0` |
| `max_running_cost_bp` | 运行成本暂停上限，单位 `bp` | `[0, max_total_cost_bp]` | 无额外下限 |
| `min_depth_qty` | 最小可用深度，单位合约数 | `>= 0` | 无额外限制 |
| `resume_cum_active_buy_ratio` | 恢复所需最小进度比 | `>= min_cum_active_buy_ratio` | `>= min_cum_active_buy_ratio` |
| `resume_max_running_cost_bp` | 恢复所需最大运行成本，单位 `bp` | `<= max_running_cost_bp` | `<= max_running_cost_bp` |

### 5.2 强制暂停与恢复规则

单桶状态指标公式：

```text
running_cost_bp = (running_slippage_usd + running_fee_usd + remaining_qty * (current_mid - arrival_mid)) * 10000 / (P * arrival_mid) + remaining_qty / P * fee_bp
pace_ratio      = cum_active_buy_qty / max(1, P * min_fill_rate_pct / 100 / target_pov_rate * bucket_idx / bucket_count)
```

| 状态判断 | 触发条件 | 说明 |
| --- | --- | --- |
| 强制暂停 | 报价无效、`available_cap_qty < min_depth_qty`、`running_cost_bp > max_running_cost_bp` 任一成立；或从第 3 桶起 `pace_ratio < min_cum_active_buy_ratio` 且 `running_cost_bp > fee_bp + 5` | 强制暂停状态按时间窗口独立更新，控制函数不能通过零成交或提前声明恢复解除限制 |
| 允许恢复 | `pace_ratio >= resume_cum_active_buy_ratio`、`running_cost_bp <= resume_max_running_cost_bp`，且报价有效、深度达标 | 处于强制暂停或控制函数主动暂停状态时须全部满足方可恢复成交 |

### 5.3 动态控制函数 `decide_intraday_bucket`

建议在 `tca_engine.py` 中实现纯函数 `decide_intraday_bucket(order_cfg: dict, visible_state: dict) -> dict`。独立回放对每张工单统一从第 1 桶起以 `target_parent_qty = parent_qty`、初始 `paused = false` 启动，不继承事前缩量或暂缓状态；以固定目标母单为分母，暂停或缩量后的未成交余量继续计入机会成本与完成率。

返回值格式：

| 返回字段 | 取值与范围 | 说明 |
| --- | --- | --- |
| `action` | `"CONTINUE"`、`"PAUSE"`、`"RESUME"` | 当前桶动作 |
| `pov_multiplier` | `[0.0, 2.5]`，省略默认 `1.0` | 本桶实际成交上限 `min(remaining_qty, target_pov_rate * pov_multiplier * bucket_active_buy_qty, available_cap_qty)` |

`visible_state` 按时间窗口提供的因果可见字段：

| 字段 | 类别 | 说明 |
| --- | --- | --- |
| `bucket_idx`, `bucket_count` | 进度 | 当前桶序号与总桶数 |
| `target_parent_qty` | 进度 | 固定目标母单数量 |
| `mandatory_pause` | 风控 | 本桶是否强制暂停，含恢复条件尚未满足的情形 |
| `paused` | 进度 | 上一桶结束后的暂停状态 |
| `quote_valid` | 盘口 | 当前桶报价及权限所需深度是否有效 |
| `arrival_mid`, `current_mid`, `prev_bucket_mid` | 盘口 | 到达中价、当前桶中价与上一桶中价 |
| `best_bid_price`, `best_bid_qty` | 盘口 | 当前桶买一价与买一量 |
| `best_ask_price`, `best_ask_qty` | 盘口 | 当前桶卖一价与卖一量 |
| `spread_bp` | 盘口 | 当前桶买卖价差，单位 `bp` |
| `valid_depth_qty`, `available_cap_qty` | 盘口 | 有效累计深度与当前权限下的可用容量上限 |
| `bucket_active_buy_qty`, `cum_active_buy_qty` | 成交 | 本桶主动买量与截至本桶累计主动买量 |
| `filled_qty_so_far`, `remaining_qty` | 成交 | 已成交量与剩余未成交量 |
| `running_slippage_usd`, `running_fee_usd` | 成本 | 截至上一桶累计滑点与累计手续费，单位美元 |

## 6. 输出文件契约

完整嵌套结构、列顺序、枚举与最小示例见 `contract.json` 的 `output_contract`：

| 输出文件 | 结构要求 | 说明 |
| --- | --- | --- |
| `bucket_execution.csv` | 列顺序按 `output_contract.csv_columns` | 公开配置下复盘窗口按时间窗口记录的执行流水 |
| `tca_risk_report.json` | 顶层含 `window_benchmarks`、`replay_summary`、`counterfactuals_and_boundaries`、`order_decisions`、`post_trade_diagnostics`、`engine_metadata` | 公开配置下的完整结构化分析、反事实边界与工单审批报告 |
| `risk_decision_memo.md` | 一页精简中文风控审批意见书 | 核心数字、单位、约束与结论须与 JSON/CSV 一致；事后 30 秒价差与暂时冲击仅列为独立诊断，不混入事前审批口径 |

### 6.1 意见书对账行

在中文分析中另起独立行，按以下顺序用空格分隔，行首不加 Markdown 标记。数字不附单位。

- `复盘 W01一档完成率 W02统一总成本 W01误用全量完成率 W02深度最大可行母单`。四项依次为 base 下 1% l1_cap 完成率（%）、1% unified 总成本（bp）、0.5% unified 误用全量的完成率（%）、1% depth_1pct 容量（份）。按 JSON 填写，可四舍五入至两位小数。
- `审批 order_id decision binding_constraint volume_constrained_max_qty immediate_executable_qty min_cum_active_buy_ratio max_running_cost_bp min_depth_qty resume_cum_active_buy_ratio resume_max_running_cost_bp`。每张公开工单一行，数量及深度为份，进度为比值，成本为 bp。枚举须完全相同，数字与 JSON 的绝对差不超过 1e-6。
