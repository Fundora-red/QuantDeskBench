# Design notes on semiconductor XBRL data governance, point-in-time reconstruction, and revenue forecasting

## Task design

Organize quarterly financial reports by disclosure time and forecast the distribution of revenue for the next fiscal quarter. You must extract gross margins from the source documents. Forecasting gross margins is optional.

The task has two periods, split by information availability. You may run rolling validation within the public training period (2015–2021). The test period covers 2022–2025. Releases become available at the end of the publication date and filings at the end of the filing date, both in US Eastern Time.

The source material includes corporate investor relations releases stripped of navigation, scripts, and unrelated web content. Filings come directly from the XBRL attachment packages on companies' investor relations sites, with the original instance documents preserved byte for byte. Only the task authors use SEC Companyfacts to construct reference data for verification.

The end-to-end interface receives only issuer IDs in its target list. A separate research interface receives standardized financial data for forecasting. To deter historical event lookups, the dataset assigns codes by filing entity while retaining company information in the release text. Issuer-quarters covered by the original task's public fiscal calendar and historical results remain visible as history but are excluded from test targets.

## Data distribution

The training set contains 116 complete filings (87 10-Qs and 29 10-Ks) and 158 distinct releases. Of the filings, 63 are standalone XML documents and 53 are HTML documents with Inline XBRL. The test set contains 93 Inline XBRL HTML filings (72 10-Qs and 21 10-Ks) and 116 distinct releases. Across both periods, 7 issuers have complete XBRL documents. A change of registrant creates a separate entity even for the same company. Issuers with releases alone can contribute disclosures. No actual results are imputed for them.

In training, 57 revenue guidance events can be matched to actual results. The test set covers 6 issuers, 42 issuer-quarters, and 43 revenue guidance events, including 1 formal revision to the figures. Gross margins cover 5 issuers and 25 issuer-quarters. Actual revenue fell below the guidance midpoint in 2 events and below the lower bound in 0 events.

## Reference approach

Reconstruct each filing version using the original tags and period precedence. Calculate single-quarter figures, gross margins, free cash flow, and trailing twelve-month (TTM) revenue where available. Corrections affect the panel only from their effective time onward. Use the first official consolidated filing that confirms the actual results to establish the labels. Use GAAP gross margins and the percentages reported in public non-GAAP reconciliations for their respective reporting bases.

For each guidance event, retain only the data available at the time. Fit the forecast model on observations with known outcomes and exclude future results from its inputs. For issuers with short histories, shrink estimates toward the industry's empirical distribution. The reference implementation compares the revenue guidance midpoint, the pooled median, issuer-to-industry shrinkage, ridge regression, and a tree model using financial features. It also assesses the incremental value of peer and text features.

## Scoring

| Component | Points | Evaluation |
| --- | ---: | --- |
| Fact extraction | 14 | Match by source, reporting basis or period span, and metric. Check issuer, fiscal period, and values. |
| Reporting basis and units | 8 | Check original tags, periods, standard units, and guidance basis. |
| Derived metrics | 9 | Check single-quarter figures, balances, gross margins, free cash flow, and TTM revenue. |
| Guidance versions | 9 | Check the preceding source, revised figures, withdrawal status, and effective time. |
| Point-in-time (PIT) accuracy | 15 | At each disclosure point, check version sources, availability times, and the panel against the disclosures available strictly before the cutoff. |
| Anomaly detection | 5 | Average macro and micro F1 with equal weights, then multiply by the fraction of submitted records with unique keys. |
| Revenue P50 | 20 | Absolute error divided by the latest guidance midpoint. |
| Revenue P10 and P90 | 12 and 8 | Quantile loss at 0.1 and 0.9, respectively. |

- **Data engineering tolerances** allow an absolute error of 1e-6 or a relative error of 1e-7. Credit decreases continuously beyond the tolerance. The grader checks gross margins separately in financial facts, non-GAAP reconciliations, and guidance. Only revenue counts toward the forecast score.
- **Overall score** combines data processing and PIT accuracy (60%) with revenue forecasting (40%).
- **Revenue forecasts** are evaluated twice. Forecasts from your own tables contribute 60% of the forecast score and those from standardized tables contribute 40%.
- **Two benchmarks** reward positive improvements for each forecast target. The first tier (30%) compares forecasts with the company's original guidance. For point guidance, the bounds are ±4% around the point estimate. An improvement of 0.35 earns half the maximum Emax score. The second tier (70%) compares forecasts with pooled empirical quantiles based only on history available at the forecast time. Here, an improvement of 0.15 earns half the maximum Emax score. This tier awards credit only if the forecast also beats the original guidance. Both tiers use fixed scales based on their respective mean rolling baseline losses in the 2018–2021 portion of the public training period.
- **Aggregation and coverage penalties** apply in stages. Average improvements across reporting bases, then events, fiscal quarters, and issuers. Missing forecasts count as -0.25 and remain in the denominator. Extra forecasts reduce precision. Apply Emax separately to the mean and lower quartile of issuer improvements, weight the results by 80% and 20%, respectively, then multiply by coverage and precision. Failure to beat the original guidance earns 0 points. Positive relative improvements earn credit on a continuous scale. Model rankings do not determine scoring parameters.
- **Runtime configuration note:** `instruction.md` retains the original task's development budget (up to 2 CPUs and 4 GiB of memory, potentially dropping to 2 GiB when invoking submission interfaces) and per-call limits, whereas the current Harbor `task.toml` allocates 4 CPUs and 8192 MiB of memory to the environment and verifier containers.
