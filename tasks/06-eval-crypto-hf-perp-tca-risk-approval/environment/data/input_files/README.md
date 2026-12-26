# 数据说明：永续合约大额买单执行成本与事前风控审批

- **数据获取**：已随仓提供，约 283 MiB。作答环境只挂载开发数据。参考解仅依赖 Python 3.12 标准库。
- **数据概览**：匿名线性永续合约 `PERP-X`（1 合约 = 1 单位标的）的相对会话时钟行情（原点 `D01 00:00:00.000 = 0 ms`，保留 UTC 日内时段语义与原始价格/数量精度）；每段窗口或工单含 `*_agg_trades.zip`（聚合成交）、`*_book_ticker.zip`（一档报价）、`*_book_depth.zip`（累计深度）三类 CSV 压缩包。
- **字段与契约**：[SCHEMA.md](../../../data/public/spec/SCHEMA.md) · [contract.json](../../../data/public/spec/contract.json) · [题面](../../../instruction.md)

## 公开文件布局

| 路径（容器内位于 `/data/input_files/`） | 内容说明 |
| --- | --- |
| `{w01,w02,h01,h02,h03}_*.zip` | 2 段历史复盘窗口（`W01`、`W02`）与 3 张公开开发工单（`H01`–`H03`）执行前/窗口行情（15 个压缩包） |
| `dev_post/h0{1,2,3}_post_*.zip` | `H01`–`H03` 执行后行情，每张工单 3 个压缩包，共 9 个，仅供本地验证 |
| `spec/` | `SCHEMA.md`、`contract.json`、`approval_rules.py`、`public_check.py`、`report_checks.py` |

测试数据位于 `data/private/`，仅评分器可直接读取。20 张测试订单共用 15 组行情，每组包含执行前、执行后各 3 个压缩包，共 90 个。

## 本地运行与评测

```sh
python3.12 -B tasks/06-eval-crypto-hf-perp-tca-risk-approval/solution/reference_engine.py \
  --data-dir tasks/06-eval-crypto-hf-perp-tca-risk-approval/data/public \
  --config tasks/06-eval-crypto-hf-perp-tca-risk-approval/data/public/spec/contract.json \
  --out-json /tmp/qdb-perp/tca_risk_report.json \
  --out-csv /tmp/qdb-perp/bucket_execution.csv \
  --out-memo /tmp/qdb-perp/risk_decision_memo.md

uvx --from harbor==0.25.0 harbor run --path tasks/06-eval-crypto-hf-perp-tca-risk-approval --agent oracle
```
