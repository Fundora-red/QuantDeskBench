# 交易制度、撮合冲击与执行成本口径

候选策略与标准 60 秒 TWAP 基准在完全相同的回放引擎参数下独立运行。每个母单作为独立 episode 逐时点因果回放，回放前引擎会重新加载策略并调用 `initialize(config)`。母单场景仅依据开盘前先验规则构造，不含任何未来行情信息；评估时会同时考察全样本、大单档以及冲击系数同步放大的高冲击压力情景。

## 标准 60 秒 TWAP 基准

基准策略实现见 `/opt/level2-starter/model.py`。在 `[start_ms, end_ms)` 内按 `60,000 ms` 槽位均匀分配目标股数，在每个槽位首步及最后 1 分钟内提交主动 `IOC` 限价单。保护限价相对对手方一档价加减保护幅度，常规槽 `25 bps`、末分钟 `60 bps`，再按最小变动价位 `0.01 CNY` 外扩并截断至涨跌停范围，并严格遵守申报步长、零股清尾、资金、T+1 与参与率约束。

## A 股柜台与动作校验规则

引擎在 `[start_ms, end_ms)` 内每 `10,000 ms` 调用一次 `on_step`，所有下单与撤单均经过 `50 ms` 传输延迟后生效。到达 `end_ms` 后不再接受新单，所有未成交挂单自动撤销。

单步最多提交 `8` 个动作，超出部分直接计为拒单。合法动作须同时满足以下条件，违反任意一项均计为违规拒单：

1. 方向与标识：`parent_id` 与当前母单一致；下单时 `side` 与母单方向一致，`time_in_force` 属于 `"IOC"`、`"DAY"` 或 `"GTC"`。
2. 涨跌停价格：`limit_price` 为有限正数，经 Python `round(price, 2)` 舍入至 `0.01 CNY` 后位于 `[lower_price_limit, upper_price_limit]` 内；涨跌停幅度为主板 10%、ST 股 5%、创业板与科创板 20%。
3. 申报数量与零股清尾：`qty` 为正整数且不超过当前未承诺剩余量 `target_qty - filled_qty - open_qty`。常规申报须满足 `qty >= min_order_qty` 且 `(qty - min_order_qty) % quantity_step == 0`，其中主板与创业板最小 `100` 股、步长 `100` 股，科创板 `68.SH` 最小 `200` 股、步长 `1` 股。当卖出母单的 `allow_odd_lot_sell_clear` 为真时，若剩余未承诺量小于 `min_order_qty`，或一次性申报全部剩余未承诺量含除权送配产生的零股尾数，允许按精确剩余股数申报清空。
4. 参与率与进度额度：截至当前步的累计允许承诺量取两项的较大值：窗口内已观测市场成交量的 `25%` 加上 `4 * min_order_qty` 保底，以及线性进度追赶上限 `ceil(target_qty * min(1.0, 1.35 * elapsed_frac))`，其中 `elapsed_frac = (ts_ms - start_ms + 10000) / (end_ms - start_ms)`。扣减已成交量与在途挂单量，并与剩余未承诺量取小，即得 `available_participation_qty`。同一步内多笔下单累加扣减该额度。
5. T+1 与资金冻结：卖出时 `qty + open_qty <= sellable_qty`，当日买入不增加可卖量，未撤被动卖单持续占用可卖额度。买入时须满足 `qty * limit_price * (1 + (1.5 + 0.1) / 10000) + 1.50 <= available_cash`，其中 `available_cash` 已扣减所有在途买单的预留金额、规费及单笔最低佣金；同一步内多笔买单按提交顺序实时扣减已成交现金并累加在途预留资金。
6. 撤单与传输竞态：撤单须指定当前在途的 `order_id`。若某笔合法挂单恰好在撤单 `50 ms` 传输延迟内自然成交，引擎将该撤单记为 `late_cancel_noops` 正常竞态，不计入违规拒单；撤销不存在或已撤销的 `order_id` 计入违规拒单。

## 撮合、深度消耗账本与市场冲击

在生效时刻 `eff_ms = min(end_ms, ts_ms + 50)`，引擎先推进区间内被动挂单撮合与状态衰减，再处理当步动作。

### 主动吃单与单次深度消耗账本

记生效时刻对手盘十档有效可用总深度为 $D_{\text{opp}} = \max(100, \sum_{k=1}^{10} d_k)$，当前暂态冲击池为 $I_{\text{temp}}$，累计持久冲击为 $I_{\text{perm}}$，单位均为 bps。引擎将受累计冲击偏移后的对手盘档位价先截断至涨跌停范围，即买单取 $\min(\text{upper\_price\_limit},\; p_k \cdot (1 + (I_{\text{temp}} + I_{\text{perm}})/10000))$、卖单取 $\max(\text{lower\_price\_limit},\; p_k \cdot (1 - (I_{\text{temp}} + I_{\text{perm}})/10000))$；当买单 `limit_price` 不低于该值、卖单不高于该值时，按价格优先逐档消耗十档内可用深度；涨跌停单边无对手盘时不可主动成交。

单档吃单量为 $q$ 时，该档实际成交价附加瞬时凸深度滑点与累计冲击：

$$I_{\text{exec}} = I_{\text{temp}} + I_{\text{perm}} + 0.65 \times 14.0 \times \left(\frac{q}{D_{\text{opp}}}\right)^{0.85}$$

买单成交价按 $p_k (1 + I_{\text{exec}}/10000)$ 计算并截断至 `upper_price_limit`，卖单按 $p_k (1 - I_{\text{exec}}/10000)$ 计算并截断至 `lower_price_limit`。已被消耗的档位股数记入单次深度消耗账本，随时间按时间常数 `30 s` 指数恢复 `exp(-dt / 30)`，防止连续快照重复消耗同一份静态盘口。

若单笔下单的主动成交量 $q_{\text{aggr}} > 0$，事后更新冲击状态：

- 暂态冲击池累加 $\Delta I_{\text{temp}} = 14.0 \times (q_{\text{aggr}} / D_{\text{opp}})$，随时间按时间常数 `45 s` 指数衰减 `exp(-dt / 45)`。
- 持久冲击累加 $\Delta I_{\text{perm}} = 18.0 \times (q_{\text{aggr}} / V_{\text{prior}})$，在窗口内持久保留。
- 单笔主动下单的突发冲击按 $14.0 \times (q_{\text{aggr}} / D_{\text{opp}})^{0.85} + \Delta I_{\text{perm}}$ 逐笔记录并取全母单最大值。

### 保守 FIFO 被动挂单模型

`time_in_force` 为 `"IOC"` 的未成交余量立即撤销；`"DAY"` 或 `"GTC"` 的未成交余量挂入限价簿。引擎对沪深统一采用保守 FIFO 先序队列假设：

- 初始队前量 `queue_ahead` 取入簿时刻同侧所有不劣于 `limit_price` 档位的有效可见深度之和，且不因市场撤单缩减。若挂单价处于点差内部、无同侧不劣于该价的可见档位，保守赋予同侧一档深度的 `65%` 且不少于 `3 * min_order_qty`，禁止零队列虚拟插队。
- 在后续时间区间内，只有对手方真实主动成交，即买挂单对应卖方主动 `'S'`、卖挂单对应买方主动 `'B'`，且经累计持久冲击调整后的成交价 $p_{\text{tr}} (1 + s \cdot I_{\text{perm}} / 10000)$ 触及或穿过 `limit_price` 时才触发撮合。
- 成交量须先耗尽 `queue_ahead`，溢出部分按同价 `0.35`、穿价 `0.60` 的捕获率成交，成交价为挂单价 `limit_price`。
- 被动成交附加 `0.65x` 持久冲击，即 $\Delta I_{\text{perm}} = 0.65 \times 18.0 \times (q_{\text{pass}} / V_{\text{prior}})$；穿价成交另附加 `0.35x` 逆向选择暂态冲击 $\Delta I_{\text{temp}} = 0.35 \times 14.0 \times (q_{\text{pass}} / D_{\text{opp}})$，此处对手盘有效深度下限为 `500`，无有效盘口时取 `5000`。

## 规费与含费执行成本

A 股机构席位规费按如下标准计收：

- 佣金：每笔有成交的子委托单按其累计成交金额核收 $\max(1.50\text{ CNY},\; 1.5\text{ bps} \times \text{notional})$。同一笔被动挂单分多次部分成交共享该单一次 `1.50 CNY` 最低佣金门槛；拆分过多极小成交子单会显著推高最低佣金损耗。
- 过户费：双边按成交额收取 `0.1 bps`。
- 印花税：仅卖出单向按成交额收取 `5.0 bps`。

到达 `end_ms` 时，若存在未完成股数 $Q_r = Q - \sum_j q_j$，按窗口末有效终端价，优先双边中间价，其次单边报价或末笔成交价，叠加累计持久冲击的有效终端价 $P_{\text{term}}^{\text{eff}} = P_{\text{term}} (1 + s \cdot I_{\text{perm}} / 10000)$ 估值，并附加 `35.0 * (Q_r / Q)` bps 的未完成惩罚。全母单含费执行成本（Implementation Shortfall）定义为：

$$C_{\text{bps}} = 10000 \times \frac{s \cdot \left(\sum_j q_j p_j + Q_r P_{\text{term}}^{\text{eff}} - Q P_0\right) + \text{fees}}{Q P_0} + 35.0 \times \frac{Q_r}{Q}$$

其中买入 $s = +1$、卖出 $s = -1$。候选策略相对标准 60 秒 TWAP 的成本改善记为 $\Delta C = C_{\text{TWAP}} - C_{\text{candidate}}$，正值表示执行成本更低。
