from collections import defaultdict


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
