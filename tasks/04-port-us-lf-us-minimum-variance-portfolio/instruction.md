# 美股最小方差组合

## 任务目标

基于匿名化的美股日频量价面板，使用每个交易日当时可获得的数据估计股票风险，并计算当日的投资组合权重（相同输入须产生相同结果），构建非负满仓的最小波动率组合，满足 $\sum_i w_i = 1,\; w_i \ge 0$。在满足单股权重上限、流动性门槛、停牌被动冻结、退市清算和换手上限的前提下，尽量降低实际可成交组合的扣费后实现年化波动率。风险估计与建模方法不限。

## 输入与规格

以下路径在容器内只读提供：

- `/app/data/input_files/`：公开开发数据，含 `market_daily.parquet` 与 `public_meta.json`。
- `/app/spec/data_dictionary.md`：输入文件清单、B2 级匿名化口径、字段字典、状态编码及 `HistoryView` 接口说明。
- `/app/spec/rules.md`：逐日撮合与漂移公式、停牌与退市处理、换手与成本核算、逐日约束容差及因果复核细则。
- `/app/spec/output_spec.md`：提交目录合规要求、类与方法签名、`state`/`constraints` 结构及最小合法示例。
- `/app/framework/`：自检脚本 `public_check.py`、回测引擎 `engine.py` 与结构化契约 `contract.json`。
- `/app/starter/`：最小等权模板，含 `cov_estimator.py` 与 `portfolio_builder.py`。

隔离回放沙箱仅挂载 `/app/submission/`，不提供 `/app/spec/`、`/app/framework/`、`/app/starter/` 与 `/app/data/input_files/`。候选程序运行期不得导入或读取这些目录中的文件，数据与约束一律通过方法参数获取；如需读取提交目录内辅助文件，应基于 `__file__` 相对定位。

## 核心规则与口径

- 每次回放从空仓和新建实例开始，决策日 `t` 仅可读取 `day_id <= t` 的历史视图与当日状态。可在公开开发数据上自由训练与本地验证，公开自检评估起点见 `public_meta.json` 的 `public_eval_start_day_id`。
- 禁止按日期序号、股票编号或特定事件查表交易，不得逐段套用事后最优参数，也不得对公开期时长、日期序号、窗口数或统计量做硬编码假设。
- 撮合与约束：`t` 日盘后输出下一交易日目标权重，`t + 1` 收盘按当时状态撮合并处理停牌冻结与退市清算，`t + 2` 收盘结算净回报，单边换手成本 5 bps，首日建仓免换手成本。须满足非负满仓、单股上限、不可交易标的清零、停牌维持原仓、低流动性标的限增仓与全期年化换手上限；完整公式与容差见 `/app/spec/rules.md`。

## 交付要求与自检

最终代码提交至 `/app/submission/`，必须包含 `cov_estimator.py` 与 `portfolio_builder.py`，分别定义 `CovarianceEstimator.fit_and_estimate` 和 `PortfolioBuilder.generate_weights`，且相同输入须产生相同结果；文件白名单、体积限制及完整签名见 `/app/spec/output_spec.md`。

本地自检会直接执行提交的 Python 代码。请仅在隔离环境中运行可信代码。以下命令检查开发期的逐日权重、换手约束和实际年化波动率。

```bash
python3 /app/framework/public_check.py --submission /app/submission
```

## 运行环境

- 工作目录：`/app`
- 已安装依赖：Python 3.12、`numpy`、`scipy`、`pandas`、`pyarrow`、`scikit-learn`、`cvxpy` 以及 `OSQP`、`CLARABEL` 求解器
- 网络与隔离：无网络，固定 `PYTHONHASHSEED=0`，运行期需合理控制单次回放耗时
