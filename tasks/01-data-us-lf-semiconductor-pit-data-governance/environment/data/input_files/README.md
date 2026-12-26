# 数据说明：半导体财报 XBRL 治理、时点重建与经营预测

- **数据获取**：已随仓提供，约 51 MiB。作答环境只能读取训练数据和字段说明。
- **数据概览**：7 家美股半导体 SEC 申报主体的完整 10-Q/10-K XBRL/iXBRL 原件及清洗后的公司 IR 公告正文，按美东披露可用时点（`YYYY-MM-DD HH:MM:SS`）严格切分；公开训练期覆盖 2015–2021 年（116 份完整申报、158 份去重公告正文），测试期覆盖 2022–2025 年（93 份完整申报、116 份去重公告正文）。
- **字段与契约**：[SCHEMA.md](../../../data/public/SCHEMA.md) · [schema.json](../../../data/public/schema.json) · [题面](../../../instruction.md)

## 随仓文件布局

| 文件 | 用途 | 路径 |
| --- | --- | --- |
| `train_raw.zip` | 公开训练原件包（约 27.4 MiB，容器内 `/data/input_files/train_raw.zip`） | `data/public/train_raw.zip` |
| `schema.json` / `SCHEMA.md` | 输出列名清单与字段契约 | `data/public/` |
| `test_raw.zip`、`raw_labels.json`、`raw_calibration.json` | 测试期原件（约 22.1 MiB）、标注（约 1.5 MiB）与校准参数 | `data/private/` |

`train_raw.zip` 与 `test_raw.zip` 均内含 `manifest.json`（`reports`、`releases`、`calendar`）与 `filings/<source_id>.gz`（gzip 压缩的原始 XML / Inline XBRL HTML）。

## 本地验证与 Harbor 运行

按[运行指南](../../../../README.md#quickstart)准备环境后，在仓库根目录运行参考解。

```sh
uvx --from harbor==0.25.0 harbor run --path tasks/01-data-us-lf-semiconductor-pit-data-governance --agent oracle
```

也可直接运行全套单元与回放测试（需安装镜像内依赖 `numpy` / `pandas` / `pyarrow` / `scipy` / `scikit-learn`）：

```sh
python3.12 -B -m unittest tasks/01-data-us-lf-semiconductor-pit-data-governance/tests/test_pit.py
```
