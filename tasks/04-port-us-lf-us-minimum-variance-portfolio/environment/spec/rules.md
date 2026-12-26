# 交易撮合、组合约束与校验规则

每次回放从空仓以及新创建的 `CovarianceEstimator`、`PortfolioBuilder` 实例开始，按交易日连续推进。以下规则同时用于公开自检与独立评分。

## 决策、撮合与结算时序

对每个决策日 `day_id = t`：

1. 信息边界：策略只能访问 `day_id <= t` 的 `HistoryView`，以及当日收盘执行上一笔指令后的实际持仓权重 `prev_weights`、当日交易状态 `status` 和流动性指标 `adv20`。
2. 权重生成：在 `day_id = t` 盘后依次调用 `fit_and_estimate` 与 `generate_weights`，输出面向 `t + 1` 执行的目标权重字典 `w_target`。
3. 漂移与撮合，`day_id = t + 1` 收盘：若已有持仓，先按 `t + 1` 日收益率 `r_{t+1}` 且缺失值按 `0.0` 处理计算盘后漂移权重：
   $$w_{i, t+1}^{\text{drift}} = \frac{w_{i, t}^{\text{actual}}(1 + r_{i, t+1})}{\max\left(1 + \sum_j w_{j, t}^{\text{actual}} r_{j, t+1},\; 10^{-6}\right)}$$
   首日初始建仓前漂移权重全为 `0`。随后按 `t + 1` 日状态执行调仓：
   - `SUSPENDED`：无法成交，实际权重被动冻结为 $w_{i, t+1}^{\text{drift}}$，不计违规。
   - `DELISTING_LAST_DAY`、`DELISTED`、`NOT_LISTED`：自动清算，实际权重置为 `0.0`。
   - `ACTIVE`：在扣除停牌被动冻结权重后的剩余预算 $B_{\text{rem}} = \max(0,\; 1.0 - \sum_{j \in \text{SUSPENDED}} w_{j, t+1}^{\text{actual}})$ 内，按 `ACTIVE` 标的的目标权重比例缩放至满仓；若 `ACTIVE` 目标权重和不超过 $10^{-12}$，则在全部 `ACTIVE` 标的间等权分配剩余预算。
4. 换手与净收益核算，`day_id = t + 2` 收盘：
   - 单边换手率：$\text{TO}_{t+1} = \frac{1}{2}\sum_i |w_{i, t+1}^{\text{actual}} - w_{i, t+1}^{\text{drift}}|$。首日初始建仓的换手率记为 `0.0`，不扣换手成本，也不计入全期平均换手。
   - 组合毛收益：$R_{p, t+2}^{\text{gross}} = \sum_i w_{i, t+1}^{\text{actual}} \cdot r_{i, t+2}$，缺失收益按 `0.0` 计。
   - 扣费后净收益：$R_{p, t+2}^{\text{net}} = R_{p, t+2}^{\text{gross}} - 0.0005 \cdot \text{TO}_{t+1}$，单边交易成本固定为 5 bps，`long_only` 模式无融券成本。

## 逐日目标权重约束

除全期换手上限外，目标权重均依据决策日 `t` 当时可得信息逐日校验，须同时满足以下全部约束：

| 约束项 | 规则与容差 |
| --- | --- |
| 数值合法性 | 返回值必须为 `dict[str, float]`，所有键必须属于 `universe_ids`，所有权重必须为有限浮点数，禁止 `NaN`/`Inf`；未列出的标的按 `0.0` 处理 |
| 不可交易标的清零 | 决策日状态为 `DELISTED`、`DELISTING_LAST_DAY` 或 `NOT_LISTED` 的标的，须满足 $\lvert w_i \rvert \le 10^{-6}$ |
| 停牌持仓维持 | 决策日状态为 `SUSPENDED` 的标的，须维持原持仓 $\lvert w_i - w_{i,\text{prev}} \rvert \le 10^{-5}$，未持仓的停牌标的不得主动建仓 |
| 流动性门槛 | 决策日状态为 `ACTIVE` 且 `ADV20 < 5,000,000` 美元的标的，仅允许减仓、清仓或保持不变，禁止 $\lvert w_i \rvert > \lvert w_{i,\text{prev}} \rvert + 10^{-5}$ 或 $w_i \cdot w_{i,\text{prev}} < -10^{-9}$；对已有旧仓的低流动性标的清仓时，应将数值噪声截断至 `0.0`，避免微小负值触发符号翻转违规 |
| 非负满仓 | $w_i \ge -10^{-5}$，且 $\left\lvert \sum_i w_i - 1.0 \right\rvert \le 10^{-4}$ |
| 单股权重上限 | $w_i \le \max\left(0.02,\; \mathbb{I}(\text{status}_t = \text{SUSPENDED}) \cdot \lvert w_{i,\text{prev}} \rvert\right) + 10^{-5}$；停牌旧仓因漂移超 `0.02` 时豁免上限检查 |

`ADV20` 的计算口径为：取决策日 `t` 及之前最多 20 个交易日中，状态为 `ACTIVE` 或 `DELISTING_LAST_DAY` 的有效交易日的 `dollar_volume` 算术平均；若窗口内无有效交易日则为 `0.0`。候选程序可直接读取 `state["adv20"]`。

## 全期换手上限与评价指标口径

全评估期剔除首日建仓后，年化平均单边换手率为 $\text{TO}_{\text{ann}} = \text{mean}(\text{TO}_{2..T}) \times 252$，上限为 `12.0`，容差 `1e-6`，即 1200%。

组合实现年化波动率按全评估期扣费后日度净收益序列的样本标准差年化计算：

$$\sigma_{\text{cand}} = \text{std}(R_p^{\text{net}},\; \text{ddof}=1) \cdot \sqrt{252}$$

## 因果扰动与确定性检查

程序必须满足严格因果性与确定性：在探测窗口之后扰动未来行情的收益率、收盘价与成交额，并在干净隔离进程中重新回放探测窗口时，探测窗口内任意决策日生成的目标权重与原始回放的最大绝对误差须不超过 `1e-8`。
