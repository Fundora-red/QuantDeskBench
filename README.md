<p align="center">
  <a href="https://fundora.red/en/">
    <img src="./assets/cover.svg" alt="QuantDeskBench - Fundora" width="100%" />
  </a>
</p>

<h1 align="center">QuantDeskBench</h1>

<p align="center">
  <strong>Evaluating LLM Agents on Quantitative Research and Trading Workflows</strong>
</p>

<p align="center">
  <a href="https://fundora.red/en/"><strong>Fundora</strong></a>
  &nbsp;·&nbsp;
  <a href="https://arxiv.org/abs/2611.27635v1"><strong>Technical Report</strong></a>
  &nbsp;·&nbsp;
  <a href="https://fundora.red/en/articles/quantbench/">Architecture Essay</a>
  &nbsp;·&nbsp;
  <a href="./tasks/README.md"><strong>Public Harbor Tasks</strong></a>
  &nbsp;·&nbsp;
  <a href="https://huggingface.co/datasets/Fundora-red/QuantDeskBench"><strong>Hugging Face</strong></a>
  &nbsp;·&nbsp;
  <a href="#leaderboard">Leaderboard</a>
  &nbsp;·&nbsp;
  <a href="#coverage">Coverage</a>
  &nbsp;·&nbsp;
  <a href="./README_CN.md">中文文档</a>
</p>

---

## Project Background

**QuantDeskBench** is a benchmark developed by **[Fundora](https://fundora.red/en/)** to evaluate how well LLM agents perform quantitative research and trading tasks.

Agents work with financial data, develop predictive signals, construct portfolios, and implement trading and risk-management strategies under realistic market constraints. Their solutions are evaluated using task-specific metrics, with an emphasis on out-of-sample performance and reproducibility.

The benchmark spans **5 asset classes, 12 asset domains, and 7 stages of quantitative research** across low-, medium-, and high-frequency settings. The leaderboard covers **45 tasks**, including **6 public tasks**.

QuantDeskBench expands on [Report2Alpha-Bench](paper/Report2Alpha-Bench.pdf) with a broader task set and a 0–1 scale instead of 0–100, so scores are not directly comparable.

## Leaderboard

### Overall Leaderboard

The overall score is the mean across all 45 tasks. Each stage score is the mean for that stage. All scores are rounded to four decimal places.

| Stage | Markets | Evaluated Tasks | GPT-6.3-Astra | DeepSeek V4.1 Flash |
| --- | --- | ---: | ---: | ---: |
| 1. Data Processing | US Equities, A-Shares | 6 | **0.7457** | 0.5818 |
| 2. Pricing, Factors & Signals | A-Shares, Futures, ETFs, Crypto | 17 | **0.5911** | 0.3087 |
| 3. Signal Synthesis & Forecasting | A-Shares, US Equities | 8 | **0.5805** | 0.2782 |
| 4. Portfolio Optimization & Risk Management | US Equities, A-Shares, ETFs, Crypto | 8 | **0.5024** | 0.3071 |
| 5. Execution & Market Making | A-Shares, Sector / ETFs | 4 | **0.5640** | 0.1625 |
| 6. Strategy Evaluation & Research | Crypto | 1 | **0.4753** | 0.3288 |
| 7. Quantitative Systems Engineering | Cross-Market Backtesting Infrastructure | 1 | **0.3150** | 0.1750 |
| **Total / Mean** | Multiple Assets and Research Stages | **45** | **0.5829** | 0.3239 |

### Public Task Results

Evaluation results for the six public tasks on a `[0, 1]` scale. The higher score in each row is shown in bold.

| Task | GPT-6.3-Astra | DeepSeek V4.1 Flash |
| --- | ---: | ---: |
| [Semiconductor XBRL & PIT Data Governance](tasks/01-data-us-lf-semiconductor-pit-data-governance/instruction.md) | **0.5877** | 0.4286 |
| [Six-Second Microprice Return Prediction](tasks/02-fac-cn-hf-orderflow-microprice-prediction/instruction.md) | **0.7950** | 0.3173 |
| [A-Share Linear Factor Combination](tasks/03-sig-cn-lf-a-share-linear-factor-combination/instruction.md) | **0.6325** | 0.1284 |
| [US Minimum Variance Portfolio](tasks/04-port-us-lf-us-minimum-variance-portfolio/instruction.md) | **0.7937** | 0.1754 |
| [Adaptive Order Execution](tasks/05-exec-cn-hf-adaptive-order-execution/instruction.md) | **0.7388** | 0.2277 |
| [Perpetual Futures TCA & Risk Approval](tasks/06-eval-crypto-hf-perp-tca-risk-approval/instruction.md) | **0.4753** | 0.3288 |

[Scores and task counts](results/leaderboard.json)

## Coverage

### Seven Workflow Stages

| Stage | Research and Engineering Scope | Typical Output |
| --- | --- | --- |
| 1. Data Processing | Market-data cleaning, corporate actions, calendar alignment, point-in-time financial records reconstructed by disclosure time, disclosure extraction, and multi-source reconciliation. | Auditable data and feature tables |
| 2. Pricing, Factors & Signals | Asset pricing, price/volume and fundamental factors, event and microstructure signals, and factor cleaning, neutralization, and orthogonalization. | Prices, individual factors, or signal sets |
| 3. Signal Synthesis & Forecasting | Factor selection, linear/nonlinear combinations, cross-sectional and time-series prediction, and mixed-frequency signal fusion. | Combined predictions, probabilities, or signal weights |
| 4. Portfolio Optimization & Risk Management | Covariance and risk models, portfolio optimization under trading-cost and liquidity constraints, multi-asset allocation, exposure control, and dynamic hedging. | Target holdings, portfolio weights, or hedges |
| 5. Execution & Market Making | Order scheduling, TWAP/VWAP comparisons, order submission, cancellation and fill management, routing, two-sided quoting, and intraday inventory and risk management. | Executable orders, quotes, or trading schedules |
| 6. Strategy Evaluation & Research | Performance attribution, out-of-sample diagnostics, overfitting and capacity analysis, TCA, live/backtest discrepancy analysis, and research reproduction. | Performance reports, diagnostics, and improvement plans |
| 7. Quantitative Systems Engineering | Backtesting frameworks and code audits, market-data and matching simulators, OMS/EMS, and risk-system engineering. | Working systems, code fixes, or audit findings |

### Market and Frequency Coverage

The matrix below outlines the full design scope of QuantDeskBench across **12 asset domains × 7 stages** (see the Overall Leaderboard above for the current 45 evaluated tasks). **Low and Medium Frequency** covers daily and multi-day data; **All Frequencies** covers both low/medium-frequency data and intraday minute, order-book, and tick data.

| Asset Class | Asset Domain | 1. Data Processing | 2. Pricing, Factors & Signals | 3. Signal Synthesis & Forecasting | 4. Portfolio Optimization & Risk Management | 5. Execution & Market Making | 6. Strategy Evaluation & Research | 7. Quantitative Systems Engineering |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Equities | A-Shares | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies |
| Equities | US Equities | All Frequencies | All Frequencies | All Frequencies | Low and Medium Frequency | All Frequencies | All Frequencies | All Frequencies |
| Equities | HK Equities | All Frequencies | All Frequencies | Low and Medium Frequency | Low and Medium Frequency | All Frequencies | Low and Medium Frequency | All Frequencies |
| Equities | Global Equities | Low and Medium Frequency | Low and Medium Frequency | Low and Medium Frequency | Low and Medium Frequency | All Frequencies | Low and Medium Frequency | Low and Medium Frequency |
| Indices & Funds | Sector / ETFs | All Frequencies | All Frequencies | Low and Medium Frequency | All Frequencies | All Frequencies | All Frequencies | All Frequencies |
| Indices & Funds | FOF | Low and Medium Frequency | Low and Medium Frequency | Low and Medium Frequency | Low and Medium Frequency | Low and Medium Frequency | Low and Medium Frequency | Low and Medium Frequency |
| Fixed Income & Hybrids | Bonds | All Frequencies | All Frequencies | Low and Medium Frequency | All Frequencies | All Frequencies | All Frequencies | All Frequencies |
| Fixed Income & Hybrids | Convertible Bonds | All Frequencies | All Frequencies | Low and Medium Frequency | Low and Medium Frequency | All Frequencies | Low and Medium Frequency | All Frequencies |
| Derivatives | Futures | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies |
| Derivatives | Options | All Frequencies | All Frequencies | Low and Medium Frequency | All Frequencies | All Frequencies | All Frequencies | All Frequencies |
| Macro & Emerging | FX | All Frequencies | All Frequencies | Low and Medium Frequency | All Frequencies | All Frequencies | All Frequencies | All Frequencies |
| Macro & Emerging | Crypto | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies | All Frequencies |

## Quickstart

### 1. Repository Check & Synthetic Tests (No External Data Needed)

From the repository root, use Python 3.12 to validate repository integrity and run the synthetic Microprice unit tests. These checks verify packaging and core logic only and **do not produce leaderboard scores**:

```sh
python3.12 -B verify.py
python3.12 -B tasks/02-fac-cn-hf-orderflow-microprice-prediction/authoring/test_engineering.py
```

### 2. Run a Bundled Example Task

Tasks **01, 04, and 06** include their datasets. Install Docker with Compose v2 and BuildKit, plus uv for `uvx`. With Homebrew, run `brew install uv`.

Run the reference solution for task 01 from the repository root. The first run may need network access to download tools, images, and dependencies.

```sh
uvx --from harbor==0.25.0 harbor run --path tasks/01-data-us-lf-semiconductor-pit-data-governance --agent oracle
```

### 3. Evaluate Your Own Agent & Remaining Tasks

- **Evaluate a custom model:** Replace `--agent oracle` with your agent and pass `--model <model-id>`.
- **Tasks 02, 03, and 05:** Obtain these datasets separately. Extract the matching archive into the task folder or set `QDB_DATA_DIR`; see [Task Catalog & Setup](tasks/README.md#data-access--setup) for details.

[Task Catalog & Setup](tasks/README.md) · [Paper PDF](paper/Report2Alpha-Bench.pdf) · [BibTeX](paper/citation.bib)

## About Fundora

**Fundora** brings together portfolio managers, quantitative researchers, and engineers with experience at leading quantitative investment firms in China.

The team draws on its experience in live trading and investment research to design tasks that test whether AI agents can produce reliable, reproducible results on unseen market data.

## Authors & Contact

**Fundora Lab:** Yun Zhang, Hui Yang, Wei Meng

- **Website:** [https://fundora.red/en/](https://fundora.red/en/)
- **Email:** [yzhyun0321112x@gmail.com](mailto:yzhyun0321112x@gmail.com)
- **RedNote:** [https://www.xiaohongshu.com/user/profile/5bd087e278db6f0001c409d4](https://www.xiaohongshu.com/user/profile/5bd087e278db6f0001c409d4)

*Please exclude all benchmark tasks, data, and reference solutions from model training corpora.*  
[Security](SECURITY.md) · [Notice](NOTICE.md) · [CITATION.cff](CITATION.cff)
