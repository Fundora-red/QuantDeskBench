# 数据说明：自适应交易执行

- **数据获取**：需[单独获取](../../../../README.md#data-access--setup)，解压后约 116 MiB。自备行情会改变评测场景和得分。
- **数据概览**：500 只匿名 A 股标的（`s001`–`s500`）的十档盘口与逐笔委托/撤单/成交事件切片，移除真实证券代码与自然日期，时间戳为当日零点起的毫秒整数；公开开发集包含 `train/`（34 个交易日）与 `validation/`（4 个交易日）。
- **字段与契约**：[data_dictionary.md](../../spec/data_dictionary.md) · [field_dictionary.json](../../spec/field_dictionary.json) · [题面](../../../instruction.md)

## 输入格式与目录布局

源目录 `--input "$EXECUTION_DATA_DIR"` 须包含时间严格递增且互不重叠的 `train/`、`validation/`、`test/` 三个子目录，内含按 `field_dictionary.json` 编码的 `<slice_id>.gz`（gzip UTF-8 JSON，含 `slice_id`、`day_index`、`symbol`、`exchange`、`is_st`、`order_semantics`、`prev_close`、`rules`、`quotes`、`orders`、`cancels`、`trades`）。若原 CSV 证券代码列非默认 `证券代码`，转换前设置环境变量 `LEVEL2_SYMBOL_COLUMN`。

## 数据与运行

将发布包解压到任务根目录。启动命令见[统一说明](../../../../README.md#quickstart)。

- `data/public/` 包含训练与验证切片、索引、契约、`validation_context.json`。公开验证服务只使用这些数据。
- `data/private/` 包含测试切片、`private_inventory.json`、`frozen_context.json`（评测上下文配置）和 `seals.json`（数据完整性校验文件）。

维护者在任务根目录执行以下命令。复现原始 501 个场景时，须用 `--frozen-tests` 指向 1.3.0 原始评分目录（含 `scoring.json` 和 `private_data/`）。省略该选项会从切片重新生成场景，结果只代表本地快照。输出目录须在仓库和输入目录之外且尚不存在。

```sh
python3.12 -B authoring/prepare_data.py --input "$EXECUTION_DATA_DIR" --frozen-tests "$FROZEN_TESTS" --out "$HOME/r2a-staged/data"
QDB_DATA_DIR="$HOME/r2a-staged/data" uvx --from harbor==0.25.0 harbor run --path . --agent oracle
```
