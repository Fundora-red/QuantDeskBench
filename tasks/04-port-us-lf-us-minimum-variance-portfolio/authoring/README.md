# 美股最小方差组合 · 设计说明

[正式题面](../instruction.md) · [数据说明](../environment/data/input_files/README.md) · [交易与持仓规则](../environment/spec/rules.md)

## 任务设计

本题研究风险估计能否改善真实约束下的组合表现。非负满仓限制了通过持有现金降低波动的做法。持仓上限、流动性限制和交易成本使研究者必须同时处理协方差估计误差和调仓代价。

## 数据构造

[匿名化日频面板](../environment/data/input_files/README.md) 包含 498 只股票、1,747 个交易日，共 870,006 行。股票使用跨日稳定的匿名编号，交易日以连续整数表示，价格按每只股票首次有效的复权收盘价缩放至 100。状态和缺失值约定见[字段字典](../environment/spec/data_dictionary.md)。

[准备脚本](prepare_data.py) 校验完整面板摘要，按[开发配置](public_meta.json)截取前 1,258 日，共 626,484 行。独立评估决策日为第 1,257–1,745 日，对应收益日为第 1,259–1,747 日。首个评估决策日早于开发期末，是因为决策到收益结算间隔两天。

## 参考方法

[协方差估计器](../solution/cov_estimator.py) 用最长 504 日的标准化收益估计收缩相关矩阵，另用最长 252 日的数据估计波动率。分开估计可让相关结构使用较长历史，同时保留近期风险变化。[组合构建器](../solution/portfolio_builder.py) 在方差目标中加入权重变动惩罚，并为停牌持仓预留预算。

## 评分设计

每个决策日只能读取截至当日的信息。次日收盘调仓，再下一日结算净收益。初次建仓免成本，之后按单边换手扣除 5 个基点。评分先检查因果性与组合约束，再用同一组收益日计算相对降波幅度。

| 对照组合 | 权重 | 主要比较内容 |
|---|---:|---|
| 60 日逆波动率 | 25% | 个股波动率估计 |
| 126 日低 Beta | 25% | 对市场共同波动的暴露 |
| 日频 Ledoit–Wolf 最小方差组合 | 50% | 利用协方差优化的增量效果 |

[评分函数](../tests/engine.py) 对每条基线分别计算「基线波动率减候选波动率，再除以基线波动率」，按[各自参数](../tests/scoring_anchors.json)做平滑映射后加权。映射中点和尺度不同，不能先平均三条基线的波动率。

## 难点与常见错误

- 用当天收盘后生成的权重赚取当天收益，会产生前视偏差。
- 把目标权重当作已成交持仓，会漏掉停牌冻结、退市清算和价格漂移。
- 频繁求解可能降低估计方差，却因换手过高触发约束或增加成本。

## 局限与复现条件

完整面板已公开，属于固定复现集。作答环境仅提供开发期，评测器按日传入可见历史。正式比较需固定[评估区间](../data/private/eval_plan.json)、基线和求解器版本。开发自检仅报告约束与组合表现，最终分数由[独立评分器](../tests/score.py)计算。

## 作者工具与实验记录

**当前版本使用 498 只股票和三条固定基准组合。** 组合必须非负满仓，单股权重上限为 2%，过去 20 日平均日成交额低于 500 万美元时不得增仓，年化单边换手上限为 12 倍。独立评分器还会扰动未来行情，检查探测窗口内目标权重的最大差异是否超过 `1e-8`。下列作者工具只运行随包提供的固定策略，不能代替对外部提交的隔离评测。

### 复现入口

使用 Python 3.12，在任务根目录安装 [Python 依赖](../environment/requirements.txt)。以下命令直接读取随仓分区，开发对照仅加载开发期记录，无需私有镜像。中间报告请保存在仓库外。

```bash
python3 -m pip install -r environment/requirements.txt
python3 -B authoring/audit_split.py
bash authoring/reproduce.sh > /tmp/minvar-development.json
python3 -B authoring/reward_audit.py < /tmp/minvar-development.json
bash authoring/check_frozen.sh > /tmp/minvar-evaluation.json
bash authoring/audit_split.sh
```

| 入口 | 用途 |
|---|---|
| [prepare_data.py](prepare_data.py) 与 [public_meta.json](public_meta.json) | 维护者用 `--panel <原始面板> --out <新目录>` 生成公开和私有数据分区及其元数据 |
| [audit_split.py](audit_split.py) | 核对两个分区的摘要、股票日唯一性、状态集合、交易日连续性和决策日与收益日的对应关系 |
| [research.py](research.py) 与 [compare.py](compare.py) | 实现 15 个固定策略，调用当前评分器的三条基线，比较同一收益窗口的波动率、换手和得分贡献 |
| [reproduce.sh](reproduce.sh) | 运行全部开发期对照，将汇总 JSON 写入标准输出 |
| [check_frozen.sh](check_frozen.sh) | 对评估期的 LW、EWMA、Oracle 三个固定策略做诊断，不调参 |
| [reward_audit.py](reward_audit.py) | 从标准输入读取汇总报告，独立核算降波比例、分项映射和总分，无需再次回放 |
| [audit_split.sh](audit_split.sh) | 校验切分，在评估期运行全组策略并检查得分分解。这一步会回测，仅供作者复核 |

研究对照涵盖等权、逆波动率、低波动、低 Beta、样本协方差、不同窗口的收缩估计、指数加权、主成分、多尺度模型及混合策略。可用 `python3 -B authoring/research.py --split development --methods LW Oracle` 单独比较两种方法。策略进度写入标准错误；JSON 中的 `baseline_vols` 是同一窗口的三条基线波动率，`methods` 记录各策略的结果。若策略违反约束，先查看 `reason`。
