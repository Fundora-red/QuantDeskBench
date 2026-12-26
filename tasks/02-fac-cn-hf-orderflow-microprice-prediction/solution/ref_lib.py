"""Reference causal microstructure feature state & day-variance-weighted tick Ridge estimator (v1.4.0).

Tailored for 6-second Level-1 queue-weighted Microprice return prediction (in bps).
Kept strictly inside `solution/` (never shipped in `/opt/orderflow/`).
Uses Python 3.12 standard library only.
"""
from array import array
import itertools
import math
import statistics

TAUS_S = (2.0, 6.0, 20.0)
DEFAULT_TICK_CAP = 15.0
DEFAULT_STRIDE = 4


def _clip(x: float, lo: float = -8.0, hi: float = 8.0) -> float:
    return lo if x < lo else (hi if x > hi else x)


class CausalFeatureState:
    """Strictly causal intraday feature extractor shared identically by training and online replay.

    Contract: returns `list[float]` where `raw[:-2]` is the regression design vector (with leading
    intercept `1.0`), `raw[-2]` is `tick_bps = 100.0 / mid`, and `raw[-1]` is the causal
    price-activity gate `exp(-max(0, ts - last_mid_change_ts - 10000) / 20000.0)`.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.prev_sess = None
        self.prev_ts = None
        self.prev_book = None
        self.last_mid_change_ts = None
        self.start_ts = None
        self.last_trade = None
        self.post_quote_b_delta = 0.0
        self.post_quote_a_delta = 0.0
        self.inside = [{}, {}]
        self.last_book_time = -1
        self.ew = [[0.0] * 6 for _ in range(3)]
        self.ofi_ew = [0.0, 0.0]
        self.mpret_ew = [0.0, 0.0]
        self.midret_ew = [0.0, 0.0]
        self.rv_60 = 0.0
        self.rv_tot = 0.0

    def step(self, o: dict) -> list[float]:
        ts = o['ts_ms']
        sess = o.get('session_end_ms')
        if sess != self.prev_sess or self.prev_ts is None or ts <= self.prev_ts or ts - self.prev_ts > 30000:
            self.reset()
            self.prev_sess = sess
            self.last_mid_change_ts = ts
            self.start_ts = ts

        b = o['book']
        bid, ask, bsz, asz = b['bid'], b['ask'], b['bid_size'], b['ask_size']
        mid = 0.5 * (bid + ask)
        depth = bsz + asz
        mp = (bid * asz + ask * bsz) / depth
        tick_bps = 100.0 / mid
        spread_ticks = (ask - bid) * 100.0
        imb = (bsz - asz) / depth
        log_imb = _clip(math.log((bsz + 50.0) / (asz + 50.0)), -6.0, 6.0)
        mdev_ticks = (mp - mid) * 100.0
        age_ms = o['quote_age_ms']
        age = age_ms / 3000.0
        book_time = ts - age_ms
        if book_time != self.last_book_time:
            self.post_quote_b_delta = 0.0
            self.post_quote_a_delta = 0.0
            self.inside = [{}, {}]
            self.last_book_time = book_time

        dt_s = (ts - self.prev_ts) / 1000.0 if self.prev_ts is not None else 0.0
        if self.prev_book is not None:
            pb, pa, pbs, pas, pmid, pmp = self.prev_book
            if abs(mid - pmid) > 1e-8:
                self.last_mid_change_ts = ts
            mid_ret_ticks = _clip((mid - pmid) * 100.0, -8.0, 8.0)
            mp_ret_ticks = _clip((mp - pmp) * 100.0, -8.0, 8.0)
            db = (bsz if bid >= pb - 1e-8 else 0.0) - (pbs if bid <= pb + 1e-8 else 0.0)
            da = (asz if ask <= pa + 1e-8 else 0.0) - (pas if ask >= pa - 1e-8 else 0.0)
            b_ofi = _clip((db - da) / max(depth, pbs + pas), -3.0, 3.0)
            for idx, tau in enumerate(TAUS_S):
                decay = math.exp(-dt_s / tau)
                row = self.ew[idx]
                for k in range(6):
                    row[k] *= decay
            d3 = math.exp(-dt_s / 3.0)
            d10 = math.exp(-dt_s / 10.0)
            self.ofi_ew[0] = self.ofi_ew[0] * d3 + b_ofi
            self.ofi_ew[1] = self.ofi_ew[1] * d10 + b_ofi
            self.mpret_ew[0] = self.mpret_ew[0] * d3 + mp_ret_ticks
            self.mpret_ew[1] = self.mpret_ew[1] * d10 + mp_ret_ticks
            self.midret_ew[0] = self.midret_ew[0] * d3 + mid_ret_ticks
            self.midret_ew[1] = self.midret_ew[1] * d10 + mid_ret_ticks
            self.rv_60 = self.rv_60 * math.exp(-dt_s / 60.0) + mp_ret_ticks * mp_ret_ticks
            self.rv_tot += mp_ret_ticks * mp_ret_ticks
        else:
            mid_ret_ticks = 0.0
            mp_ret_ticks = 0.0
            b_ofi = 0.0

        cur = [0.0] * 6
        near_b = near_s = cross_b = cross_s = 0.0
        inside_b = inside_s = 0.0
        trd_vol = trd_px_vol = 0.0
        for e in o.get('events', ()):
            ek = e['kind']
            if ek == 'quote':
                continue
            q = e['qty']
            p = e['price']
            is_sell = e['side'] == 'S'
            slot = (0 if ek == 'order' else (2 if ek == 'cancel' else 4)) + is_sell
            cur[slot] += q
            lag_s = max(0.0, (ts - e['ts_ms']) / 1000.0)
            for idx, tau in enumerate(TAUS_S):
                self.ew[idx][slot] += q * math.exp(-lag_s / tau)

            after_snap = e['ts_ms'] > book_time
            # Partial executions are already reported as trades. Do not subtract
            # the entire marketable order again from the opposite queue.
            if after_snap and bid < p < ask:
                side = int(is_sell) if ek != 'trade' else int(not is_sell)
                levels = self.inside[side]
                levels[p] = max(0, levels.get(p, 0) + (q if ek == 'order' else -q))
            if ek == 'order':
                if not is_sell:
                    if p >= bid - 1e-5:
                        near_b += q
                        if after_snap and abs(p - bid) <= 1e-5:
                            self.post_quote_b_delta += q
                    if p > bid + 1e-5 and p < ask - 1e-5:
                        inside_b += q
                    if p >= ask - 1e-5:
                        cross_b += q
                else:
                    if p <= ask + 1e-5:
                        near_s += q
                        if after_snap and abs(p - ask) <= 1e-5:
                            self.post_quote_a_delta += q
                    if p < ask - 1e-5 and p > bid + 1e-5:
                        inside_s += q
                    if p <= bid + 1e-5:
                        cross_s += q
            elif ek == 'cancel':
                if after_snap:
                    if not is_sell and abs(p - bid) <= 1e-5:
                        self.post_quote_b_delta -= q
                    elif is_sell and abs(p - ask) <= 1e-5:
                        self.post_quote_a_delta -= q
            elif ek == 'trade':
                trd_vol += q
                trd_px_vol += p * q
                self.last_trade = (e['ts_ms'], p, -1.0 if is_sell else 1.0)
                if after_snap:
                    if not is_sell and abs(p - ask) <= 1e-5:
                        self.post_quote_a_delta -= q
                    elif is_sell and abs(p - bid) <= 1e-5:
                        self.post_quote_b_delta -= q

        proj_bsz = max(100.0, bsz + self.post_quote_b_delta)
        proj_asz = max(100.0, asz + self.post_quote_a_delta)
        proj_mp = (bid * proj_asz + ask * proj_bsz) / (proj_bsz + proj_asz)
        shadow_mp_shift_ticks = _clip((proj_mp - mp) * 100.0, -8.0, 8.0)
        shadow_q_imb = _clip((self.post_quote_b_delta - self.post_quote_a_delta) / depth, -3.0, 3.0)

        if self.last_trade is not None:
            tt, tp, tsg = self.last_trade
            rec = math.exp(-max(0, ts - tt) / 5000.0)
            tr_disloc_mp = _clip((tp - mp) * 100.0, -8.0, 8.0) * rec
            tr_disloc_mid = _clip((tp - mid) * 100.0, -8.0, 8.0) * rec
            tr_sign = tsg * rec
        else:
            tr_disloc_mp = 0.0
            tr_disloc_mid = 0.0
            tr_sign = 0.0

        vwap_mp_ticks = _clip(((trd_px_vol / trd_vol) - mp) * 100.0, -8.0, 8.0) if trd_vol > 0 else 0.0
        flat_s = (ts - self.last_mid_change_ts) / 1000.0
        act_short = math.sqrt(min(4.0, self.rv_60 / 60.0))
        act_long = math.sqrt(min(4.0, self.rv_tot / max(60.0, (ts - self.start_ts) / 1000.0)))
        gate = math.exp(-max(0, ts - self.last_mid_change_ts - 10000) / 20000.0)

        feats = [
            1.0,
            imb,
            imb * imb * imb,
            math.tanh(2.0 * imb),
            log_imb,
            mdev_ticks,
            min(spread_ticks, 8.0),
            age,
            math.log1p(depth / 10000.0),
            imb * min(spread_ticks, 5.0),
            imb * age,
            imb * math.log1p(depth / 10000.0),
            imb * min(3.0, tick_bps),
            imb * min(3.0, math.sqrt(10000.0 / max(depth, 1.0))),
            imb * act_short,
            imb * act_long,
            imb * math.exp(-flat_s / 60.0),
            imb * gate,
            shadow_mp_shift_ticks,
            shadow_mp_shift_ticks * age,
            shadow_q_imb,
            _clip((inside_b - inside_s) / max(100.0, depth), -3.0, 3.0),
            b_ofi,
            _clip(self.ofi_ew[0], -4.0, 4.0),
            _clip(self.ofi_ew[1], -4.0, 4.0),
            mp_ret_ticks,
            _clip(self.mpret_ew[0], -8.0, 8.0),
            _clip(self.mpret_ew[1], -8.0, 8.0),
            mid_ret_ticks,
            _clip(self.midret_ew[0], -8.0, 8.0),
            _clip(self.midret_ew[1], -8.0, 8.0),
            tr_disloc_mp,
            tr_disloc_mid,
            tr_sign,
            tr_disloc_mp * age,
            tr_disloc_mp * imb,
            tr_disloc_mp * act_short,
            vwap_mp_ticks,
            (near_b - near_s) / max(1.0, near_b + near_s),
            _clip((near_b - near_s) / depth, -3.0, 3.0),
            (cross_b - cross_s) / max(1.0, cross_b + cross_s),
            (near_b / (bsz + near_b) - near_s / (asz + near_s)),
            (cross_b / (asz + cross_b) - cross_s / (bsz + cross_s)),
            imb / max(tick_bps, 0.5),
            tr_disloc_mp / max(tick_bps, 0.5),
        ]
        for row in [cur] + self.ew:
            for k in (0, 2, 4):
                tot = row[k] + row[k + 1]
                dif = row[k] - row[k + 1]
                feats.append(dif / max(1.0, tot))
                feats.append(_clip(dif / depth, -3.0, 3.0))
            feats.append(row[0] / (bsz + row[0]) - row[1] / (asz + row[1]))
            feats.append(row[3] / (asz + row[3]) - row[2] / (bsz + row[2]))
            feats.append(row[4] / (asz + row[4]) - row[5] / (bsz + row[5]))

        # Only currently observed in-spread levels can improve the old quotes.
        bp = max((p for p, size in self.inside[0].items() if size), default=bid)
        ap = min((p for p, size in self.inside[1].items() if size), default=ask)
        if bp >= ap:
            bp, ap = bid, ask
        bq = self.inside[0].get(bp, proj_bsz)
        aq = self.inside[1].get(ap, proj_asz)
        shift = _clip(100 * ((bp * aq + ap * bq) / (bq + aq) - mp))
        depleted = float(asz + self.post_quote_a_delta <= 0) - float(bsz + self.post_quote_b_delta <= 0)
        wide = min(1.0, max(0.0, spread_ticks - 1))
        feats.extend([shift, shift * wide, shift * age, depleted, depleted * age,
                      (bp + ap - bid - ask) * 50, shadow_mp_shift_ticks * wide,
                      tr_disloc_mp * wide, imb * wide, imb ** 5, imb ** 9,
                      imb * act_short * wide, mdev_ticks * act_short,
                      imb * abs(imb) * act_short, imb * abs(imb) * act_long])
        # Relative depth, spread and recent quote movement distinguish thin,
        # high-turnover books from persistent queues without security IDs.
        thin = 10000 / (10000 + depth)
        move = min(1.0, act_short * 2)
        for x in (imb, imb ** 3, shift, shadow_mp_shift_ticks, depleted,
                  tr_disloc_mp, mp_ret_ticks, b_ofi, self.mpret_ew[1]):
            feats.extend((x * thin, x * move, x * thin * move, x * wide * move))
        feats.append(tick_bps)
        feats.append(gate)
        self.prev_book = (bid, ask, bsz, asz, mid, mp)
        self.prev_ts = ts
        return feats


def solve_linear(a, b):
    a = [list(row) + [value] for row, value in zip(a, b)]
    n = len(b)
    for k in range(n):
        j = max(range(k, n), key=lambda r: abs(a[r][k]))
        a[k], a[j] = a[j], a[k]
        if abs(a[k][k]) < 1e-18:
            raise ValueError('singular reference fit')
        div = a[k][k]
        a[k] = [v / div for v in a[k]]
        for j in range(n):
            if j != k:
                f = a[j][k]
                a[j] = [v - f * w for v, w in zip(a[j], a[k])]
    return [row[-1] for row in a]


def _day_statistics(day: dict, day_idx: int, stride: int = DEFAULT_STRIDE) -> dict | None:
    state = CausalFeatureState()
    a = b = None
    cnt = n = 0
    y2 = tick_sum = 0.0
    flat_x = array('d')
    flat_tb = array('d')
    flat_y = array('d')
    for o, y in zip(day['observations'], day['labels']):
        raw = state.step(o)
        x, tick_bps = raw[:-2], raw[-2]
        if a is None:
            d = len(x)
            a = [[0.0] * d for _ in range(d)]
            b = [0.0] * d
        if y is None:
            continue
        y2 += y * y
        take = (cnt % stride == day_idx % stride)
        cnt += 1
        if not take:
            continue
        n += 1
        tick_sum += tick_bps
        target = y / tick_bps
        flat_x.extend(x)
        flat_tb.append(tick_bps)
        flat_y.append(y)
        for j, vj in enumerate(x):
            b[j] += vj * target
            row = a[j]
            for k in range(j + 1):
                row[k] += vj * x[k]
    if not n:
        return None
    return {
        'a': a,
        'b': b,
        'n': n,
        'dim': len(b),
        'labels': cnt,
        'y2': y2 / cnt,
        'tick': tick_sum / n,
        'day_index': day.get('day_index'),
        'flat_x': flat_x,
        'flat_tb': flat_tb,
        'flat_y': flat_y,
    }


def _fit_from_day_stats(stats_list: list[dict], alpha: float, tick_cap: float = DEFAULT_TICK_CAP) -> dict:
    d = len(stats_list[0]['b'])
    a = [[0.0] * d for _ in range(d)]
    b = [0.0] * d
    for item in stats_list:
        w = (item['tick'] ** 2) / max(item['y2'], 0.25) / item['n']
        for j in range(d):
            b[j] += item['b'][j] * w
            row_a = a[j]
            row_s = item['a'][j]
            for k in range(j + 1):
                row_a[k] += row_s[k] * w
    for j in range(d):
        for k in range(j):
            a[k][j] = a[j][k]
        if j != 0:
            centered = a[j][j] - (a[j][0] ** 2) / max(a[0][0], 1e-12)
            a[j][j] += alpha * max(centered, a[j][j] * 0.01)
        a[j][j] += 1e-10
    return {
        'kind': 'microstructure_tick_wls_ridge',
        'activity_gate': True,
        'alpha': float(alpha),
        'tick_cap': float(tick_cap),
        'weights': solve_linear(a, b),
    }


def predict_vec(model: dict, raw: list[float]) -> float:
    x, tick_bps = raw[:-2], raw[-2]
    pred = sum(v * w for v, w in zip(x, model['weights'])) * min(tick_bps, model.get('tick_cap', DEFAULT_TICK_CAP))
    return max(-1000.0, min(1000.0, float(pred)))


def _eval_day_online_mse(ds: dict, w_vec: list[float], cap: float) -> float:
    fx = ds['flat_x']
    ftb = ds['flat_tb']
    fy = ds['flat_y']
    dim = ds['dim']
    n = ds['n']

    def sq_errs():
        offset = 0
        for i in range(n):
            dot = 0.0
            for j in range(dim):
                dot += fx[offset + j] * w_vec[j]
            offset += dim
            tb = ftb[i]
            pred = dot * (cap if tb > cap else tb)
            if pred < -1000.0:
                pred = -1000.0
            elif pred > 1000.0:
                pred = 1000.0
            diff = pred - fy[i]
            yield diff * diff

    return statistics.fmean(sq_errs())


def fit_reference(days, alphas=(0.001, 0.005, 0.02, 0.05, 0.15, 0.5)) -> dict:
    it = iter(days)
    head = list(itertools.islice(it, 4))
    stride = 1 if len(head) < 4 else DEFAULT_STRIDE
    stats_list = []
    for idx, d in enumerate(itertools.chain(head, it)):
        s = _day_statistics(d, idx, stride=stride)
        if s is not None:
            stats_list.append(s)
    del head
    if not stats_list:
        raise ValueError('no training days with valid labels')

    distinct_days = sorted({s['day_index'] for s in stats_list if type(s['day_index']) is int})
    if len(distinct_days) >= 4:
        cut_day = distinct_days[min(max(2, int(len(distinct_days) * 10 / 14)), len(distinct_days) - 1)]
        sub_tr = [s for s in stats_list if s['day_index'] < cut_day]
        sub_va = [s for s in stats_list if s['day_index'] >= cut_day]
    elif len(stats_list) >= 4:
        cut = min(max(2, int(len(stats_list) * 10 / 14)), len(stats_list) - 1)
        sub_tr = stats_list[:cut]
        sub_va = stats_list[cut:]
    else:
        sub_tr = sub_va = None

    if sub_tr and sub_va:
        # Free raw feature arrays on sub_tr immediately to keep peak RSS well under 256 MiB.
        for s in sub_tr:
            s['flat_x'] = s['flat_tb'] = s['flat_y'] = None
        best_alpha = alphas[-1]
        best_loss = float('inf')
        for al in sorted(alphas, reverse=True):
            mdl = _fit_from_day_stats(sub_tr, al)
            w_vec = mdl['weights']
            cap = mdl['tick_cap']
            losses = [_eval_day_online_mse(ds, w_vec, cap) / max(ds['y2'], 0.25) for ds in sub_va]
            loss = statistics.fmean(losses)
            if loss < best_loss - 1e-15:
                best_loss = loss
                best_alpha = al
    else:
        best_alpha = 0.05
    return _fit_from_day_stats(stats_list, best_alpha)


def evaluate_reference_day_predictions(model: dict, observations: list[dict]) -> list[float]:
    state = CausalFeatureState()
    return [predict_vec(model, state.step(o)) for o in observations]
