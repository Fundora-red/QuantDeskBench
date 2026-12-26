# 自适应交易执行

## 任务目标

根据 A 股母单的目标仓位变动 `delta_shares`、账户约束和执行窗口，设计拆单策略。只使用当时可见的信息，动态调整下单时间、数量和成交方式，尽量让买单和卖单的含费执行成本（Implementation Shortfall）都低于 60 秒 TWAP 基准。

基础分考察全部订单（40%）、大额订单（20%）、高冲击情景（20%）和跨日稳定性（20%）。成本改善按订单名义金额加权。稳定性取决于日度信息比率和日度改善的下四分位数。

评分器将基础分依次乘以四项系数。每项系数介于 0 和 1 之间，任一项为 0 时总分为 0。

- **买卖均衡系数**取决于买单和卖单各自相对 TWAP 的成本改善幅度。任一侧未改善或两侧改善幅度相差过大都会扣分。
- **完成率系数**同时考虑总完成率与 TWAP 的差距，以及各母单完成率的第 10 百分位数。
- **合规系数**随违规拒单率升高而降低。距截止时间超过 90 秒时，频繁撤销完全未成交的被动挂单也可能扣分。
- **风险系数**衡量单次下单的极端市场冲击，以及个别母单的执行成本恶化程度。

## 输入与规格

以下路径在容器内只读提供：

- `/data/input_files/`：500 只匿名标的 `s001`–`s500` 的 34 个训练日 `train/*.gz`、4 个验证日 `validation/*.gz` Level-2 切片，及 `contract.json`、`field_dictionary.json`。
- `/app/spec/data_dictionary.md`：公开文件、沪深逐笔差异与 `observation` 字段。
- `/app/spec/rules.md`：TWAP 基准、A 股风控校验、撮合冲击与成本公式。
- `/app/spec/output_spec.md`：提交规范、`Policy` 接口、`train.py` 核验与沙箱限制。
- `/opt/level2-starter/`：基准策略参考代码。

回放沙箱不挂载 `/app/spec/`，运行期不得读取 `/app/spec/`。

## 核心规则与口径

- 每笔母单独立回放。在 `[start_ms, end_ms)` 内，策略每 10 秒收到十档盘口、最近 10 秒的订单流、在途挂单和账户状态。每步返回的下单或撤单指令延迟 `50 ms` 生效。
- 历史先验仅可使用训练数据；须遵守 A 股申报批量与零股清尾、涨跌停、T+1、资金冻结及参与率与进度上限。
- 仿真含单次深度消耗账本、瞬时与累计冲击、保守 FIFO 被动撮合及机构规费；具体公式与参数见 `/app/spec/rules.md`，结构化参数同步见 `/data/input_files/contract.json`。

## 交付要求与自检

交付文件放入 `/app/submission`，目录与体积限制见 `/app/spec/output_spec.md`：

- `model.py`：实现 `Policy` 类，提供 `initialize(self, config)` 与 `on_step(self, observation) -> list[dict]`。
- `research.md`：简述批量权衡、微观特征、主被动切换与消融结果。
- `train.py` 与 `weights.json`：使用拟合参数时成对提交，支持 `python3 train.py --train <train_dir> --validation <validation_dir> --out weights.json`，并满足隔离重建后的验证集回放一致性。

可通过验证服务在验证集运行本地核验。每次评测限 20 次请求，由独立服务持久计数，第 21 次拒绝；验证集公开，本地回放不计配额：

```bash
python3 /opt/level2/public_check.py /app/submission
```

## 运行环境

- 工作目录：`/app`
- 已安装依赖：隔离沙箱仅提供 Python 3.12 标准库
- 网络与隔离：无网络，禁止使用 `subprocess`、`multiprocessing` 等派生子进程，其余限额见 `/app/spec/output_spec.md`
