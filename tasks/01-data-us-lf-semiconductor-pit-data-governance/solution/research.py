"""Time-ordered residual models. No serialized fit or issuer-specific constants."""

import argparse
from collections import defaultdict
from datetime import date
from pathlib import Path
from statistics import median

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ID = ("issuer_id", "fiscal_period")
PRED = (*ID, "basis", "revenue_p10", "revenue_p50", "revenue_p90", "gross_margin_forecast_bp")


def load(path):
    return pq.ParquetFile(path).read(use_threads=False).to_pylist()


def save(path, rows, columns):
    pq.write_table(pa.table({c: [r.get(c) for r in rows] for c in columns}), path, compression="snappy")


def key(row):
    return tuple(row[k] for k in ID)


def day(value):
    return date.fromisoformat(value[:10]).toordinal()


def make_examples(guidance, panel, basis="gaap"):
    """Features at each guide use only prior releases whose outcomes had matured."""
    outcomes = {key(r): r for r in panel}
    panels = defaultdict(list)
    for p in panel:
        panels[p["issuer_id"]].append(p)
    versions = defaultdict(dict)
    examples = []
    for g in sorted(guidance, key=lambda r: (r["available_at"], r["source_id"], r["metric"])):
        co, period = key(g)
        versions[co, period][g["metric"], g["basis"]] = g
    for (co, period), bucket in versions.items():
        rev = bucket.get(("revenue", "consolidated"))
        if not rev or not rev["mid"]:
            continue
        gm = bucket.get(("gross_margin", basis), {}).get("mid")
        stamp = max(r["available_at"] for r in bucket.values())
        prior = sorted(
            (
                p
                for p in panels[co]
                if p["fiscal_period"] < period and p["available_at"] <= stamp and p.get("revenue")
            ),
            key=lambda p: p["fiscal_period"],
        )
        x = prior[-1] if prior else {}
        prev = prior[-2] if len(prior) > 1 else {}

        def ratio(a, b):
            return a / b if a is not None and b else 0

        size = rev["mid"]
        features = [
            (rev["high"] - rev["low"]) / size,
            ratio(size, x.get("revenue")),
            ratio(x.get("revenue"), prev.get("revenue")),
            ratio(x.get("inventory"), x.get("cogs")),
            ratio(x.get("inventory"), prev.get("inventory")),
            ratio(x.get("receivables"), x.get("revenue")),
            ratio(x.get("cfo"), x.get("revenue")),
            ratio(x.get("capex"), x.get("revenue")),
            (x.get("gross_margin_bp") or 0) / 10000,
            (gm or 0) / 10000,
            float(rev["action"] == "revision"),
            rev.get("tone") or 0,
        ]
        actual = outcomes.get((co, period), {})
        realized = actual.get("revenue")
        margin = actual.get("gross_margin_bp" if basis == "gaap" else "adjusted_margin_bp")
        examples.append(
            dict(
                co=co,
                period=period,
                stamp=stamp,
                mid=size,
                gm=gm,
                x=features,
                filed=actual.get("available_at"),
                sector=rev.get("sector"),
                bias=realized / size - 1 if realized else None,
                delta=margin - gm if margin is not None and gm is not None else None,
            )
        )
    for ex in examples:
        peers = [
            r["bias"]
            for r in examples
            if r["co"] != ex["co"]
            and r["sector"] == ex["sector"]
            and r["bias"] is not None
            and r["filed"] <= ex["stamp"]
            and 0 <= day(ex["stamp"]) - day(r["filed"]) <= 90
        ]
        ex["x"].extend([median(peers) if peers else 0.0, len(peers)])
    return examples


def estimate(ex, past, field, method):
    pool = [p for p in past if p[field] is not None]
    if not pool:
        return np.zeros(3)
    own = sorted([p for p in pool if p["co"] == ex["co"]], key=lambda p: p["period"])[-8:]
    prior = [p for p in pool if p["sector"] == ex["sector"]] or pool
    quant = lambda rows: np.quantile([r[field] for r in rows], [0.1, 0.5, 0.9])
    if method == "pool":
        return quant(pool)
    n = len(own)
    q = (n * quant(own or prior) + 4 * quant(prior)) / (n + 4)
    if method == "shrink" or len(pool) < 12:
        return q
    from sklearn.ensemble import ExtraTreesRegressor
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    columns = {"financial": 9, "peers": 13, "trees": 14, "ridge": 14}.get(method, 14)

    def vector(r):
        v = r["x"]
        ordered = v[:11] + v[12:] + [v[11]]
        return ordered[:columns]

    x = np.array([vector(p) for p in pool])
    y = np.array([p[field] for p in pool])
    target = np.array([vector(ex)])
    if method == "ridge":
        model = make_pipeline(StandardScaler(), Ridge(alpha=15))
        point = model.fit(x, y).predict(target)[0]
        return q + 0.4 * (point - q[1])
    model = ExtraTreesRegressor(n_estimators=48, min_samples_leaf=4, random_state=19, n_jobs=1)
    model.fit(x, y)
    leaves = model.apply(x)
    weight = (leaves == model.apply(target)).mean(axis=1)
    order = np.argsort(y)
    cdf = weight[order].cumsum() / weight.sum()
    return 0.55 * q + 0.45 * np.interp([0.1, 0.5, 0.9], cdf, y[order])


def predict(guidance, panel, targets, method="trees"):
    rows = make_examples(guidance, panel)
    index = {(e["co"], e["period"]): e for e in rows}
    adjusted = (
        make_examples(guidance, panel, "non_gaap")
        if any(t["basis"] == "non_gaap" for t in targets)
        else []
    )
    other = {(e["co"], e["period"]): e for e in adjusted}
    result = []
    for target in targets:
        ex = index.get(key(target))
        if not ex:
            continue
        past = [
            e
            for e in rows
            if e["bias"] is not None
            and e["filed"] <= ex["stamp"]
            and key(target) != (e["co"], e["period"])
        ]
        if method == "raw":
            rev = next(
                g for g in reversed(guidance) if key(g) == key(target) and g["metric"] == "revenue"
            )
            interval = [rev[k] for k in ("low", "mid", "high")]
        else:
            interval = np.maximum(0.001, ex["mid"] * (1 + estimate(ex, past, "bias", method)))
        gm = None
        if target["basis"] == "non_gaap":
            ex = other[key(target)]
            past = [
                e
                for e in adjusted
                if e["bias"] is not None
                and e["filed"] <= ex["stamp"]
                and key(target) != (e["co"], e["period"])
            ]
        if target["basis"] != "consolidated" and ex["gm"] is not None:
            gm = ex["gm"] + (0 if method == "raw" else estimate(ex, past, "delta", method)[1])
        result.append(
            dict(
                **target,
                revenue_p10=float(interval[0]),
                revenue_p50=float(interval[1]),
                revenue_p90=float(interval[2]),
                gross_margin_forecast_bp=float(gm) if gm is not None else None,
            )
        )
    return result


def args():
    p = argparse.ArgumentParser()
    for flag in ("input-dir", "output-dir", "as-of"):
        p.add_argument("--" + flag, required=True)
    a = p.parse_args()
    out = Path(a.output_dir)
    out.mkdir(exist_ok=True, parents=True)
    return Path(a.input_dir), out, a.as_of


if __name__ == "__main__":
    root, out, cut = args()
    guides, panel = (
        [r for r in load(root / (n + ".parquet")) if r["available_at"] < cut]
        for n in ("guidance", "pit_panel")
    )
    save(out / "predictions.parquet", predict(guides, panel, load(root / "targets.parquet")), PRED)
