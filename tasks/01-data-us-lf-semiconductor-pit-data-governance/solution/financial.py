"""Normalize each accession separately, then derive the as-of panel."""

from collections import defaultdict
from datetime import date

TAGS = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"],
    "gross_profit": ["GrossProfit"],
    "operating_profit": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "eps": ["EarningsPerShareDiluted"],
    "rd": ["ResearchAndDevelopmentExpense"],
    "sga": ["SellingGeneralAndAdministrativeExpense"],
    "inventory": ["InventoryNet"],
    "receivables": ["AccountsReceivableNetCurrent"],
    "payables": ["AccountsPayableCurrent"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "ppe": ["PropertyPlantAndEquipmentNet"],
    "assets": ["Assets"],
    "contract_liability": ["ContractWithCustomerLiabilityCurrent", "DeferredRevenueCurrent"],
    "debt": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsForAdditionsToPropertyPlantAndEquipment",
    ],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization"],
    "sbc": ["ShareBasedCompensation"],
    "delta_inventory": ["IncreaseDecreaseInInventories"],
    "delta_ar": ["IncreaseDecreaseInAccountsReceivable"],
}
STOCK = {"inventory", "receivables", "payables", "cash", "ppe", "assets", "contract_liability", "debt"}


def extract_reports(reports, schema):
    facts = []
    checks = []
    stocks = STOCK
    for report in reports:
        co, end, source, fy, fq, stamp = (
            report[k] for k in ("issuer_id", "fiscal_period", "source_id", "fy", "fq", "available_at")
        )
        if report["form"].endswith("/A"):
            checks.append((source, "amendment"))
        lookup = defaultdict(list)
        for tag, start, value in report["values"]:
            days = 0 if not start else (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
            if not any(tag in names and (key in STOCK) == (days == 0) for key, names in TAGS.items()):
                continue
            span = "instant" if not days else "quarter" if days <= 106 else "ytd"
            lookup[tag, span].append((start, value))
        for metric, tags in TAGS.items():
            for span in ["instant"] if metric in stocks else ["quarter", "ytd"]:
                if metric == "eps" and span == "ytd":
                    continue
                for tag in tags:
                    items = lookup[tag, span]
                    if not items:
                        continue
                    if len(set(items)) != 1:
                        checks.append((source, "conflict"))
                        break
                    start, value = items[0]
                    facts.append(
                        dict(
                            issuer_id=co,
                            fiscal_period=end,
                            fy=fy,
                            fq=fq,
                            source_id=source,
                            available_at=stamp,
                            metric=metric,
                            tag=tag,
                            start=start,
                            span=span,
                            value=value if metric == "eps" else value / 1e6,
                        )
                    )
                    break
    return facts, checks


def panel_at(facts, checks):
    current = {}
    for row in sorted(facts, key=lambda r: (r["available_at"], r["source_id"])):
        current[row["issuer_id"], row["fy"], row["fq"], row["metric"], row["span"]] = row
    quarters = defaultdict(dict)
    for (co, fy, fq, metric, span), r in current.items():
        quarters[co, fy, fq][metric, span] = r
    output = []
    history = {}
    for (co, fy, fq), fields in sorted(quarters.items()):
        latest = max(fields.values(), key=lambda f: (f["available_at"], f["source_id"]))
        row = {
            k: latest[k] for k in ("issuer_id", "fy", "fq", "fiscal_period", "available_at", "source_id")
        }
        for metric in sorted({k for k, _ in fields}):
            value = fields.get((metric, "quarter")) or fields.get((metric, "instant"))
            if value:
                row[metric] = value["value"]
                continue
            ytd = fields[metric, "ytd"]
            prior = current.get((co, fy, fq - 1, metric, "quarter" if fq == 2 else "ytd"))
            if prior and prior["start"] == ytd["start"]:
                row[metric] = ytd["value"] - prior["value"]
                row["available_at"] = max(row["available_at"], prior["available_at"])
            else:
                checks.append((ytd["source_id"], "missing_prior"))
        if "revenue" in row and row["revenue"] > 0:
            if "gross_profit" not in row and "cogs" in row:
                row["gross_profit"] = row["revenue"] - row["cogs"]
            if "gross_profit" in row:
                row["gross_margin_bp"] = 10000 * row["gross_profit"] / row["revenue"]
                row.setdefault("cogs", row["revenue"] - row["gross_profit"])
            serial = fy * 4 + fq
            history[co, serial] = row
            trailing = [history.get((co, serial - offset), {}) for offset in range(4)]
            if all("revenue" in r for r in trailing):
                row["ttm_revenue"] = sum(r["revenue"] for r in trailing)
                row["available_at"] = max(r["available_at"] for r in trailing)
        if "cfo" in row and "capex" in row:
            row["fcf"] = row["cfo"] - row["capex"]
        output.append(row)
    return output
