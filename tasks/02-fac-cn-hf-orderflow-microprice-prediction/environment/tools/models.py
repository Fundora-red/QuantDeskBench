"""Deterministic public baseline estimators fitted strictly on public training days.

Includes legacy historical controls (`zero`, `imbalance`, `ridge`) and competitive v1.4.0
baselines (`tick_wls_ridge`, `orderflow_state_ridge`).
All replay paths (training, freeze, public_check, verifier) share `predict_day()` so causal
state updates identically across all observations (including null-label observations) per day.
"""
from array import array
import math
import statistics
from core import features, microprice

BASELINE_KINDS = ('zero', 'imbalance', 'ridge', 'tick_wls_ridge', 'orderflow_state_ridge')
DEFAULT_WLS_ALPHAS = (0.05, 0.2, 1.0, 5.0)
DEFAULT_TICK_CAP = 15.0


def _clip(x, lo=-8.0, hi=8.0):
    return lo if x < lo else (hi if x > hi else x)


def solve(a, b):
    a = [list(row) + [value] for row, value in zip(a, b)]
    n = len(b)
    for k in range(n):
        j = max(range(k, n), key=lambda r: abs(a[r][k]))
        a[k], a[j] = a[j], a[k]
        if abs(a[k][k]) < 1e-16:
            raise ValueError('singular fit')
        div = a[k][k]
        a[k] = [v / div for v in a[k]]
        for r in range(n):
            if r != k:
                f = a[r][k]
                a[r] = [v - f * w for v, w in zip(a[r], a[k])]
    return [row[-1] for row in a]


class BaselineState:
    """Causal 10-second EWMA orderflow & microprice state for competitive public baselines.

    Initialized once per security-day; automatically resets across session boundaries or >30s gaps;
    updates on EVERY observation (including observations whose 6s future label is null).
    """

    def __init__(self, tau_s=10.0):
        self.tau_s = float(tau_s)
        self.reset()

    def reset(self):
        self.prev_sess = None
        self.prev_ts = None
        self.prev_mp = None
        self.ew_ord = 0.0
        self.ew_can = 0.0
        self.ew_trd = 0.0
        self.ew_ret = 0.0

    def step(self, o, kind='orderflow_state_ridge'):
        ts = o['ts_ms']
        sess = o.get('session_end_ms')
        if sess != self.prev_sess or self.prev_ts is None or ts <= self.prev_ts or ts - self.prev_ts > 30000:
            self.reset()
            self.prev_sess = sess

        b = o['book']
        bid, ask, bsz, asz = b['bid'], b['ask'], b['bid_size'], b['ask_size']
        mid = 0.5 * (bid + ask)
        mp = microprice(b)
        tick_bps = 100.0 / mid
        depth = bsz + asz
        imb = (bsz - asz) / depth
        spread_ticks = min((ask - bid) * 100.0, 10.0)
        age = o['quote_age_ms'] / 3000.0

        dt_s = (ts - self.prev_ts) / 1000.0 if self.prev_ts is not None else 0.0
        decay = math.exp(-dt_s / self.tau_s) if self.prev_ts is not None else 0.0
        mp_ret_ticks = _clip((mp - self.prev_mp) * 100.0, -8.0, 8.0) if self.prev_mp is not None else 0.0

        flows = [0.0, 0.0, 0.0]
        tots = [0.0, 0.0, 0.0]
        for e in o.get('events', ()):
            ek = e['kind']
            if ek == 'quote':
                continue
            idx = 0 if ek == 'order' else (1 if ek == 'cancel' else 2)
            q = e['qty']
            flows[idx] += q if e['side'] == 'B' else -q
            tots[idx] += q

        cur_ord = flows[0] / max(tots[0], 1.0)
        cur_can = flows[1] / max(tots[1], 1.0)
        cur_trd = flows[2] / max(tots[2], 1.0)

        self.ew_ord = self.ew_ord * decay + _clip(flows[0] / depth, -3.0, 3.0)
        self.ew_can = self.ew_can * decay + _clip(flows[1] / depth, -3.0, 3.0)
        self.ew_trd = self.ew_trd * decay + _clip(flows[2] / depth, -3.0, 3.0)
        self.ew_ret = self.ew_ret * decay + mp_ret_ticks

        self.prev_ts = ts
        self.prev_mp = mp

        if kind == 'tick_wls_ridge':
            x = [1.0, imb, cur_ord, cur_can, cur_trd, spread_ticks, age, imb * spread_ticks, imb * age]
        else:
            x = [
                1.0,
                imb,
                imb * spread_ticks,
                imb * age,
                cur_ord,
                cur_can,
                cur_trd,
                _clip(self.ew_ord, -5.0, 5.0),
                _clip(self.ew_can, -5.0, 5.0),
                _clip(self.ew_trd, -5.0, 5.0),
                mp_ret_ticks,
                _clip(self.ew_ret, -8.0, 8.0),
            ]
        return x, tick_bps


def _fit_wls_baseline(days, kind, alphas=DEFAULT_WLS_ALPHAS, tick_cap=DEFAULT_TICK_CAP):
    day_stats = []
    for d in days:
        st = BaselineState()
        a = b = None
        n = 0
        y2 = tick_sum = 0.0
        flat_x = array('d')
        flat_tb = array('d')
        flat_y = array('d')
        for o, y in zip(d['observations'], d['labels']):
            x, tb = st.step(o, kind=kind)
            if a is None:
                dim = len(x)
                a = [[0.0] * dim for _ in range(dim)]
                b = [0.0] * dim
            if y is None:
                continue
            n += 1
            y2 += y * y
            tick_sum += tb
            target = y / tb
            flat_x.extend(x)
            flat_tb.append(tb)
            flat_y.append(y)
            for j, vj in enumerate(x):
                b[j] += vj * target
                row = a[j]
                for k in range(j + 1):
                    row[k] += vj * x[k]
        if n > 0:
            day_stats.append({
                'a': a,
                'b': b,
                'n': n,
                'dim': len(b),
                'y2': y2 / n,
                'tick': tick_sum / n,
                'day_index': d.get('day_index'),
                'flat_x': flat_x,
                'flat_tb': flat_tb,
                'flat_y': flat_y,
            })
    if not day_stats:
        raise ValueError('no training labels')

    def solve_for_alpha(sub_stats, al):
        dim = len(sub_stats[0]['b'])
        aa = [[0.0] * dim for _ in range(dim)]
        bb = [0.0] * dim
        for s in sub_stats:
            w = (s['tick'] ** 2) / max(s['y2'], 0.25) / s['n']
            for j in range(dim):
                bb[j] += s['b'][j] * w
                for k in range(j + 1):
                    aa[j][k] += s['a'][j][k] * w
        for j in range(dim):
            for k in range(j):
                aa[k][j] = aa[j][k]
            if j != 0:
                centered = aa[j][j] - (aa[j][0] ** 2) / max(aa[0][0], 1e-12)
                aa[j][j] += al * max(centered, aa[j][j] * 0.01)
            aa[j][j] += 1e-10
        return solve(aa, bb)

    def eval_day_mse(ds, w_vec):
        fx, ftb, fy, dim, n = ds['flat_x'], ds['flat_tb'], ds['flat_y'], ds['dim'], ds['n']

        def sq():
            off = 0
            for i in range(n):
                dot = 0.0
                for j in range(dim):
                    dot += fx[off + j] * w_vec[j]
                off += dim
                tb = ftb[i]
                p = dot * (tick_cap if tb > tick_cap else tb)
                p = -1000.0 if p < -1000.0 else (1000.0 if p > 1000.0 else p)
                diff = p - fy[i]
                yield diff * diff

        return statistics.fmean(sq())

    # Chronological inner split by anonymous day_index if available, else file order.
    distinct_days = sorted({s['day_index'] for s in day_stats if type(s['day_index']) is int})
    if len(distinct_days) >= 4:
        cut_day = distinct_days[min(max(2, int(len(distinct_days) * 10 / 14)), len(distinct_days) - 1)]
        tr_sub = [s for s in day_stats if s['day_index'] < cut_day]
        va_sub = [s for s in day_stats if s['day_index'] >= cut_day]
    elif len(day_stats) >= 4:
        cut = min(max(2, int(len(day_stats) * 10 / 14)), len(day_stats) - 1)
        tr_sub, va_sub = day_stats[:cut], day_stats[cut:]
    else:
        tr_sub = va_sub = None

    if tr_sub and va_sub:
        for s in tr_sub:
            s['flat_x'] = s['flat_tb'] = s['flat_y'] = None
        best_alpha = alphas[-1]
        best_loss = float('inf')
        for al in sorted(alphas, reverse=True):
            w_vec = solve_for_alpha(tr_sub, al)
            losses = [eval_day_mse(ds, w_vec) / max(ds['y2'], 0.25) for ds in va_sub]
            val_loss = statistics.fmean(losses)
            if val_loss < best_loss - 1e-15:
                best_loss = val_loss
                best_alpha = al
    else:
        best_alpha = 0.2

    return {
        'kind': kind,
        'alpha': float(best_alpha),
        'tick_cap': float(tick_cap),
        'tau_s': 10.0,
        'weights': solve_for_alpha(day_stats, best_alpha),
    }


def fit(days, kind='orderflow_state_ridge', alpha=1.0):
    if kind not in BASELINE_KINDS:
        raise ValueError(f'unknown public baseline kind: {kind}')
    if kind == 'zero':
        return {'kind': 'zero'}
    if kind in ('tick_wls_ridge', 'orderflow_state_ridge'):
        return _fit_wls_baseline(days, kind=kind)
    rows = []
    for day in days:
        for o, y in zip(day['observations'], day['labels']):
            if y is not None:
                x = features(o)
                rows.append((x[:1] if kind == 'imbalance' else x, y))
    if not rows:
        raise ValueError('no training labels')
    n = len(rows)
    d = len(rows[0][0])
    mean = [sum(x[j] for x, _ in rows) / n for j in range(d)]
    scale = [max((sum((x[j] - mean[j]) ** 2 for x, _ in rows) / n) ** 0.5, 1e-8) for j in range(d)]
    a = [[0.0] * (d + 1) for _ in range(d + 1)]
    b = [0.0] * (d + 1)
    for raw, y in rows:
        x = [1.0] + [(v - m) / s for v, m, s in zip(raw, mean, scale)]
        for j in range(d + 1):
            b[j] += x[j] * y / n
            for k in range(d + 1):
                a[j][k] += x[j] * x[k] / n
    for j in range(1, d + 1):
        a[j][j] += alpha
    a[0][0] += 1e-10
    return {'kind': kind, 'mean': mean, 'scale': scale, 'weights': solve(a, b), 'alpha': alpha}


def predict(model, o, state=None):
    """Predict a single observation. For stateful baselines across a security-day, pass a shared
    `BaselineState` instance or call `predict_day(model, observations)`."""
    kind = model.get('kind')
    if kind not in BASELINE_KINDS:
        raise ValueError(f'unknown public baseline kind: {kind}')
    if kind == 'zero':
        return 0.0
    if kind in ('imbalance', 'ridge'):
        x = features(o)
        if kind == 'imbalance':
            x = x[:1]
        z = [1.0] + [(v - m) / s for v, m, s in zip(x, model['mean'], model['scale'])]
        return sum(v * w for v, w in zip(z, model['weights']))
    st = state if state is not None else BaselineState(tau_s=model.get('tau_s', 10.0))
    x, tb = st.step(o, kind=kind)
    cap = model.get('tick_cap', DEFAULT_TICK_CAP)
    pred = sum(v * w for v, w in zip(x, model['weights'])) * min(tb, cap)
    return max(-1000.0, min(1000.0, float(pred)))


def predict_day(model, observations):
    """Canonical per-security-day causal baseline replay.

    Initializes a fresh `BaselineState` per security-day and updates it across EVERY observation
    (including observations with null future labels), ensuring bit-for-bit identical baseline
    predictions across training, freezing, public_check, and isolated hidden grading.
    """
    kind = model.get('kind')
    if kind not in BASELINE_KINDS:
        raise ValueError(f'unknown public baseline kind: {kind}')
    if kind == 'zero':
        return [0.0] * len(observations)
    if kind in ('imbalance', 'ridge'):
        return [predict(model, o) for o in observations]
    st = BaselineState(tau_s=model.get('tau_s', 10.0))
    return [predict(model, o, state=st) for o in observations]
