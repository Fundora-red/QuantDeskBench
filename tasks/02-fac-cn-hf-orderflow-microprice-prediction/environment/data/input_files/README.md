# 数据说明：A 股订单流与未来 6 秒微观价格收益率预测

- **数据获取**：需[单独获取](../../../../README.md#data-access--setup)，解压后约 1.41 GiB。请使用与任务版本 `1.4.0` 匹配的行情和评分配置。
- **数据概览**：深市 A 股盘口与逐笔订单流标准化证券日 JSON，采用匿名证券编号、交易日编号与日内毫秒时间；公开数据含 `train/`（14 个交易日 × 25 只股票）与 `validation/`（同一批股票，随后 4 个交易日，剔除 1 个无有效标签的股票交易日后共 99 个文件），观测字段包含 `ts_ms`、`session_end_ms`、`book`、`quote_age_ms`、`events`。
- **字段与契约**：[scoring.json](scoring.json) · [题面](../../../instruction.md)

## 数据布局与本地工具

将发布包解压到任务根目录后，应包含以下目录和文件（建议使用原生 Linux amd64 或 arm64 容器，避免跨架构模拟导致沙箱预检失败）：

- `data/public/` 包含 `train/`、`validation/` 和 `scoring.json`。
- `data/private/` 包含 `test/`、`inventory.json` 和 `calibration.json`。

维护者可以在任务根目录运行 `python3.12 -B authoring/assemble.py /path/to/release` 校验并准备旧版快照。无需行情数据的合成工程测试命令为 `python3.12 -B authoring/test_engineering.py`。容器运行命令见[统一说明](../../../../README.md#quickstart)。

从原始 CSV 转换时，SDK 默认使用 `证券代码` 列。源文件使用其他列名时，请设置 `LEVEL2_SYMBOL_COLUMN`，例如 `LEVEL2_SYMBOL_COLUMN=万得代码`。
