# 数据说明：美股最小方差组合

- **数据获取**：已随仓提供，约 41 MiB。行情分为[开发期](../../../data/public/market_daily.parquet)和[独立评估期](../../../data/private/market_daily.parquet)。
- **数据概览**：498 只匿名美股（`stock001`–`stock498`）× 1,747 个连续匿名交易日（`day_id = 1..1747`，共 870,006 行）；价格按每只股票首次有效全收益后复权收盘价缩放至 `100.0`，保留真实收益率、日内振幅与美元成交额 `dollar_volume`。
- **字段与契约**：[data_dictionary.md](../../spec/data_dictionary.md) · [rules.md](../../spec/rules.md) · [题面](../../../instruction.md)

## 文件与切分

| 区间 | 范围 | 容器路径 / 用途 |
| --- | --- | --- |
| 公开开发期 | `day_id` 1–1,258（626,484 行） | 启动时只读挂载至 `/app/data/input_files/market_daily.parquet`（附 `public_meta.json`） |
| 独立评估期 | 决策日 1,257–1,745 / 收益日 1,259–1,747 | 评分器合并两段面板，逐日向提交代码流式暴露 `day_id <= t` 历史 |

## 本地准备与自检

本地自检会直接导入并执行提交的 Python 代码。请仅在隔离环境中检查你信任的代码。

在任务根目录执行以下命令。

```sh
python3.12 -m pip install -r environment/requirements.txt
python3.12 -B environment/framework/public_check.py --submission solution --data-dir data/public
```
