#!/usr/bin/env python3
"""Self-contained deterministic training script for Task 3 adaptive execution reference policy.

Pure Python standard library only. Fits strictly on public train and validation canonical slices:
  1. Fits exchange-specific (SZ vs. SH) L2-regularized linear drift predictors for average forward
     20s-80s midprice drift (in bps) from 6 symmetric causal microstructure features:
     microprice deviation (bps), L1 OBI, L1-3 OBI, L2-5 OBI, 10s aggressive trade flow imbalance,
     and 10s net order/cancel flow imbalance (OFI).
  2. Estimates validation median spread for conservative passive quoting threshold.
  3. Writes deterministic weights.json artifact.
"""
import argparse
import bisect
import gzip
import json
import math
from pathlib import Path
import statistics

N_FEATS = 6


def _is_valid_quote(bp, ap, bs, as_):
    if not (bp and ap and bs and as_):
        return False
    b1, a1 = bp[0], ap[0]
    return math.isfinite(b1) and math.isfinite(a1) and 0.0 < b1 < a1 and bs[0] > 0 and as_[0] > 0


def _iter_canonical(directory):
    files = sorted(p for p in Path(directory).glob("*.gz") if not p.name.startswith("._"))
    for p in files:
        with gzip.open(p, "rb") as f:
            yield json.loads(f.read().decode("utf-8"))


def _solve_ridge(xtx_orig, xty_orig, l2_reg=300.0):
    n = len(xty_orig)
    a = [row[:] for row in xtx_orig]
    b = xty_orig[:]
    for i in range(n):
        a[i][i] += float(l2_reg)
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        a[col], a[piv] = a[piv], a[col]
        b[col], b[piv] = b[piv], b[col]
        if abs(a[col][col]) < 1e-12:
            continue
        for r in range(col + 1, n):
            fac = a[r][col] / a[col][col]
            for c in range(col, n):
                a[r][c] -= fac * a[col][c]
            b[r] -= fac * b[col]
    w = [0.0] * n
    for i in range(n - 1, -1, -1):
        if abs(a[i][i]) > 1e-12:
            w[i] = (b[i] - sum(a[i][j] * w[j] for j in range(i + 1, n))) / a[i][i]
    return [round(v, 6) for v in w]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    xtx = {"SZ": [[0.0] * N_FEATS for _ in range(N_FEATS)], "SH": [[0.0] * N_FEATS for _ in range(N_FEATS)]}
    xty = {"SZ": [0.0] * N_FEATS, "SH": [0.0] * N_FEATS}
    train_count = 0
    sample_count = {"SZ": 0, "SH": 0}
    horizons = (20000, 40000, 60000, 80000)

    for d in _iter_canonical(args.train):
        train_count += 1
        ex = d["exchange"]
        if ex not in xtx:
            continue
        qs, trs, ods, cas = d["quotes"], d["trades"], d["orders"], d["cancels"]
        if len(qs) < 30:
            continue
        q_ts = [q[0] for q in qs]
        t_ts = [t[0] for t in trs]
        o_ts = [o[0] for o in ods]
        c_ts = [c[0] for c in cas]
        t_start = qs[0][0] + 15000
        t_end = qs[-1][0] - 80000
        if t_end <= t_start:
            continue

        mat, vec = xtx[ex], xty[ex]
        for tick in range(t_start, t_end, 10000):
            qi = bisect.bisect_right(q_ts, tick) - 1
            if qi < 0:
                continue
            qn = qs[qi]
            if not _is_valid_quote(qn[1], qn[2], qn[3], qn[4]):
                continue
            mid_n = 0.5 * (qn[1][0] + qn[2][0])

            fut_mids = []
            for h in horizons:
                qf = bisect.bisect_right(q_ts, tick + h) - 1
                if qf > qi:
                    q2 = qs[qf]
                    if _is_valid_quote(q2[1], q2[2], q2[3], q2[4]):
                        fut_mids.append(0.5 * (q2[1][0] + q2[2][0]))
            if len(fut_mids) < 2:
                continue
            avg_fut = sum(fut_mids) / len(fut_mids)
            y_bps = max(-60.0, min(60.0, 10000.0 * (avg_fut - mid_n) / mid_n))

            bs, as_ = qn[3], qn[4]
            b1, a1 = qn[1][0], qn[2][0]
            micro_bps = 10000.0 * ((b1 * as_[0] + a1 * bs[0]) / (bs[0] + as_[0]) - mid_n) / mid_n
            micro_bps = max(-15.0, min(15.0, micro_bps))
            obi1 = (bs[0] - as_[0]) / max(1.0, bs[0] + as_[0])
            b3, a3 = sum(bs[:3]), sum(as_[:3])
            obi3 = (b3 - a3) / max(1.0, b3 + a3)
            b25, a25 = sum(bs[1:5]), sum(as_[1:5])
            obi_deep = (b25 - a25) / max(1.0, b25 + a25)

            tl = bisect.bisect_right(t_ts, tick - 10000)
            tr_r = bisect.bisect_right(t_ts, tick)
            tb = 0
            ts_v = 0
            for x in trs[tl:tr_r]:
                if x[2] == "B":
                    tb += x[4]
                elif x[2] == "S":
                    ts_v += x[4]
            tfi = (tb - ts_v) / max(200.0, tb + ts_v)

            ol = bisect.bisect_right(o_ts, tick - 10000)
            or_r = bisect.bisect_right(o_ts, tick)
            cl = bisect.bisect_right(c_ts, tick - 10000)
            cr_r = bisect.bisect_right(c_ts, tick)
            ob = 0
            os_v = 0
            for x in ods[ol:or_r]:
                if x[2] == "B":
                    ob += x[4]
                elif x[2] == "S":
                    os_v += x[4]
            cb = 0
            cs_v = 0
            for x in cas[cl:cr_r]:
                if x[2] == "B":
                    cb += x[4]
                elif x[2] == "S":
                    cs_v += x[4]
            ofi = ((ob - cb) - (os_v - cs_v)) / max(500.0, ob + cb + os_v + cs_v)

            feats = (micro_bps, obi1, obi3, obi_deep, tfi, ofi)
            sample_count[ex] += 1
            for i in range(N_FEATS):
                fi = feats[i]
                vec[i] += fi * y_bps
                row = mat[i]
                for j in range(N_FEATS):
                    row[j] += fi * feats[j]

    val_spreads = []
    val_count = 0
    for d in _iter_canonical(args.validation):
        val_count += 1
        for q in d["quotes"][::10]:
            bp, ap, bs, as_ = q[1], q[2], q[3], q[4]
            if _is_valid_quote(bp, ap, bs, as_):
                mid = 0.5 * (bp[0] + ap[0])
                val_spreads.append(10000.0 * (ap[0] - bp[0]) / mid)

    if train_count == 0 or val_count == 0:
        raise RuntimeError("Empty train or validation canonical dataset for Task 3")

    betas_bps = {ex: _solve_ridge(xtx[ex], xty[ex], l2_reg=300.0) for ex in ("SZ", "SH")}
    med_val_spread = statistics.median(val_spreads) if val_spreads else 9.0
    min_passive_spread_bps = round(max(8.5, min(12.0, med_val_spread * 0.90)), 4)

    artifact = {
        "schema_version": 3,
        "policy_type": "symmetric_corridor_drift_execution_v4",
        "train_slices": train_count,
        "validation_slices": val_count,
        "drift_train_samples": sample_count,
        "feature_names": ["microprice_dev_bps", "obi_l1", "obi_l1_3", "obi_l2_5", "tfi_10s", "ofi_10s"],
        "betas_bps": betas_bps,
        "min_passive_spread_bps": min_passive_spread_bps,
        "econ_break_even_cny": 9200.0,
        "anchor_lead_ms": 30000,
        "endgame_ms": 90000,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(artifact, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
