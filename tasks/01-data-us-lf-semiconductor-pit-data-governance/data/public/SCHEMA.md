# 输入与输出契约

## 原件和截止时点

训练包 train_raw.zip 和端到端输入 input.zip 的结构相同。顶层 manifest.json 是 UTF-8 JSON，只有 reports、releases、calendar。解包示意如下。

```python
import gzip, json, zipfile

with zipfile.ZipFile("input.zip") as z:
    manifest = json.loads(z.read("manifest.json"))
    for item in manifest["reports"]:
        data = gzip.decompress(z.read("filings/" + item["source_id"] + ".gz"))
        # data 是一份完整申报实例的原始字节
```

- reports 中每条记录只含 issuer_id、sector、source_id、available_at 和 form。每份文件可能是独立 XBRL XML，也可能是带 Inline XBRL 的 HTML。自行解析原始上下文、单位、期间、符号、尺度和披露主体，排除非合并口径、分部、过往比较期以及空值。申报记录不提供财务数值、指标映射或财季归属。
- releases 中每条记录只含 issuer_id、sector、source_id、available_at 和 html。正文清理了脚本和站点导航，保留表格和文字。需区分已报告财季、下一财季指引、更新和季后快报。原文可能保留公司名称。
- calendar 是独立的合法财季日历，按 issuer_id 提供升序的 [财季结束日, 财年整数, 财季序号]。序号为 1 至 4。日历不代表已经披露实绩，也不指定某份公告对应哪一行。以正文中的财年、期间与发布日期判断归属。普通季度展望对应披露日之后最近的合法季度末，季内修订仍归原目标季，季后快报属于已结束的报告季。年报的年度实绩对应财年末，不得直接当成 Q4 单季值。
- 公告和申报均用稳定的 issuer_id 标识申报主体。按 available_at、source_id 升序处理。美国东部日期时间格式 YYYY-MM-DD HH:MM:SS，日期格式 YYYY-MM-DD。相同 source_id 去重。禁止从文件名、标识或列表顺序推断时间。不要求每份指引都能找到配对实绩。
- schema.json 的 metrics 只列标准输出列名。标签映射、口径识别和数值解析由作答程序完成。

## 两种提交接口的目标表

solve.py 的 targets.parquet 只有 issuer_id 列，每个待预测主体一行。对该主体在当前前缀最新发布或修订的有效营收指引，推断目标财季。已公开毛利率指引的每一有效口径分别输出 gaap 或 non_gaap 行；均无则只输出 consolidated 行。空清单仍须处理所有可见原文。

research.py 的 targets.parquet 包含 issuer_id、fiscal_period、basis 三列字符串，按完整键输出。这一接口只使用结构化表，不能访问原件。开发时可用自己生成的表和预测键调用。两种提交接口均不得依赖评分目录中的其他文件。

## facts.parquet

每行包含 issuer_id、fiscal_period、fy、fq、source_id、available_at、metric、tag、start、span、value。按 source_id、metric、span 唯一。tag 必须来自原始申报的实际财务标签，填写本地名，不带命名空间前缀。start 为起日或 null。

取本报告期末的合并 US GAAP 数据。只取当期申报的本财季，不将报告中列出的前期比较值作为新财报。余额标记 instant，单季流量标记 quarter（含首尾 75 至 106 天），年初至今累计流量标记 ytd（财政季度序号乘 91 天，允许相差 16 天）。Q1 与单季重合时只保留 quarter。EPS 只取稀释单季值。按原始单位和缩放还原为百万美元，EPS 为美元每股。不得把不同单位或不同合并范围的记录直接合并。

标准指标为合并营收、营业成本、毛利润、营业利润、归属整体的净利润、稀释 EPS、研发和销售管理费用；存货、应收、应付、现金及等价物、固定资产净额、总资产、流动合同负债和非流动长期债务；经营现金流、购置固定资产支出、折旧摊销、股份支付、存货和应收变动。营收优先使用不含代收税的客户合同收入，缺失时取合并营收、销售净额、含税收入。其他指标优先直接同名合并项目，缺失再用等价披露。不得把分部项目当作合并值。同一标签、期间出现多种披露精度时保留精度最高的观测；相同精度仍有不同起日或值时标记 conflict，舍弃该字段。保留每份更正的原始版本。

正式业绩公告如含明确的 Non-GAAP 毛利率调节表，取首行本期与比较期百分数中的本期值转为基点。名称须明确为 Non-GAAP gross margin 或 Non-GAAP gross profit，可带 percentage 或 - percentage of revenue。排除快报和指引更新，不能将下一季展望当作本季实绩。metric 填 adjusted_margin_bp，tag 填 IRGrossMargin，span 为 quarter，start 为 null。财季由已报告期间与日历确定，来源和可用时间均取本次公告。

## guidance.parquet

每行包含 issuer_id、fiscal_period、source_id、available_at、effective_at、metric、basis、previous_id、action、low、mid、high、sector、tone。键为 source_id、metric、basis。有效时点 effective_at 为该次公告可用时点。previous_id 是同一公司财季、指标和口径的前一数值版本来源，初始为 null。sector 复制输入。tone 为可选自建数值文本特征，无法取得时填 0，研究预测接口须支持该列缺失。研究预测接口不得依赖其他未约定列。

抽取下一单季合并营收 revenue/consolidated（百万美元）和 gross_margin/gaap、gross_margin/non_gaap（基点），不得混用。在同一营收展望段落另抽取明确标注 GAAP 或 Non-GAAP 的稀释 EPS 美元上下限（eps）和营业费用单点金额（opex，百万美元）。只收有确定金额或毛利率数值的指引。按正文单位展开上下限，mid 取算术平均。单点三值相等。营收相对百分比针对中心值，毛利率加减百分点转基点。只给同比或环比不反推金额。明确接近原区间上端或下端时按端点新增点值。正式首次披露为 initial，数值变更为 revision，未改变的指标保留原版本且不新增。正式撤回为 withdrawal，区间三值填 null。维持、历史复述、初步业绩不替代正式版本。没有新毛利率的营收修订继续沿用上次毛利率。

## pit_panel.parquet

每个 issuer_id、fiscal_period、fy、fq 一行。包括这四列、source_id、available_at、所有标准指标列及 adjusted_margin_bp、gross_margin_bp、ttm_revenue、fcf。每个指标和跨度单独选择当前可见的最新申报。source_id 为本季所用最后一份申报。直接单季值优先。只有累计数据时，扣除同财年同起日的上一季度累计值，第二季度扣第一季度单季值。余额和 EPS 不作差。缺少前序或起日不同则该派生值为 null。修正只从公开后生效。

毛利润缺失时用营收减营业成本，营业成本缺失可用营收减毛利润。毛利率为毛利润除以正营收乘 10000，自由现金流为经营现金流减资本开支。TTM 为截至当季连续四季营收之和，缺一填 null。available_at 取本季、差分及 TTM 依赖记录的最晚可用时点。所有未披露字段保留 null，不能将缺失当成零。

## checks.parquet

每个 source_id、code 组合一行。duplicate 为正文重复，parallel_bases 为同时给出两种毛利率口径，preliminary 为季后快报，reaffirmed 为维持原指引，reference 为没有可提取指引且未归入快报、维持或撤回的正文。amendment 为修正申报，conflict 为标签冲突，missing_prior 为累计拆单季缺可用前序。来源始终填写触发事件的记录。

## predictions.parquet

按 targets 的三列主键逐行输出，另含 revenue_p10、revenue_p50、revenue_p90、gross_margin_forecast_bp。营收预测单位为百万美元，三个值须为正、有限、不降序。`gross_margin_forecast_bp` 为可选基点字段，`consolidated` 行显式填 null。所有数值的绝对值小于 1e14。营收标签取目标财季首次可确认的单季合并申报值，后续更正不改写该次评价；快报及分析师预测均非标签。

示例：若可见营收指引为 1000 ± 5%，应还原 950、1000、1050。若预计营收 P10、P50、P90 为 910、1010、1090，GAAP 毛利率为 45.2%，输出对应三项营收和 4520。
