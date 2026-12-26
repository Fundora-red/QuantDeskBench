"""Trusted comparison only. No submitted Python is imported."""

from collections import Counter, defaultdict
from math import isfinite
from statistics import mean

import numpy as np

ENG = {"extract": 14, "basis": 8, "derived": 9, "versions": 9, "pit": 15, "checks": 5}
TARGETS = {"p50": 20, "p10": 12, "p90": 8}
BENCHMARKS = (("raw", 0.30, 0.35), ("pool", 0.70, 0.15))
MISSING_PENALTY = -0.25
LOSS_FLOOR = -2.0
KEY = ("issuer_id", "fiscal_period")
FACT = ("source_id", "metric", "span")
GUIDE = ("source_id", "metric", "basis")
PANEL = (*KEY, "fy", "fq")
PRED = (*KEY, "basis")
NUMERIC = ("revenue_p10", "revenue_p50", "revenue_p90", "gross_margin_forecast_bp")
FIELDS = (
    "revenue",
    "gross_profit",
    "cogs",
    "operating_profit",
    "eps",
    "net_income",
    "rd",
    "sga",
    "inventory",
    "receivables",
    "payables",
    "cash",
    "ppe",
    "assets",
    "contract_liability",
    "debt",
    "cfo",
    "capex",
    "da",
    "sbc",
    "delta_inventory",
    "delta_ar",
    "gross_margin_bp",
    "adjusted_margin_bp",
    "ttm_revenue",
    "fcf",
)


def valid(v):
    return type(v) in (float, int) and abs(v) < 1e14 and isfinite(v)


def avg(seq):
    vals = list(seq)
    return mean(vals) if vals else 0.0


def identifier(row, fields):
    values = tuple(row.get(k) for k in fields)
    if any(type(x) not in (str, int) for x in values):
        return None
    return values


def unique(rows, fields):
    pairs = [(identifier(r, fields), r) for r in rows]
    counts = Counter(k for k, _ in pairs)
    return {k: r for k, r in pairs if k is not None and counts[k] == 1}


def compare(got, want):
    if want is None:
        return float(got is None)
    if type(want) in (int, float):
        if not valid(got):
            return 0.0
        error = abs(got - want)
        tol = max(1e-6, abs(want) * 1e-7)
        scale = max(0.001, abs(want) * 0.005)
        return scale / (scale + max(0, error - tol))
    return float(type(got) is type(want) and got == want)


def match(want, got, cols, keys):
    if not want and not got:
        return None
    by = unique(got, keys)
    total = 0
    for row in want:
        rec = by.get(identifier(row, keys), {})
        total += avg(compare(rec[k], row.get(k)) if k in rec else 0 for k in cols(row))
    target = {identifier(r, keys) for r in want}
    extra = len(got) - len(target.intersection(by))
    return total / max(1, len(want) + extra)


def checks_f1(want, got):
    keys = ("source_id", "code")
    ref = unique(want, keys)
    pred = unique(got, keys)
    types = {k[1] for k in ref} | {k[1] for k in pred}
    if not types:
        return 0.0 if got else None
    scores = []
    for code in types:
        truth = {k for k in ref if k[1] == code}
        sent = sum(r.get("code") == code for r in got)
        scores.append(2 * len(truth.intersection(pred)) / max(1, len(truth) + sent))
    macro = avg(scores)
    micro = 2 * len(set(ref).intersection(pred)) / max(1, len(ref) + len(got))
    return (0.5 * macro + 0.5 * micro) * len(pred) / max(1, len(got))


def engineering(gold, answer, eligible):
    # Public history can support a private observation, but cannot earn extraction credit by itself.
    def rows(name, data):
        return [
            r
            for r in data.get(name, [])
            if type(r.get("source_id")) != str
            or r["source_id"] not in eligible["known"]
            or r["source_id"] in eligible["scored"]
        ]

    def pair(name):
        return rows(name, gold), rows(name, answer)

    facts, submitted = pair("facts")
    guides, sent = pair("guidance")
    panel, reported = pair("pit_panel")
    checks, flagged = pair("checks")

    def combine(*scores):
        return avg(v for v in scores if v is not None) if any(v is not None for v in scores) else None

    event_ids = {r["source_id"] for r in guides if r["action"] != "initial"}
    changes = lambda rr: [
        r for r in rr if isinstance(r.get("source_id"), str) and r["source_id"] in event_ids
    ]
    scores = {
        "extract": combine(
            match(facts, submitted, lambda r: (*KEY, "value"), FACT),
            match(guides, sent, lambda r: (*KEY, "low", "mid", "high"), GUIDE),
        ),
        "basis": combine(
            match(facts, submitted, lambda r: ("fy", "fq", "tag", "start", "span"), FACT),
            match(guides, sent, lambda r: ("basis", "metric", "mid"), GUIDE),
        ),
        "derived": match(
            panel,
            reported,
            lambda r: [k for k in FIELDS if k in r or k in ("fcf", "ttm_revenue", "gross_margin_bp")],
            PANEL,
        ),
        "versions": combine(
            match(guides, sent, lambda r: ("action", "previous_id", "effective_at"), GUIDE),
            match(changes(guides), changes(sent), lambda r: ("previous_id", "low", "mid", "high"), GUIDE)
            if event_ids
            else None,
        ),
        "pit": combine(
            match(
                panel, reported, lambda r: ("available_at", "source_id", "revenue", "ttm_revenue"), PANEL
            ),
            match(facts, submitted, lambda r: ("available_at", "source_id", *KEY), FACT),
            match(guides, sent, lambda r: ("available_at", "effective_at", "previous_id"), GUIDE),
        ),
        "checks": checks_f1(checks, flagged),
    }
    return scores


def pinball(y, x, q):
    return (q if y >= x else q - 1) * (y - x)


def losses(t, row):
    out = {}
    vals = [row.get(k) for k in NUMERIC[:3]]
    if all(valid(x) for x in vals) and 0 < vals[0] <= vals[1] <= vals[2]:
        out["p50"] = abs(vals[1] - t["actual"]) / t["mid"]
        out["p10"] = pinball(t["actual"], vals[0], 0.1) / t["mid"]
        out["p90"] = pinball(t["actual"], vals[2], 0.9) / t["mid"]
    return out


def valid_predictions(rows, targets):
    expected = {identifier(r, PRED) for r in targets}
    index = {k: r for k, r in unique(rows, PRED).items() if k in expected}
    cleaned = {}
    for k, r in index.items():
        if any(col not in r for col in NUMERIC[:3]):
            continue
        if k[-1] == "consolidated" and r.get(NUMERIC[-1]) is not None:
            continue
        cleaned[k] = r
    common = {}
    for k, r in cleaned.items():
        values = tuple(r.get(f) for f in NUMERIC[:3])
        if common.setdefault(k[:2], values) != values:
            for kk in cleaned:
                if kk[:2] == k[:2]:
                    cleaned[kk] = {**cleaned[kk], **dict.fromkeys(NUMERIC[:3])}
    return cleaned


def aligned(a, b):
    for k in NUMERIC[:3]:
        x, y = a.get(k), b.get(k)
        if not valid(x) or not valid(y) or abs(x - y) > 1e-6:
            return False
    return True


def utility(d, half=0.35):
    return d / (d + half) if d > 0 else 0.0


def _score_benchmark(records, name, bench, bench_scale, half, prec):
    grouped = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    errors = []
    for t, loss in records:
        v = loss.get(name)
        errors.append(v)
        base = t["baselines"][bench] if "baselines" in t else t["baseline"]
        improvement = (
            max(LOSS_FLOOR, (base[name] - v) / bench_scale[name])
            if v is not None
            else MISSING_PENALTY
        )
        grouped[t["issuer_id"]][t["fiscal_period"]][t.get("source_id")].append(
            (improvement, int(v is not None))
        )
    if not grouped or not bench_scale[name] > 0:
        raise ValueError("missing or invalid calibration for " + name)

    def by_company(index):
        return [
            mean(
                mean(mean(v[index] for v in rows) for rows in events.values())
                for events in periods.values()
            )
            for periods in grouped.values()
        ]

    gains = by_company(0)
    coverage = mean(by_company(1))
    mean_gain = mean(gains)
    q25_gain = float(np.quantile(gains, 0.25))
    score = prec * coverage * (0.8 * utility(mean_gain, half) + 0.2 * utility(q25_gain, half))
    return score, dict(
        companies=len(grouped),
        count=len(errors),
        valid=sum(x is not None for x in errors),
        coverage=coverage,
        precision=prec,
        mean_gain=mean_gain,
        q25_gain=q25_gain,
        mean_loss=avg(e for e in errors if e is not None),
        score=score,
    )


def aggregate(records, scale, precision=1.0):
    parts = {}
    details = {}
    prec = min(1.0, max(0.0, precision))
    dual = isinstance(scale, dict) and "raw" in scale and "pool" in scale
    layers = BENCHMARKS if dual else (("raw", 1.0, BENCHMARKS[0][2]),)
    for name, weight in TARGETS.items():
        layer_info = {}
        for bench, _, half in layers:
            bench_scale = scale[bench] if dual else scale
            _, info = _score_benchmark(records, name, bench, bench_scale, half, prec)
            layer_info[bench] = info
        if dual and layer_info["raw"]["score"] <= 0:
            layer_info["pool"]["score"] = 0.0
        total_score = sum(share * layer_info[bench]["score"] for bench, share, _ in layers)
        parts[name] = total_score * weight
        primary = layer_info["raw"]
        details[name] = dict(
            companies=primary["companies"],
            count=primary["count"],
            valid=primary["valid"],
            coverage=primary["coverage"],
            precision=primary["precision"],
            mean_gain=primary["mean_gain"],
            q25_gain=primary["q25_gain"],
            mean_loss=primary["mean_loss"],
            benchmarks=layer_info,
        )
    return parts, details
