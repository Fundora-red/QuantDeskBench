# 提交格式与接口规范

最终代码提交至 `/app/submission/`，提交目录与运行接口须满足以下全部要求：

## 提交目录合规要求

- 目录本身及内部所有文件和子目录均不得为符号链接，仅允许常规文件，校验时忽略 `__pycache__` 目录。
- 必须包含 `cov_estimator.py` 与 `portfolio_builder.py`，可按需附带其他辅助模块。
- 允许的文件扩展名仅限 `.py`、`.json`、`.txt`、`.md`。
- 文件总数不超过 `64` 个，总大小不超过 `10 MiB`，即 `10,485,760` 字节。
- 相同输入须产生相同结果；若使用随机数，须在代码内部固定随机种子。

## 接口签名与参数结构

### 1. `/app/submission/cov_estimator.py`

必须定义类 `CovarianceEstimator` 并实现 `fit_and_estimate` 方法：

```python
class CovarianceEstimator:
    def fit_and_estimate(
        self,
        history,
        day_id: int,
        universe_ids: list[str],
    ) -> dict:
        ...
```

其中 `history` 为截至 `day_id` 的只读 `HistoryView` 对象，属性与方法见 `data_dictionary.md`；`day_id` 为当前决策日序号 `t`，`universe_ids` 为有序股票编号列表。返回值结构由候选程序自行定义，原样传入同日的 `generate_weights`。

### 2. `/app/submission/portfolio_builder.py`

必须定义类 `PortfolioBuilder` 并实现 `generate_weights` 方法：

```python
class PortfolioBuilder:
    def generate_weights(
        self,
        cov_output: dict,
        state: dict,
        constraints: dict,
    ) -> dict[str, float]:
        ...
```

`state` 字典包含以下四个键：

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `day_id` | `int` | 当前决策日序号 `t` |
| `prev_weights` | `dict[str, float]` | 上一交易日收盘执行后的实际持仓权重 |
| `status` | `dict[str, str]` | 决策日 `t` 各股票的状态字符串 |
| `adv20` | `dict[str, float]` | 决策日 `t` 各股票的过去 20 日有效日均美元成交额 |

`constraints` 字典由回测引擎运行时下发，数值与 `/app/framework/contract.json` 一致，包含 `mode`、`max_abs_weight`、`gross_exposure_target`、`net_exposure_min`、`net_exposure_max`、`min_adv20_usd`、`tc_bps_one_way`、`short_borrow_bps_annual`、`max_annual_turnover_one_way`、`weight_sum_tol`、`bound_tol`、`net_tol`、`adv_window`。

返回值必须为 `dict[str, float]`，键为 `universe_ids` 中的股票编号，值为有限浮点数；未出现的标的按 `0.0` 处理。隔离回放进程通过 JSON 协议回传权重，因此返回值不能包含 `NaN`/`Inf`，且单日响应体不得超过 `1 MiB`。

## 最小合法示例

`/app/starter/` 提供了可运行的等权模板，核心接口结构如下：

```python
# cov_estimator.py
class CovarianceEstimator:
    def fit_and_estimate(self, history, day_id: int, universe_ids: list[str]) -> dict:
        return {"day_id": day_id, "stock_ids": universe_ids}


# portfolio_builder.py
class PortfolioBuilder:
    def generate_weights(self, cov_output: dict, state: dict, constraints: dict) -> dict[str, float]:
        sids = cov_output["stock_ids"]
        st = state["status"]
        adv = state["adv20"]
        prev_w = state["prev_weights"]
        min_adv = float(constraints["min_adv20_usd"])

        w = {s: 0.0 for s in sids}
        frozen_sum = 0.0
        tradable = []
        for s in sids:
            if st[s] == "SUSPENDED":
                w[s] = float(prev_w.get(s, 0.0))
                frozen_sum += w[s]
            elif st[s] == "ACTIVE" and float(adv[s]) >= min_adv:
                tradable.append(s)

        rem = max(0.0, 1.0 - frozen_sum)
        if tradable:
            wt = rem / len(tradable)
            for s in tradable:
                w[s] = wt
        return w
```
