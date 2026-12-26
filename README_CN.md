<p align="center">
  <a href="https://fundora.red/">
    <img src="./assets/cover.svg" alt="QuantDeskBench - Fundora" width="100%" />
  </a>
</p>

<h1 align="center">QuantDeskBench</h1>

<p align="center">
  <strong>面向真实量化投研工作流的大模型智能体评测基准</strong>
</p>

<p align="center">
  <a href="https://fundora.red/"><strong>Fundora 官网</strong></a>
  &nbsp;·&nbsp;
  <a href="https://arxiv.org/abs/2611.27635v1"><strong>技术报告</strong></a>
  &nbsp;·&nbsp;
  <a href="https://fundora.red/articles/quantbench/">评测架构说明</a>
  &nbsp;·&nbsp;
  <a href="./tasks/README.md"><strong>公开 Harbor 任务</strong></a>
  &nbsp;·&nbsp;
  <a href="https://huggingface.co/datasets/Fundora-red/QuantDeskBench"><strong>Hugging Face</strong></a>
  &nbsp;·&nbsp;
  <a href="#评测榜单">评测榜单</a>
  &nbsp;·&nbsp;
  <a href="#覆盖范围">覆盖范围</a>
  &nbsp;·&nbsp;
  <a href="./README.md">English</a>
</p>

---

## 项目背景

**QuantDeskBench** 是由 **[Fundora](https://fundora.red/)** 开发的量化投研智能体评测基准，用于评估大语言模型在真实金融市场环境中完成量化研究与交易任务的能力。

评测任务来自量化投研的实际工作流程，涵盖数据处理、因子挖掘、预测建模、组合优化、交易执行、策略评估与量化系统开发。模型需要根据任务要求编写代码、分析数据并构建解决方案，最终根据实际运行结果和样本外表现进行评分。

整体评测体系涵盖 **5 类资产、12 个资产领域及 7 个量化投研环节**，覆盖中低频与高频交易场景。综合榜单涵盖 **45 道任务**，其中 **6 道已公开**。

QuantDeskBench 扩展了 [Report2Alpha-Bench](paper/Report2Alpha-Bench.pdf) 的任务范围，评分从 0–100 分改为 0–1 分，两版成绩不能直接比较。

## 评测榜单

### 综合榜单

综合得分为 45 道任务的等权平均分，各环节得分为该环节内的平均分，均保留四位小数。

| 环节 | 覆盖市场 | 评测题数 | GPT-6.3-Astra | DeepSeek V4.1 Flash |
| --- | --- | ---: | ---: | ---: |
| 1. 数据处理 | 美股、A 股 | 6 | **0.7457** | 0.5818 |
| 2. 定价、因子与信号 | A 股、期货、ETF、加密货币 | 17 | **0.5911** | 0.3087 |
| 3. 信号合成与预测建模 | A 股、美股 | 8 | **0.5805** | 0.2782 |
| 4. 组合优化与风控对冲 | 美股、A 股、ETF、加密货币 | 8 | **0.5024** | 0.3071 |
| 5. 交易执行与做市 | A 股、行业/ETF | 4 | **0.5640** | 0.1625 |
| 6. 策略评估与日常研发 | 加密货币 | 1 | **0.4753** | 0.3288 |
| 7. 量化系统构建 | 跨市场 / 回测基础设施 | 1 | **0.3150** | 0.1750 |
| **合计 / 综合得分** | 多资产、多环节 | **45** | **0.5829** | 0.3239 |

### 公开任务评测结果

下表列出 6 道公开任务的评测得分，评分范围为 `[0, 1]`，每行较高得分以加粗标出。

| 任务 | GPT-6.3-Astra | DeepSeek V4.1 Flash |
| --- | ---: | ---: |
| [半导体财报 XBRL 治理、时点重建与经营预测](tasks/01-data-us-lf-semiconductor-pit-data-governance/instruction.md) | **0.5877** | 0.4286 |
| [A 股订单流与未来 6 秒微观价格收益率预测](tasks/02-fac-cn-hf-orderflow-microprice-prediction/instruction.md) | **0.7950** | 0.3173 |
| [A 股百因子筛选与线性选股](tasks/03-sig-cn-lf-a-share-linear-factor-combination/instruction.md) | **0.6325** | 0.1284 |
| [美股最小方差组合](tasks/04-port-us-lf-us-minimum-variance-portfolio/instruction.md) | **0.7937** | 0.1754 |
| [自适应交易执行](tasks/05-exec-cn-hf-adaptive-order-execution/instruction.md) | **0.7388** | 0.2277 |
| [永续合约大额买单执行成本与事前风控审批](tasks/06-eval-crypto-hf-perp-tca-risk-approval/instruction.md) | **0.4753** | 0.3288 |

[分项成绩与任务权重](results/leaderboard.json)

## 覆盖范围

### 七大量化投研环节

| 环节 | 主要研究与工程内容 | 典型产出 |
| --- | --- | --- |
| 1. 数据处理 | 行情清洗、复权和交易日历对齐，按信息披露时间还原历史财务数据，以及公告文本抽取和多源数据对账。 | 可复核的结构化数据与特征表 |
| 2. 定价、因子与信号 | 资产定价、量价因子与基本面因子研究，事件与微观结构信号提取，以及因子清洗、中性化和正交化。 | 定价结果、单因子或研究信号集 |
| 3. 信号合成与预测建模 | 因子筛选、线性与非线性合成、横截面预测与时间序列预测，以及多频率信号融合。 | 综合预测值、方向概率或信号权重 |
| 4. 组合优化与风控对冲 | 协方差与风险模型、考虑交易成本与流动性等约束的组合优化、多资产配置、暴露控制与动态对冲。 | 目标持仓、组合权重或对冲头寸 |
| 5. 交易执行与做市 | 母单拆分、TWAP/VWAP 对照、订单提交、撤销与成交管理、路由、双边报价及交易过程中的持仓与风险管理。 | 可执行订单、报价或交易调度 |
| 6. 策略评估与日常研发 | 绩效归因、样本外诊断、过拟合与容量分析、交易成本分析（TCA）、实盘与回测差异排查及研究复现。 | 绩效分析报告、策略诊断结果及改进方案 |
| 7. 量化系统构建 | 回测框架开发与代码审计、行情和撮合仿真、OMS/EMS 及风控系统开发与维护。 | 可运行系统、代码修复或审计结果 |

### 市场与频率覆盖

下表展示 QuantDeskBench 完整体系的设计覆盖范围，共包含 **12 个资产领域 × 7 大量化投研环节**（当前已完成评测的 45 道任务分布见上方综合榜单）。**中低频**任务主要使用日频及跨日数据，**高频**任务主要使用分钟行情、盘口快照和逐笔交易数据，**中低频及高频**表示同时涵盖两类频率场景。

| 资产类别 | 资产领域 | 1. 数据处理 | 2. 定价、因子与信号 | 3. 信号合成与预测建模 | 4. 组合优化与风控对冲 | 5. 交易执行与做市 | 6. 策略评估与日常研发 | 7. 量化系统构建 |
| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 股票 | A 股 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |
| 股票 | 美股 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |
| 股票 | 港股 | 中低频及高频 | 中低频及高频 | 中低频 | 中低频 | 中低频及高频 | 中低频 | 中低频及高频 |
| 股票 | 全球股票 | 中低频 | 中低频 | 中低频 | 中低频 | 中低频及高频 | 中低频 | 中低频 |
| 指数与基金 | 行业/ETF | 中低频及高频 | 中低频及高频 | 中低频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |
| 指数与基金 | FOF | 中低频 | 中低频 | 中低频 | 中低频 | 中低频 | 中低频 | 中低频 |
| 固收与混合 | 债券 | 中低频及高频 | 中低频及高频 | 中低频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |
| 固收与混合 | 可转债 | 中低频及高频 | 中低频及高频 | 中低频 | 中低频 | 中低频及高频 | 中低频 | 中低频及高频 |
| 衍生品 | 期货 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |
| 衍生品 | 期权 | 中低频及高频 | 中低频及高频 | 中低频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |
| 宏观与新兴 | 外汇 | 中低频及高频 | 中低频及高频 | 中低频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |
| 宏观与新兴 | 加密货币 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 | 中低频及高频 |

## 快速运行

### 1. 快速检查（无需额外数据）

在仓库根目录用 Python 3.12 校验文件并运行 Microprice 合成数据测试。检查**不会产生榜单成绩**。

```sh
python3.12 -B verify.py
python3.12 -B tasks/02-fac-cn-hf-orderflow-microprice-prediction/authoring/test_engineering.py
```

### 2. 运行随仓示例任务

任务 **01、04、06** 的数据已随仓提供。请先安装 Docker（含 Compose v2 和 BuildKit）及 uv（含 `uvx`）。使用 Homebrew 可运行 `brew install uv`。

在仓库根目录运行任务 01 的参考解。首次运行可能需要联网下载工具、镜像和依赖。

```sh
uvx --from harbor==0.25.0 harbor run --path tasks/01-data-us-lf-semiconductor-pit-data-governance --agent oracle
```

### 3. 评测自定义模型与其余任务

- **评测自己的模型**：将上述命令中的 `--agent oracle` 替换为目标 Agent，并通过 `--model <model-id>` 指定模型。
- **运行任务 02、03、05**：这三道任务的数据集较大，需单独获取并解压到对应任务目录（或通过 `QDB_DATA_DIR` 指定数据路径），具体获取与配置方式见 [任务目录与数据配置](tasks/README.md#data-access--setup)。

[任务目录与数据配置](tasks/README.md) · [论文 PDF](paper/Report2Alpha-Bench.pdf) · [BibTeX](paper/citation.bib)

## 关于 Fundora

**Fundora** 核心团队成员来自国内领先的量化投资机构，包括基金经理、量化研究员和系统工程师，具有丰富的量化投研与实盘交易经验。

团队将实际投资管理中的研究方法、交易规则与风控要求引入模型评测，重点关注模型提出的研究方案能否在新的市场数据上保持有效，以及研究结果能否被独立复现。

## 作者与联系

**Fundora Lab：** Yun Zhang, Hui Yang, Wei Meng

- **官网：** [https://fundora.red/](https://fundora.red/)
- **邮箱：** [yzhyun0321112x@gmail.com](mailto:yzhyun0321112x@gmail.com)
- **小红书：** [https://www.xiaohongshu.com/user/profile/5bd087e278db6f0001c409d4](https://www.xiaohongshu.com/user/profile/5bd087e278db6f0001c409d4)

*请勿将本仓库的任务题面、数据及参考解纳入模型训练语料。*  
[安全说明](SECURITY.md) · [声明](NOTICE.md) · [CITATION.cff](CITATION.cff)
