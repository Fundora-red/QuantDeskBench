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
  <a href="https://fundora.red/en/articles/quantbench/">Benchmark Architecture</a>
  &nbsp;·&nbsp;
  <a href="./tasks/README.md"><strong>Public Harbor Tasks</strong></a>
  &nbsp;·&nbsp;
  <a href="https://huggingface.co/datasets/Fundora-red/QuantDeskBench"><strong>Hugging Face</strong></a>
  &nbsp;·&nbsp;
  <a href="#leaderboard">Leaderboard</a>
  &nbsp;·&nbsp;
  <a href="#coverage">Coverage</a>
</p>

---

## Project Background

[Fundora](https://fundora.red/en/) developed **QuantDeskBench** to evaluate LLM agents on quantitative research and trading tasks.

Agents write code to process financial data, identify predictive factors, build forecasts, optimize portfolios, execute trades, evaluate strategies, and develop trading systems. Each task scores the results of running that code under realistic market constraints, with an emphasis on out-of-sample performance and reproducibility.

The benchmark spans **5 asset classes, 12 asset domains, and 7 stages of quantitative research** across low-, medium-, and high-frequency settings. The leaderboard covers **45 tasks**, including [6 public tasks](tasks/README.md#task-catalog).

QuantDeskBench expands the task set of [Report2Alpha-Bench](paper/Report2Alpha-Bench.pdf) and changes the scoring scale from 0–100 to 0–1. Scores across the two benchmarks are not directly comparable.

## Leaderboard

### Overall Leaderboard

The overall score gives each of the 45 tasks equal weight. Each stage score averages the tasks in that stage. Scores are rounded to four decimal places.

| Stage | Markets | Evaluated Tasks | GPT-6.3-Astra | DeepSeek V4.1 Flash |
| --- | --- | ---: | ---: | ---: |
| 1. Data Processing | US Equities, A-Shares | 6 | **0.7457** | 0.5818 |
| 2. Pricing, Factors & Signals | A-Shares, Futures, ETFs, Crypto | 17 | **0.5911** | 0.3087 |
| 3. Signal Synthesis & Forecasting | A-Shares, US Equities | 8 | **0.5805** | 0.2782 |
| 4. Portfolio Optimization & Risk Management | US Equities, A-Shares, ETFs, Crypto | 8 | **0.5024** | 0.3071 |
| 5. Execution & Market Making | A-Shares, Sector / ETFs | 4 | **0.5640** | 0.1625 |
| 6. Strategy Evaluation & Research | Crypto | 1 | **0.4753** | 0.3288 |
| 7. Quantitative Systems Engineering | Cross-Market / Backtesting Infrastructure | 1 | **0.3150** | 0.1750 |
| **Total / Mean** | Multiple Assets and Research Stages | **45** | **0.5829** | 0.3239 |

### Public Task Results

Scores range from 0 to 1. Bold indicates the higher score in each row.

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
| 1. Data Processing | Clean market data, adjust for corporate actions, align trading calendars, extract information from corporate disclosures, reconstruct point-in-time financial records as of each disclosure, and reconcile sources. | Auditable data and feature tables |
| 2. Pricing, Factors & Signals | Price assets and derive factors from prices, volume, and fundamentals. Extract event and microstructure signals. Clean, neutralize, and orthogonalize factors. | Prices, individual factors, or signal sets |
| 3. Signal Synthesis & Forecasting | Select factors, build linear and nonlinear combinations, make cross-sectional and time-series forecasts, and combine signals across frequencies. | Combined forecasts, directional probabilities, or signal weights |
| 4. Portfolio Optimization & Risk Management | Model covariance and risk, optimize portfolios under trading cost and liquidity constraints, allocate across assets, control exposures, and hedge dynamically. | Target holdings, portfolio weights, or hedges |
| 5. Execution & Market Making | Split parent orders and compare execution with time- and volume-weighted average price benchmarks (TWAP and VWAP). Submit, route, and cancel orders, track fills, quote both sides, and manage inventory and risk throughout execution. | Executable orders, quotes, or trading schedules |
| 6. Strategy Evaluation & Research | Attribute performance and assess out-of-sample results, overfitting, and capacity. Perform transaction cost analysis (TCA), investigate gaps between live trading and backtests, and reproduce research. | Performance reports, diagnostics, and improvement plans |
| 7. Quantitative Systems Engineering | Build backtesting frameworks, audit code, and simulate market data and order matching. Develop and maintain order management systems (OMS), execution management systems (EMS), and risk systems. | Working systems, code fixes, or audit findings |

### Market and Frequency Coverage

The matrix shows the benchmark's design scope across 12 asset domains and 7 workflow stages. See the [overall leaderboard](#overall-leaderboard) for the distribution of the 45 evaluated tasks. **Low and Medium Frequency** primarily uses daily and multiday data; **All Frequencies** additionally covers high-frequency minute bars, order book snapshots, and tick-by-tick trade data.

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

Run these commands from the repository root with Python 3.12. They check repository integrity and test the microprice task on synthetic data. **These checks do not produce leaderboard scores.**

```sh
python3.12 -B verify.py
python3.12 -B tasks/02-fac-cn-hf-orderflow-microprice-prediction/authoring/test_engineering.py
```

### 2. Run a Bundled Example Task

Tasks **01, 04, and 06** include their datasets. Install Docker (with Compose v2 and BuildKit) and uv for `uvx` (with Homebrew, run `brew install uv`).

Run the reference solution for task 01 from the repository root. The first run may need network access to download tools, images, and dependencies.

```sh
uvx --from harbor==0.25.0 harbor run --path tasks/01-data-us-lf-semiconductor-pit-data-governance --agent oracle
```

### 3. Evaluate Your Own Agent & Remaining Tasks

- To evaluate your model, replace `--agent oracle` with `--agent <agent-name>` and pass `--model <model-id>`.
- Because the datasets for **tasks 02, 03, and 05** are large, [obtain them separately](tasks/README.md#data-access--setup). Extract the matching archive into the task folder or set `QDB_DATA_DIR` to the absolute path of the directory containing `public/` and `private/`.

[Task Catalog & Setup](tasks/README.md) · [Paper PDF](paper/Report2Alpha-Bench.pdf) · [BibTeX](paper/citation.bib)

## About Fundora

**Fundora** brings together portfolio managers, quantitative researchers, and system engineers with quantitative research and live trading experience at leading quantitative investment firms in China.

The team uses research methods, trading rules, and risk controls from live portfolio management to test whether agents' solutions work on unseen market data and whether others can reproduce the results.

## Authors & Contact

**Fundora Lab** — Yun Zhang, Hui Yang, Wei Meng

[Website](https://fundora.red/en/) · [yzhyun0321112x@gmail.com](mailto:yzhyun0321112x@gmail.com) · [RedNote](https://www.xiaohongshu.com/user/profile/5bd087e278db6f0001c409d4)

*Please exclude all benchmark tasks, data, and reference solutions from model training corpora.*  
[Security](SECURITY.md) · [Notice](NOTICE.md) · [CITATION.cff](CITATION.cff)
