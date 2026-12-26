# 数据说明：A 股百因子筛选与线性选股

- **数据获取**：需[单独获取](../../../../README.md#data-access--setup)，解压后约 4.21 GiB。自备数据须符合下方表结构。
- **数据概览**：全市场 A 股匿名日截面 Parquet（主键 `(date, instrument)`，按 4 位交易日序号命名）；公开历史期覆盖第 `0001.parquet`–`0808.parquet`（808 个交易日），所有前日行情与风格/行业暴露严格滞后，1 日收益最早于 `D+2` 开盘前可用。
- **字段与契约**：[题面](../../../instruction.md) · [portfolio.py](../../tools/portfolio.py) · [replay.py](../../tools/replay.py)

## 数据目录与字段

将数据包解压到任务根目录。Compose 会将下列目录以只读方式挂载到对应容器中，无需转换字段或修改配置。

| 任务目录下的路径 | 容器内路径 | 数据内容 |
| --- | --- | --- |
| `data/public/agent/` | `/data/agent/` | 公开期每日特征（`0001.parquet`–`0808.parquet`），可附带 `calendar.json` |
| `data/public/dev-market/` | `/data/dev-market/` | 同期的开盘估值数据，供 `dev_backtest.py` 使用 |
| `data/private/hidden/` | `/grader/task/hidden/` | 测试期每日特征，由验证器逐日提供 |
| `data/private/market/` | `/grader/task/market/` | 测试期撮合与估值数据，仅供验证器使用 |

- **特征截面列**：`date`、`instrument`、`factor1`–`factor100`（允许缺失）、10 列风格暴露 `style_prev_*`、32 列行业暴露 `ind_prev_*`、`prev_open`、`prev_high`、`prev_low`、`prev_close`、`prev_adj`、`prev_float_a`。
- **估值撮合列**：必需 `instrument`、`open`、`adj`；可选（须同时提供或省略）`limitup`、`limitdown`、`can_trade`。

## 运行与评分

解压后，按[快速开始](../../../../README.md#quickstart)中的步骤运行任务。[评分脚本](../../../tests/test.sh)从第 1294 个交易日开始计分，回放至第 1510 个交易日。使用自备数据复现评分时，交易日历须与脚本中指定的摘要一致。

## 本地单元测试

在仓库根目录运行以下命令，可检查年化计算、评分规则和字段校验逻辑。测试使用合成数据，无需下载数据包。

```sh
python3.12 -B -m unittest tasks/03-sig-cn-lf-a-share-linear-factor-combination/tests/test_annualization.py
```
